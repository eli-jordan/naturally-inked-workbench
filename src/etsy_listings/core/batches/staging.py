from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Literal

from pydantic import with_config

from etsy_listings.core.batches import archive as archive_file
from etsy_listings.core.batches.archive import PNG_MAGIC, StagingRefusedError
from etsy_listings.core.batches.records import (
    Batch,
    BatchRow,
    BatchStore,
    StagingRow,
    StagingSession,
    StagingStore,
)
from etsy_listings.core.config.errors import ConfigLoadError
from etsy_listings.core.config.listing_validation import check_design_resolution
from etsy_listings.core.config.slug import allocate, slugify
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.listing_templates import FrozenListingTemplate
from etsy_listings.core.wire import WIRE
from etsy_listings.core.workspace.atomic import retrying
from etsy_listings.core.workspace.file_version import file_sha256
from etsy_listings.core.workspace.trees import remove_tree
from etsy_listings.core.workspace.workspace import Workspace

# ADR-0051: safety limits, not settings. Module attributes so a test can lower them.
MAX_DESIGNS = 25
MAX_PNG_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_BYTES = 512 * 1024 * 1024

_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06")
_CHUNK = 1024 * 1024


class AddPendingError(ConflictError, ValueError):
    def __init__(self, batch: Batch, session: str) -> None:
        super().__init__(
            f"Designs are already being added to {batch.label}. Continue that add, or cancel it."
        )
        self.session = session


@dataclass(frozen=True)
class Upload:
    filename: str
    stream: BinaryIO


def _chunks(head: bytes, stream: BinaryIO) -> Iterator[bytes]:
    chunk = head
    while chunk:
        yield chunk
        chunk = stream.read(_CHUNK)


class _Received:
    """An upload's designs, each stored once under its bytes' sha256."""

    def __init__(self, workspace: Workspace, session: str, total_limit: int | None) -> None:
        self._workspace = workspace
        self._session = session
        self._total_limit = total_limit
        self._total = 0
        self._by_sha: dict[str, StagingRow] = {}
        self._incoming = workspace.staging_upload_file(session, "incoming")
        self._incoming.parent.mkdir(parents=True, exist_ok=True)
        self.archive = ""
        """The ZIP's own name, without folders or ``.zip``, which leads the default label."""
        self.ignored: list[str] = []

    @property
    def rows(self) -> list[StagingRow]:
        return list(self._by_sha.values())

    def add(self, name: str, chunks: Iterable[bytes]) -> None:
        digest = hashlib.sha256()
        size = 0
        with self._incoming.open("wb") as out:
            for chunk in chunks:
                size += len(chunk)
                self._total += len(chunk)
                if size > MAX_PNG_BYTES:
                    raise StagingRefusedError(
                        f"{name} is larger than {MAX_PNG_BYTES // 2**20} MiB.",
                        "Export it smaller, or leave it out.",
                    )
                if self._total_limit is not None and self._total > self._total_limit:
                    raise StagingRefusedError(
                        f"These files are larger than {self._total_limit // 2**20} MiB together.",
                        "Stage fewer at a time.",
                    )
                digest.update(chunk)
                out.write(chunk)
        sha = digest.hexdigest()
        self._incoming.replace(self._workspace.staging_upload_file(self._session, sha))
        if sha in self._by_sha:
            self._by_sha[sha].sources.append(name)
        else:
            base = slugify(PurePosixPath(name.replace("\\", "/")).stem)
            self._by_sha[sha] = StagingRow(id=sha[:16], sha256=sha, sources=[name], base=base)

    def unpack(self, filename: str, chunks: Iterable[bytes]) -> None:
        self.archive = re.sub(r"(?is)^.*[\\/]|\.zip\Z", "", filename)
        path = self._workspace.staging_archive_file(self._session)
        try:
            archive_file.receive(chunks, path)
            with archive_file.open_archive(path) as archive:
                for name in archive.pngs:
                    self.add(name, archive.read(name))
                self.ignored = archive.ignored
        finally:
            path.unlink(missing_ok=True)


