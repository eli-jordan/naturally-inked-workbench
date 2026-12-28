from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

from pydantic import BaseModel

from etsy_listings.core.clients.etsy.listings import ImageUpload
from etsy_listings.core.config.listing import Listing, TemplateMediaEntry
from etsy_listings.core.config.media import MAX_IMAGES, MediaEntry, media_kind
from etsy_listings.core.engine.change import Action, Drift, MediaChange, Verdict
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.lock import Lockfile, hash_file, to_workspace_relative_posix
from etsy_listings.core.engine.stage import Stage, StageApplyResult, StageBlockedError
from etsy_listings.core.engine.stages.etsy_target import (
    EtsyListingTarget,
    etsy_listing_id,
    require_etsy_listing_id,
    require_etsy_shop,
)
from etsy_listings.core.engine.stages.render import entry_image
from etsy_listings.core.engine.stages.variation_links import (
    manifest_ref,
    set_variation_images,
    swatch_refs,
)

IMAGE_IDS_KEY = "etsy_image_ids"
"""This stage's key in ``lock.remote`` -- keyed by manifest ref, so a
reorder does not churn the ids."""

IMAGE_HASHES_KEY = "etsy_image_hashes"
"""What each image Etsy has holds, by its Etsy id: a ref's id changes with its image."""

UPLOADS_TOGETHER = 2
"""Not more until a live deploy shows that Etsy takes two without refusing any (ADR-0009)."""

PENDING = "pending"
"""Stands in for a design's content hash when its render has not happened
yet. Never a real hash's value -- ``hash_file`` always returns a
``sha256:``-prefixed string -- so the two can never collide."""

NO_SHOP_CONSEQUENCE = "this listing's images will not be uploaded to Etsy"


class DesiredImageSnapshot(BaseModel, frozen=True):
    """One manifest entry, as this run wants to send it."""

    rank: int
    ref: str
    file: str


class LiveImageSnapshot(BaseModel, frozen=True):
    """One image Etsy actually has, projected back to a ref where possible
    -- ``ref`` is ``None`` for an image this tool never uploaded."""

    rank: int | None
    ref: str | None = None
    image_id: int
    url: str | None = None


class EtsyMediaSnapshot(BaseModel, frozen=True):
    """Domain facts for the review: both manifests in full, so the
    frontend can lay out thumbnails and compute *New* / moved / *Removed*
    badges from ``ref`` identity, guided by the per-rank ``MediaChange``s
    ``plan()`` already emits."""

    desired: tuple[DesiredImageSnapshot, ...]
    live: tuple[LiveImageSnapshot, ...]


class AppliedMediaEntry(BaseModel, extra="ignore", frozen=True):
    ref: str
    hash: str
    alt_text: str = ""


class AppliedEtsyMedia(BaseModel, extra="ignore", frozen=True):
    manifest: tuple[AppliedMediaEntry, ...]
    variation_images: dict[str, str] = {}
    """colour slug -> manifest ref, only when `variation_images:` names a
    template. Empty means the feature is off for this listing."""


@dataclass(frozen=True)
class ManifestEntry:
    ref: str
    source: Path
    content_hash: str
    """A real ``sha256:...`` hash, or :data:`PENDING`."""
    file: str
    """``source``, workspace-relative and forward-slashed: the pure
    ``snapshot()`` has no workspace root to make it relative."""
    alt_text: str = ""
    colour: str | None = None
    """Set for a `colour-matrix` entry of the `variation_images:` template."""


@dataclass(frozen=True)
class EtsyMediaDesired:
    manifest: tuple[ManifestEntry, ...]
    variation_images_template: str | None
    colours: tuple[str, ...]
    """Carried from ``desired()``: ``apply()`` is handed no listing name."""

    def applied(self) -> AppliedEtsyMedia:
        return AppliedEtsyMedia(
            manifest=tuple(
                AppliedMediaEntry(ref=entry.ref, hash=entry.content_hash, alt_text=entry.alt_text)
                for entry in self.manifest
            ),
            variation_images={
                entry.colour: entry.ref for entry in self.manifest if entry.colour is not None
            },
        )


@dataclass(frozen=True)
class LiveImage:
    rank: int | None
    image_id: int
    url: str | None
    """Etsy's ``url_570xN``; ``None`` until Etsy has generated one."""
    ref: str | None = None
    """Projected back through ``lock.remote`` (ADR-0030); ``None`` for an
    image this tool never uploaded."""


