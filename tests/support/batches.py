"""What the batch-creation tests need before they can stage anything: a saved
listing template, a print area small enough that a valid design is a few
kilobytes, and design PNGs that differ by content (batch plan PR 2)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
import yaml
from PIL import Image

from etsy_listings.core.ai.proposals import ProposalStore
from etsy_listings.core.application.ai.batch_queue import BatchQueue
from etsy_listings.core.application.ai.coordinator import AiCoordinator
from etsy_listings.core.application.batch_staging import stage_batch_upload, stage_upload
from etsy_listings.core.application.batch_workflow import confirm_batch, retry_batch_row
from etsy_listings.core.batches import (
    Batch,
    BatchRecords,
    BatchRow,
    BatchStore,
    StagingRefusedError,
    StagingSession,
    StagingStore,
    Upload,
    review,
    stage_pngs,
)
from etsy_listings.core.listing_templates import from_listing, save
from etsy_listings.core.workspace.facts import WorkspaceFacts
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.ai_runs import ChainProvider, seed_prompts, seeded_market
from tests.support.builders import FIXTURE_LISTING, edit_garment_profile, edit_listing

LISTING_TEMPLATE = "heavyweight-tee"
GARMENT_PROFILE = "comfort-colors-1717"
LOCAL_PICTURE = "./shots/size-chart.png"
"""A listing-local gallery file, so a frozen listing template has an owned
asset to carry into every listing (spec, *Creation and cloning*)."""
DESIGN_SIZE = (90, 108)
"""90% of :func:`small_print_area`'s 100x120 on each axis -- the smallest
design that passes."""


def small_print_area(root: Path) -> None:
    edit_garment_profile(root, GARMENT_PROFILE, print_area={"width": 100, "height": 120})


def png(seed: int, *, size: tuple[int, int] = DESIGN_SIZE, mode: str = "RGBA") -> bytes:
    """A PNG whose bytes differ from every other ``seed``'s."""
    colour = (seed % 256, seed // 256 % 256, 90, 255)[: len(mode)]
    buffer = BytesIO()
    Image.new(mode, size, colour).save(buffer, format="PNG")
    return buffer.getvalue()


def uploads(*files: tuple[str, bytes]) -> list[Upload]:
    return [Upload(filename=name, stream=BytesIO(data)) for name, data in files]


def a_listing_template(workspace: Workspace, name: str = LISTING_TEMPLATE) -> str:
    """The fixture listing saved as a listing template, with one local picture
    appended to its gallery. The print area is shrunk first."""
    small_print_area(workspace.root)
    picture = workspace.listing_dir(FIXTURE_LISTING) / LOCAL_PICTURE.removeprefix("./")
    picture.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 30), (200, 180, 150)).save(picture)
    listing = workspace.load_listing(FIXTURE_LISTING)
    edit_listing(workspace.root, media=[*listing.model_dump(mode="json")["media"], LOCAL_PICTURE])
    save(
        workspace,
        name,
        from_listing(workspace, FIXTURE_LISTING),
        facts=WorkspaceFacts.gather(workspace),
    )
    return name


STAGED_AT = datetime(2026, 9, 27, 11, 42, tzinfo=UTC)


@dataclass(frozen=True)
class Staging:
    """A workspace with :func:`a_listing_template` saved, and its staging store."""

    workspace: Workspace
    store: StagingStore

    @classmethod
    def ready(cls, root: Path) -> Staging:
        workspace = Workspace.discover(root_override=root)
        a_listing_template(workspace)
        return cls(workspace, StagingStore(workspace))

    def stage(self, *files: tuple[str, bytes]) -> StagingSession:
        return stage_pngs(self.store, LISTING_TEMPLATE, uploads(*files), now=STAGED_AT)

    def left(self) -> list[Path]:
        """Everything under the staging cache."""
        directory = self.workspace.cache("staging")
        return sorted(directory.rglob("*")) if directory.is_dir() else []

    def refused(self, *files: tuple[str, bytes] | bytes) -> StagingRefusedError:
        """Staging ``files`` (a bare archive is ``kittl-export.zip``) is refused
        and leaves nothing on disk."""
        named = [("kittl-export.zip", file) if isinstance(file, bytes) else file for file in files]
        with pytest.raises(StagingRefusedError) as refused:
            self.stage(*named)
        assert self.left() == []
        return refused.value

    def rows(self, session_id: str) -> dict[str, dict]:
        """The session's review rows by first source."""
        session = self.store.load(session_id)
        assert session is not None
        return {row.sources[0]: row.__dict__ for row in review(self.workspace, session)}