def _receive(
    workspace: Workspace, session: str, uploads: Iterable[Upload], *, adding: bool
) -> _Received:
    heads = [(upload, upload.stream.read(len(PNG_MAGIC))) for upload in uploads]
    if not heads:
        raise StagingRefusedError("No files were dropped.", "Choose at least one PNG.", undone="")
    zipped = _is_one_zip(heads)
    received = _Received(workspace, session, None if zipped else MAX_UPLOAD_BYTES)
    for upload, head in heads:
        chunks = _chunks(head, upload.stream)
        if zipped:
            received.unpack(upload.filename, chunks)
        elif head == PNG_MAGIC:
            received.add(upload.filename, chunks)
        else:
            raise StagingRefusedError(
                f"{upload.filename} is not a PNG.", "Drop only PNG design files."
            )
    _refuse_too_many(len(received.rows), zipped=zipped, adding=adding)
    return received


def _is_one_zip(heads: list[tuple[Upload, bytes]]) -> bool:
    zips = sum(
        head.startswith(_ZIP_MAGICS) or upload.filename.lower().endswith(".zip")
        for upload, head in heads
    )
    if zips > 1:
        raise StagingRefusedError(
            f"These are {zips} ZIPs, and a batch takes one.", "Start a batch for each ZIP."
        )
    if zips and len(heads) > 1:
        raise StagingRefusedError(
            "These are a ZIP and loose files together, and a batch takes one or the other.",
            "Put the PNGs in the ZIP, or drop them without it.",
        )
    return zips == 1


_SPLITS = {2: "two", 3: "three", 4: "four"}