@dataclass(frozen=True)
class EtsyMediaLive:
    dangling_refs: tuple[str, ...]
    """Refs `lock.remote` says were uploaded, whose id is no longer among the
    listing's images: a replacement or an outside deletion shows no other
    way (measured)."""
    images: tuple[LiveImage, ...] = ()
    """In Etsy's rank order."""


def _manifest_entry(
    ctx: RunContext,
    listing: str,
    config: Listing,
    entry: MediaEntry,
    *,
    swatch_colours: Mapping[str, str],
) -> ManifestEntry:
    workspace = ctx.workspace
    if isinstance(entry, str):
        source = workspace.resolve_ref(entry, listing_dir=workspace.listing_dir(listing))
        colour = None
    else:
        source = entry_image(workspace, listing, config, entry)
        colour = swatch_colours.get(manifest_ref(entry))

    current = ctx.rewrites.get(source, source)
    content_hash = hash_file(current) if current is not None and current.is_file() else PENDING
    file = to_workspace_relative_posix(workspace.root, source)
    return ManifestEntry(
        ref=manifest_ref(entry), source=source, content_hash=content_hash, file=file, colour=colour
    )


class EtsyMediaStage(Stage[EtsyMediaDesired, AppliedEtsyMedia, EtsyMediaLive]):
    name = "etsy_media"
    applied_model = AppliedEtsyMedia

    @override
    def desired(
        self, ctx: RunContext, listing: str, applied: AppliedEtsyMedia | None
    ) -> EtsyMediaDesired:
        del applied
        require_etsy_shop(ctx, consequence=NO_SHOP_CONSEQUENCE)

        config = ctx.workspace.load_listing(listing)

        variation_template = config.etsy.variation_images
        if variation_template is not None and not any(
            isinstance(entry, TemplateMediaEntry) and entry.template == variation_template
            for entry in config.media
        ):
            raise StageBlockedError(
                f"etsy.variation_images names {variation_template!r}, which is not "
                f"referenced anywhere in media:."
            )

        swatches = swatch_refs(config.media, variation_template)
        swatch_colours = {ref: colour for colour, ref in swatches.items()}
        manifest = tuple(
            _manifest_entry(ctx, listing, config, entry, swatch_colours=swatch_colours)
            for entry in config.media
            if media_kind(entry) == "image"
        )
        return EtsyMediaDesired(
            manifest=manifest,
            variation_images_template=variation_template,
            colours=tuple(config.colors),
        )

    @override
    def read_live(
        self, ctx: RunContext, listing: str, lock: Lockfile, applied: AppliedEtsyMedia | None
    ) -> EtsyMediaLive | None:
        """`getListing?includes=Images`, the only working route: the dedicated
        images endpoint 404s for every id, valid or invented (measured)."""
        del applied
        listing_id = etsy_listing_id(lock)
        if listing_id is None:
            return None
        live = ctx.read_etsy_listing(listing_id)
        if live is None:
            return None
        live_ids = frozenset(image.listing_image_id for image in live.images)
        known_ids: dict[str, int] = dict(lock.remote.get(IMAGE_IDS_KEY) or {})
        dangling = tuple(ref for ref, image_id in known_ids.items() if image_id not in live_ids)
        ref_by_image_id = {image_id: ref for ref, image_id in known_ids.items()}
        images = tuple(
            LiveImage(
                rank=image.rank,
                image_id=image.listing_image_id,
                url=image.url_570xN,
                ref=ref_by_image_id.get(image.listing_image_id),
            )
            for image in live.images
        )
        return EtsyMediaLive(dangling_refs=dangling, images=images)

    @override
    def plan(
        self,
        desired: EtsyMediaDesired,
        applied: AppliedEtsyMedia | None,
        live: EtsyMediaLive | None,
    ) -> Verdict:
        changes = _media_changes(desired, applied)
        if applied is None:
            return Verdict.work(
                _first_run_reason(desired), actions=_actions(desired), changes=changes
            )
        edited = changes or desired.applied().variation_images != applied.variation_images
        return Verdict.reconcile(
            edited="the media manifest changed" if edited else None,
            drifted="Etsy's images disagree with what was last applied -- re-asserting",
            changes=changes,
            drift=_drift(applied, live),
            actions=_actions(desired),
        )

    @override
    def snapshot(self, desired: EtsyMediaDesired, live: EtsyMediaLive | None) -> EtsyMediaSnapshot:
        desired_rows = tuple(
            DesiredImageSnapshot(rank=rank, ref=entry.ref, file=entry.file)
            for rank, entry in enumerate(desired.manifest, start=1)
        )
        live_rows: tuple[LiveImageSnapshot, ...] = ()
        if live is not None:
            live_rows = tuple(
                LiveImageSnapshot(
                    rank=image.rank, ref=image.ref, image_id=image.image_id, url=image.url
                )
                for image in live.images
            )
        return EtsyMediaSnapshot(desired=desired_rows, live=live_rows)

    @override
    def apply(
        self,
        ctx: RunContext,
        desired: EtsyMediaDesired,
        applied: AppliedEtsyMedia | None,
        live: EtsyMediaLive | None,
        lock: Lockfile,
    ) -> StageApplyResult:
        client = ctx.require_etsy()
        listing_id = require_etsy_listing_id(lock, to="sync media")
        shop_id = ctx.workspace.defaults.etsy.require_shop_id()

        # Not the plan's `live`: Printify's publish, earlier in this apply, adds mockups.
        current = client.get_listing(listing_id, include_images=True)
        attached = [image.listing_image_id for image in current.images] if current else []
        target = EtsyListingTarget(client, shop_id, listing_id)
        uploads = _Uploads(ctx, target, _sent_hashes(desired), _Known.of(lock, applied))
        uploads.send_missing(desired, attached)
        sent_hashes, image_ids = uploads.sent_hashes, uploads.image_ids

        ctx.emit(f"setting image order ({len(image_ids)} images)")
        client.update_listing(
            shop_id, listing_id, {"image_ids": [image_ids[e.ref] for e in desired.manifest]}
        )

        if desired.variation_images_template is not None:
            set_variation_images(
                ctx,
                target,
                colours=desired.colours,
                image_id_by_colour={
                    e.colour: image_ids[e.ref] for e in desired.manifest if e.colour is not None
                },
            )

        applied_doc = AppliedEtsyMedia(
            manifest=tuple(
                AppliedMediaEntry(ref=e.ref, hash=sent_hashes[e.ref], alt_text=e.alt_text)
                for e in desired.manifest
            ),
            variation_images={e.colour: e.ref for e in desired.manifest if e.colour is not None},
        )
        return StageApplyResult(
            applied=applied_doc.model_dump(mode="json"),
            remote={
                IMAGE_IDS_KEY: image_ids,
                IMAGE_HASHES_KEY: {str(image_ids[ref]): sent for ref, sent in sent_hashes.items()},
            },
        )