@dataclass(frozen=True)
class Batching:
    """A workspace with :func:`a_listing_template` saved whose AI could draft, its records, and
    a batch queue that is never started: the rows it would run stay as recorded."""

    workspace: Workspace
    records: BatchRecords
    queue: BatchQueue

    @classmethod
    def ready(cls, root: Path) -> Batching:
        seed_prompts(root)
        workspace = Workspace.discover(root_override=root)
        a_listing_template(workspace)
        records = BatchRecords(StagingStore(workspace), BatchStore(workspace))
        return cls(workspace, records, cls._queue(workspace, records))

    @staticmethod
    def _queue(workspace: Workspace, records: BatchRecords) -> BatchQueue:
        market = seeded_market()
        return AiCoordinator(
            workspace,
            proposals=ProposalStore(workspace),
            batches=records.batches,
            providers=lambda _workspace, _ai: [ChainProvider()],
            market_client=lambda _workspace: market,
        ).queue

    def stage(self, *files: tuple[str, bytes]) -> StagingSession:
        return stage_upload(self.records.staging, LISTING_TEMPLATE, uploads(*files))

    def stage_add(self, batch: Batch, *files: tuple[str, bytes]) -> StagingSession:
        return stage_batch_upload(self.records, batch.id, uploads(*files))

    def confirm(self, session: StagingSession) -> Batch:
        return confirm_batch(self.workspace, self.records, session.id, queue=self.queue)

    def batch(self, *files: tuple[str, bytes]) -> Batch:
        """A batch already confirmed, through a queue of its own: :attr:`queue` is not woken."""
        queue = self._queue(self.workspace, self.records)
        return confirm_batch(self.workspace, self.records, self.stage(*files).id, queue=queue)

    def retry(self, batch: Batch, row: BatchRow) -> Batch:
        return retry_batch_row(self.workspace, self.records, batch.id, row.id, queue=self.queue)

    @contextmanager
    def unwritable_design(self, name: str) -> Iterator[None]:
        """A directory where the design file goes: a real filesystem refusal."""
        blocker = self.workspace.design_file(name)
        blocker.mkdir(parents=True)
        yield
        blocker.rmdir()

    def mark(self, batch: Batch, *rows: dict[str, object]) -> None:
        """Saves ``batch`` with each of its rows updated in turn."""
        batch.rows[:] = [
            row.model_copy(update=update) for row, update in zip(batch.rows, rows, strict=True)
        ]
        self.records.batches.save(batch)

    def rows(self, batch: Batch) -> list[BatchRow]:
        loaded = self.records.batches.load(batch.id)
        assert loaded is not None
        return loaded.rows

    def listing(self, name: str) -> dict:
        return yaml.safe_load(self.workspace.listing_file(name).read_text(encoding="utf-8"))

    def created(self) -> list[str]:
        return [name for name in self.workspace.listing_names() if name != FIXTURE_LISTING]

    def woken(self) -> bool:
        """The queue has been asked to look again since it last answered."""
        return not self.queue.wait_idle(timeout=0)

    def edit_template(self) -> None:
        """The listing template now sells black alone, with another picture of its own."""
        path = self.workspace.listing_template_file(LISTING_TEMPLATE)
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["colors"] = ["black"]
        document["media"] = [
            ref for ref in document["media"] if isinstance(ref, str) or ref["colour"] == "black"
        ]
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        (path.parent / "assets" / LOCAL_PICTURE.removeprefix("./")).write_bytes(png(99))


class Crash(BaseException):
    """The process dying: nothing in the code under test catches it."""


@contextmanager
def crash_at_write(monkeypatch: pytest.MonkeyPatch, at: int) -> Iterator[None]:
    """The body dies at its ``at``-th durable write, an atomic rename or a batch's save."""
    writes = 0

    def step() -> None:
        nonlocal writes
        writes += 1
        if writes == at:
            raise Crash

    real_replace, real_save = os.replace, BatchStore.save

    def replace(source: str, target: str) -> None:
        step()
        real_replace(source, target)

    def save(store: BatchStore, record: Batch) -> None:
        step()
        real_save(store, record)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        patch.setattr(BatchStore, "save", save)
        try:
            yield
        except Crash:
            return
    pytest.fail(f"the body made {writes} durable writes, not {at}")