def _refuse_too_many(count: int, *, zipped: bool, adding: bool) -> None:
    if count <= MAX_DESIGNS:
        return
    if adding:
        raise StagingRefusedError(
            f"This upload has {count} PNGs.",
            f"A batch takes up to {MAX_DESIGNS} at a time: choose {MAX_DESIGNS} now and add "
            "the rest after.",
        )
    parts = -(-count // MAX_DESIGNS)
    split = _SPLITS.get(parts, str(parts))
    holds, remedy = "They hold", f"Split them into {split} batches."
    if zipped:
        holds = "It holds"
        remedy = f"Split the export into {split} ZIPs and start a batch for each."
    raise StagingRefusedError(
        f"{holds} {count} different PNG designs, and a batch takes at most {MAX_DESIGNS}.", remedy
    )


def _default_label(listing_template: str, now: datetime, archive: str) -> str:
    local = now.astimezone()
    label = f"{listing_template} · {local.day} {local:%b %H:%M}"
    return f"{archive} · {label}" if archive else label


def stage_pngs(
    store: StagingStore,
    listing_template: str,
    uploads: Iterable[Upload],
    *,
    now: datetime | None = None,
) -> StagingSession:
    workspace = store.workspace
    now = now or datetime.now(UTC)
    with _new_session(workspace) as session:
        frozen = FrozenListingTemplate.capture(
            workspace, listing_template, workspace.staging_template_dir(session)
        )
        received = _receive_for(workspace, session, frozen, uploads, adding=False)
        staged = StagingSession(
            id=session,
            listing_template=listing_template,
            template=frozen.template.model_dump(mode="json"),
            template_saved_at=frozen.saved_at,
            label=_default_label(listing_template, now, received.archive),
            created_at=now,
            updated_at=now,
            rows=received.rows,
            ignored=received.ignored,
        )
        store.save(staged)
        return staged


def stage_into_batch(
    store: StagingStore,
    batches: BatchStore,
    batch_id: str,
    uploads: Iterable[Upload],
    *,
    now: datetime | None = None,
) -> StagingSession:
    """Stage designs to add to a batch, against the batch's own frozen template rather than
    the listing template's current document. Raises :class:`KeyError` for a missing batch."""
    workspace = store.workspace
    now = now or datetime.now(UTC)
    batch = _adding_to(store, batches, batch_id)
    with _new_session(workspace) as session:
        frozen = FrozenListingTemplate.restore(
            workspace,
            batch.template,
            workspace.batch_template_dir(batch.id),
            batch.template_saved_at,
        ).copy_to(workspace.staging_template_dir(session))
        received = _receive_for(workspace, session, frozen, uploads, adding=True)
        held = {row.id for row in batch.rows}
        for row in received.rows:
            if row.id in held:
                row.id = uuid.uuid4().hex[:16]
        staged = StagingSession(
            id=session,
            listing_template=batch.listing_template,
            template=batch.template,
            template_saved_at=batch.template_saved_at,
            label=batch.label,
            created_at=now,
            updated_at=now,
            rows=received.rows,
            ignored=received.ignored,
            batch=batch.id,
        )
        with batches.lock(batch_id):
            _adding_to(store, batches, batch_id)
            store.save(staged)
        return staged


def _adding_to(store: StagingStore, batches: BatchStore, batch_id: str) -> Batch:
    batch = batches.load(batch_id)
    if batch is None:
        raise KeyError(batch_id)
    pending = store.adding_to(batch_id)
    if pending is not None:
        raise AddPendingError(batch, pending.id)
    return batch


@contextmanager
def _new_session(workspace: Workspace) -> Iterator[str]:
    """A new session's id, whose folder is removed when the body fails."""
    session = uuid.uuid4().hex
    try:
        yield session
    except BaseException:
        if workspace.staging_dir(session).exists():
            remove_tree(workspace.staging_dir(session))
        raise


def _receive_for(
    workspace: Workspace,
    session: str,
    frozen: FrozenListingTemplate,
    uploads: Iterable[Upload],
    *,
    adding: bool,
) -> _Received:
    """The upload's designs, each marked with why the template's garment can't print it."""
    name = frozen.template.garment_profile
    try:
        profile = workspace.load_garment_profile(name)
    except ConfigLoadError as exc:
        raise StagingRefusedError(f"{name} cannot be used: {exc}", "") from exc
    received = _receive(workspace, session, uploads, adding=adding)
    for row in received.rows:
        path = workspace.staging_upload_file(session, row.sha256)
        for issue in check_design_resolution(path, profile)[:1]:
            # The rule's own sentence, naming the file the seller dropped
            # rather than the hash it is stored under.
            message = issue.message.replace(str(path), path.name)
            row.error = message.replace(path.name, row.sources[0])
    return received


RowState = Literal["ready", "name", "invalid"]


@dataclass(frozen=True)
@with_config(WIRE)
class RowReview:
    """One unique design on the staging page."""

    id: str
    sources: list[str]
    """Every uploaded file with these bytes; more than one is a merge."""
    name: str
    typed: bool
    state: RowState
    """``ready`` will be created; ``name`` blocks Create until fixed;
    ``invalid`` will not be created and blocks nothing."""
    message: str | None = None
    note: str | None = None
    suggestion: str | None = None
    reuse: str | None = None
    """The ``designs/`` stem with this row's exact bytes, which its listing
    will name instead of writing its own."""
    in_batch: str | None = None
    """For an add: the batch's listing already made from these bytes. The row
    is ``invalid``, and Create is refused until it is removed."""


def workspace_names(workspace: Workspace) -> dict[str, str]:
    taken = {path.stem.casefold(): "design" for path in workspace.design_files()}
    return taken | {name.casefold(): "listing" for name in workspace.listing_directory_names()}


def _designs_by_content(workspace: Workspace, staged: list[Path]) -> dict[str, str]:
    """The first ``designs/`` stem by sha256, of the designs as long as one of ``staged``."""
    sizes = {path.stat().st_size for path in staged}
    designs = [path for path in workspace.design_files() if path.stat().st_size in sizes]
    # Windows refuses the open while a confirm atomically replaces the file.
    return {retrying(partial(file_sha256, path)): path.stem for path in reversed(designs)}


def taken_for(workspace_taken: dict[str, str], reuse: str | None) -> set[str]:
    taken = set(workspace_taken)
    if reuse is not None and workspace_taken.get(reuse.casefold()) == "design":
        taken.discard(reuse.casefold())
    return taken


_HELD_BY = {
    "listing": "{} is already a listing.",
    "design": "{} is already a design in designs/.",
    "row": "{} is already used by another design in this batch.",
    "batch": "{} is already a listing in this batch.",
}


def _typed_problem(name: str, holder: str | None) -> str | None:
    if not name:
        return "Type a name for this listing."
    if slugify(name) != name:
        return f"{name} can only use lowercase letters, digits and hyphens."
    return _HELD_BY[holder].format(name) if holder is not None else None


@dataclass
class _NameAllocation:
    workspace_taken: dict[str, str]
    claimed: dict[str, str]
    """The row that has each name, casefolded: at first the names typed."""
    reused: dict[str, str]
    in_batch: dict[str, str]
    """The target batch's live rows' listing names, by their bytes' sha256."""

    def review(self, row: StagingRow) -> RowReview:
        found = RowReview(row.id, row.sources, row.base, row.typed, "invalid")
        if row.error is not None:
            return replace(found, message=row.error)
        if len(row.sources) > 1:
            merged = f"{len(row.sources)} identical files, staged once: {', '.join(row.sources)}"
            found = replace(found, note=merged)
        held = self.in_batch.get(row.sha256)
        if held is not None:
            return replace(found, message=f"Already in this batch as {held}.", in_batch=held)
        reuse = self.reused.get(row.sha256)
        if reuse is not None:
            found = _noted(
                replace(found, reuse=reuse),
                f"Same image as designs/{reuse}.png. The listing reuses that file",
            )
        taken = taken_for(self.workspace_taken, reuse)
        if row.typed:
            return self._typed(found, taken)
        if row.base:
            return self._generated(found, taken)
        message = "The file name has no letters or digits. Type a name for this listing."
        return replace(found, state="name", message=message)

    def _typed(self, row: RowReview, taken: set[str]) -> RowReview:
        folded = row.name.casefold()
        holder = (self.workspace_taken.get(folded) if folded in taken else None) or (
            "row" if self.claimed.get(folded) != row.id else None
        )
        message = _typed_problem(row.name, holder)
        suggestion = None
        if message and slugify(row.name):
            suggestion = self._free(slugify(row.name), taken)
        state: RowState = "name" if message else "ready"
        return replace(row, state=state, message=message, suggestion=suggestion)

    def _generated(self, row: RowReview, taken: set[str]) -> RowReview:
        name = self._free(row.name, taken)
        self.claimed[name.casefold()] = row.id
        named = replace(row, name=name, state="ready")
        if name == row.name:
            return named
        if self.workspace_taken.get(row.name.casefold()) == "batch":
            return _noted(named, f"Taken by a listing in this batch; it will be saved as {name}")
        return _noted(named, f"{row.name} is taken, so {name.removeprefix(row.name)} was added")

    def _free(self, base: str, taken: set[str]) -> str:
        return allocate(base, taken | self.claimed.keys())


def _noted(row: RowReview, note: str) -> RowReview:
    return replace(row, note=f"{row.note}; {note}" if row.note else note)


def review(workspace: Workspace, session: StagingSession) -> list[RowReview]:
    """For an add, the target batch's rows count: their names are taken, and a row with a live
    row's bytes is flagged rather than created."""
    live = _live_rows(workspace, session.batch)
    workspace_taken = workspace_names(workspace) | {row.name.casefold(): "batch" for row in live}
    valid = [row for row in session.rows if row.error is None]
    # The first row to type a name has it.
    typed = {row.base.casefold(): row.id for row in reversed(valid) if row.typed}
    reused = _designs_by_content(
        workspace, [workspace.staging_upload_file(session.id, row.sha256) for row in valid]
    )
    names = _NameAllocation(workspace_taken, typed, reused, {row.sha256: row.name for row in live})
    return [names.review(row) for row in session.rows]


def _live_rows(workspace: Workspace, batch_id: str | None) -> list[BatchRow]:
    batch = BatchStore(workspace).load(batch_id) if batch_id is not None else None
    return [row for row in batch.rows if not row.deleted] if batch is not None else []


def upload_path(workspace: Workspace, session: StagingSession, row: str) -> Path:
    for candidate in session.rows:
        if candidate.id == row:
            return workspace.staging_upload_file(session.id, candidate.sha256)
    raise KeyError(row)