class MediaNotRenderedError(RuntimeError):
    """A wiring defect: `render` runs earlier and should have produced the
    file this run."""

    def __init__(self, ref: str) -> None:
        super().__init__(f"cannot upload {ref!r}: its render output does not exist on disk yet.")


def _sent_hashes(desired: EtsyMediaDesired) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for entry in desired.manifest:
        if not entry.source.is_file():
            raise MediaNotRenderedError(entry.ref)
        hashes[entry.ref] = hash_file(entry.source)
    return hashes


@dataclass(frozen=True)
class _Known:
    """The images the lockfile says Etsy has."""

    ids: Mapping[str, int]
    hashes: Mapping[str, str]

    @classmethod
    def of(cls, lock: Lockfile, applied: AppliedEtsyMedia | None) -> _Known:
        """A lockfile from before :data:`IMAGE_HASHES_KEY` has the hashes only as applied."""
        ids: dict[str, int] = lock.remote.get(IMAGE_IDS_KEY) or {}
        manifest = applied.manifest if applied is not None else ()
        as_applied = {str(ids[e.ref]): e.hash for e in manifest if e.ref in ids}
        return cls(ids, as_applied | (lock.remote.get(IMAGE_HASHES_KEY) or {}))

    def still_right(
        self, sent_hashes: Mapping[str, str], attached: Sequence[int]
    ) -> dict[str, int]:
        return {
            ref: self.ids[ref]
            for ref, sent in sent_hashes.items()
            if self.ids.get(ref) in attached and self.hashes.get(str(self.ids[ref])) == sent
        }


@dataclass
class _Uploads:
    ctx: RunContext
    target: EtsyListingTarget
    sent_hashes: Mapping[str, str]
    known: _Known
    image_ids: dict[str, int] = field(default_factory=dict)

    def send_missing(self, desired: EtsyMediaDesired, attached: list[int]) -> None:
        """Etsy refuses an upload past 20 images, and the closing ``image_ids``
        PATCH that detaches replaced ones comes after, so room is made here."""
        self.image_ids = self.known.still_right(self.sent_hashes, attached)
        ranked = enumerate(desired.manifest, start=1)
        missing = [(rank, entry) for rank, entry in ranked if entry.ref not in self.image_ids]
        while missing:
            if len(attached) >= MAX_IMAGES:
                attached = _make_room(
                    self.ctx, self.target, attached, keep=set(self.image_ids.values())
                )
            # At least one, so a listing with no room to make ends in Etsy's own refusal.
            room = max(1, MAX_IMAGES - len(attached))
            now, missing = missing[:room], missing[room:]
            self._send_together(now)
            attached += [self.image_ids[entry.ref] for _, entry in now]

    def _send_together(self, ranked: Sequence[tuple[int, ManifestEntry]]) -> None:
        """After one fails no more start, and those already on their way are still recorded."""
        failures: list[BaseException] = []
        with ThreadPoolExecutor(UPLOADS_TOGETHER, thread_name_prefix="etsy-upload") as pool:
            sent = {
                pool.submit(copy_context().run, self._send, rank, entry): entry.ref
                for rank, entry in ranked
            }
            for done in as_completed(sent):
                if done.cancelled():
                    continue
                if (failure := done.exception()) is None:
                    self._landed(sent[done], done.result())
                    continue
                failures.append(failure)
                # Not `shutdown(cancel_futures=True)`: `as_completed` never hears of those.
                for waiting in sent:
                    waiting.cancel()
        if failures:
            raise failures[0]

    def _send(self, rank: int, entry: ManifestEntry) -> int:
        self.ctx.emit(f"uploading {entry.ref}")
        image = self.target.client.upload_listing_image(
            self.target.shop_id,
            self.target.listing_id,
            ImageUpload(
                file_name=entry.source.name,
                contents=entry.source.read_bytes(),
                rank=rank,
                alt_text=entry.alt_text,
            ),
        )
        return image.listing_image_id

    def _landed(self, ref: str, image_id: int) -> None:
        self.image_ids[ref] = image_id
        landed = {str(id_): self.sent_hashes[ref] for ref, id_ in self.image_ids.items()}
        self.ctx.record_remote(
            {
                IMAGE_IDS_KEY: {**self.known.ids, **self.image_ids},
                IMAGE_HASHES_KEY: {**self.known.hashes, **landed},
            }
        )


def _make_room(
    ctx: RunContext, target: EtsyListingTarget, attached: list[int], *, keep: set[int]
) -> list[int]:
    """Etsy will not empty a listing of images, so with none of ours on it
    yet the first image stays until one of ours replaces it."""
    remaining = [image_id for image_id in attached if image_id in keep] or attached[:1]
    ctx.emit(f"detaching {len(attached) - len(remaining)} image(s) to stay within Etsy's limit")
    target.client.update_listing(target.shop_id, target.listing_id, {"image_ids": remaining})
    return remaining


def _first_run_reason(desired: EtsyMediaDesired) -> str:
    pending = sum(1 for e in desired.manifest if e.content_hash == PENDING)
    if pending:
        noun = "image" if pending == 1 else "images"
        return f"{len(desired.manifest)} images (pending render for {pending} {noun})"
    return f"{len(desired.manifest)} images, never uploaded"


def _actions(desired: EtsyMediaDesired) -> tuple[Action, ...]:
    return (
        Action(
            description=f"upload {len(desired.manifest)} image(s) and set their order",
            inputs=tuple(str(e.source) for e in desired.manifest),
            missing_outputs=tuple(
                str(e.source) for e in desired.manifest if e.content_hash == PENDING
            ),
        ),
    )


def _media_changes(
    desired: EtsyMediaDesired, applied: AppliedEtsyMedia | None
) -> tuple[MediaChange, ...]:
    wanted = list(desired.applied().manifest)
    previous = list(applied.manifest) if applied is not None else []
    changes: list[MediaChange] = []
    for rank in range(1, max(len(wanted), len(previous), 0) + 1):
        before = _entry_at(previous, rank)
        after = _entry_at(wanted, rank)
        replaced = before is not None and after is not None and before.hash != after.hash
        if _ref(before) != _ref(after) or replaced:
            changes.append(MediaChange(rank=rank, before=_ref(before), after=_ref(after)))
    return tuple(changes)


def _entry_at(entries: list[AppliedMediaEntry], rank: int) -> AppliedMediaEntry | None:
    return entries[rank - 1] if rank <= len(entries) else None


def _ref(entry: AppliedMediaEntry | None) -> str | None:
    return entry.ref if entry is not None else None


def _drift(applied: AppliedEtsyMedia | None, live: EtsyMediaLive | None) -> tuple[Drift, ...]:
    if applied is None or live is None or not live.dangling_refs:
        return ()
    return (
        Drift(
            path="images",
            last_applied=sorted(live.dangling_refs),
            live="detached",
        ),
    )
