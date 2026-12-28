"""One remembered answer per listing: its row and lead picture, good while every file and folder
they were read from is unchanged. Held in memory, and in ``.cache/cache.db`` for the next start
(ADR-0078)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Collection, Iterator
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from stat import S_ISDIR
from weakref import WeakKeyDictionary

from pydantic import TypeAdapter, ValidationError

from etsy_listings.core.application.design_backdrops import Backdrop
from etsy_listings.core.application.picture_versions import PictureVersions
from etsy_listings.core.bounded_cache import BoundedCache
from etsy_listings.core.config.listing import EtsyListingConfig, Listing
from etsy_listings.core.config.listing_validation import Issue
from etsy_listings.core.config.media import MediaEntry, TemplateMediaEntry, media_kind
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.status import ListingGesture, ListingStatus, remote_ids_from
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.derived import LISTING_INDEX, Derived
from etsy_listings.core.workspace.facts import WorkspaceFacts
from etsy_listings.core.workspace.file_version import file_version, tree_version
from etsy_listings.core.workspace.workspace import (
    InvalidNameError,
    InvalidRefError,
    PathEscapesWorkspaceError,
    Workspace,
)

_SCHEMA = 2
"""Bumped when a saved shape changes, so an older build's answers are worked out again."""
_GONE = "gone"


@dataclass(frozen=True)
class LeadPicture:
    """A listing's first gallery image and its cache tokens when it is a template mockup."""

    entry: MediaEntry
    versions: PictureVersions | None = None


@dataclass(frozen=True)
class ListingRow:
    name: str
    listing: Listing | None
    status: ListingStatus
    issues: list[Issue]
    gestures: tuple[ListingGesture, ...]
    etsy_listing_id: int | None
    printify_product_id: str | None
    design_backdrop: Backdrop | None = None
    design_version: str | None = None


@dataclass(frozen=True)
class _Indexed:
    facts_key: str
    deps: dict[Path, str]
    """Each file and folder read, with its digest then."""
    lead: LeadPicture | None
    etsy_state: str | None = None
    row: ListingRow | None = None
    """``None`` when only the lead picture was asked for."""


_INDEXED = TypeAdapter(_Indexed)
_ENTRIES: BoundedCache[str, dict[str, _Indexed]] = BoundedCache(64)


@dataclass(frozen=True)
class _Shared:
    """What every listing's answer depends on, worked out once per gathered facts."""

    key: str
    templates: dict[Path, str]


_SHARED: WeakKeyDictionary[WorkspaceFacts, _Shared] = WeakKeyDictionary()


class ListingIndex:
    """One request's use of the index: each file and folder is looked at once."""

    def __init__(self, workspace: Workspace, facts: WorkspaceFacts) -> None:
        self._workspace = workspace
        self._entries = _saved(workspace)
        self._shared = _shared(workspace, facts)
        self._stamps: dict[Path, str] = {}
        self._changed: dict[str, _Indexed] = {}

    def etsy_listing_id(self, name: str) -> int | None:
        lock = self._workspace.lock_file(name)
        entry = self._entries.get(name)
        if entry is not None and entry.row and entry.deps.get(lock) == self._stamp(lock):
            return entry.row.etsy_listing_id
        return remote_ids_from(Lockfile.read(lock))[0]

    def row(
        self,
        name: str,
        etsy_state: str | None,
        compute: Callable[[], tuple[ListingRow, LeadPicture | None]],
    ) -> ListingRow:
        entry = self._entries.get(name)
        if (
            entry is not None
            and entry.row is not None
            and entry.etsy_state == etsy_state
            and self._current(entry)
        ):
            return entry.row
        row, lead = compute()
        deps = self._deps(name, row.listing)
        self._put(name, _Indexed(self._shared.key, deps, lead, etsy_state, row))
        return row

    def update(self, row: ListingRow) -> None:
        entry = self._entries.get(row.name)
        if entry is not None:
            self._put(row.name, replace(entry, row=row))

    def lead(
        self, name: str, compute: Callable[[], tuple[Listing, LeadPicture | None] | None]
    ) -> LeadPicture | None:
        """No picture depends on the lockfile, so a deploy leaves the saved one standing."""
        entry = self._entries.get(name)
        if entry is not None and self._current(entry, but=self._workspace.lock_file(name)):
            return entry.lead
        found = compute()
        if found is None:
            return None
        listing, lead = found
        self._put(name, _Indexed(self._shared.key, self._deps(name, listing), lead))
        self.save()
        return lead

    def save(self) -> None:
        changed = self._changed.items()
        if changed and self._workspace.root.is_dir():
            rows = [(name, "", _INDEXED.dump_json(entry).decode()) for name, entry in changed]
            Derived.of(self._workspace, LISTING_INDEX).put_many(rows)

    def drop_all_but(self, names: Collection[str]) -> None:
        for name in set(self._entries) - set(names):
            self._entries.pop(name, None)
            Derived.of(self._workspace, LISTING_INDEX).remove(name)

    def _put(self, name: str, entry: _Indexed) -> None:
        self._entries[name] = self._changed[name] = entry

    def _current(self, entry: _Indexed, *, but: Path | None = None) -> bool:
        return entry.facts_key == self._shared.key and all(
            self._stamp(path) == stamp for path, stamp in entry.deps.items() if path != but
        )

    def _stamp(self, path: Path) -> str:
        known = self._shared.templates.get(path) or self._stamps.get(path)
        if known is None:
            known = self._stamps[path] = _stamp(path)
        return known

    def _deps(self, name: str, listing: Listing | None) -> dict[Path, str]:
        paths = [
            self._workspace.listing_file(name),
            self._workspace.lock_file(name),
            self._workspace.listing_dir(name) / layout.LISTING_LAYERS_DIR,
        ]
        if listing is not None:
            paths.extend(_read_for(self._workspace, name, listing))
        return {path: self._stamp(path) for path in paths}


def etsy_copy(workspace: Workspace) -> Iterator[tuple[str, EtsyListingConfig]]:
    """Every listing's name and ``etsy:`` block, which ``listing.yaml`` alone decides: a saved
    row serves it whatever else about the listing changed, and none is worked out or replaced."""
    entries = _saved(workspace)
    for name in workspace.listing_directory_names():
        file = workspace.listing_file(name)
        stamp = _stamp(file)
        if stamp == _GONE:
            continue
        entry = entries.get(name)
        row = entry.row if entry is not None and entry.deps.get(file) == stamp else None
        listing = row.listing if row is not None else None
        yield name, (listing or workspace.load_listing(name)).etsy


def _saved(workspace: Workspace) -> dict[str, _Indexed]:
    root = str(workspace.root).casefold()
    return _ENTRIES.get_or_compute(root, lambda: _load(workspace))


def _read_for(workspace: Workspace, name: str, listing: Listing) -> Iterator[Path]:
    home = workspace.listing_dir(name)
    for ref in _file_refs(listing):
        with suppress(InvalidRefError):
            yield workspace.resolve_ref(ref, listing_dir=home)
    if listing.etsy.description.ref is not None:
        with suppress(PathEscapesWorkspaceError):
            yield workspace.common_copy_file(listing.etsy.description.ref)
    for template in _templates(listing):
        with suppress(InvalidNameError):
            yield workspace.template_config_file(template)
            yield workspace.template_dir(template)
    if listing.kind == "custom":
        yield workspace.listing_samples_dir(name)
    if any(isinstance(entry, TemplateMediaEntry) and entry.layers for entry in listing.media):
        yield home


def _file_refs(listing: Listing) -> Iterator[str]:
    yield from (ref for ref in listing.design.values() if ref is not None)
    if listing.custom is not None and listing.custom.style_reference is not None:
        yield listing.custom.style_reference
    for entry in listing.media:
        if isinstance(entry, str) and media_kind(entry) == "video":
            yield entry


def _templates(listing: Listing) -> Iterator[str]:
    yield from (entry.template for entry in listing.media if isinstance(entry, TemplateMediaEntry))
    yield from listing.template_positions or ()
    if listing.etsy.variation_images is not None:
        yield listing.etsy.variation_images
    if listing.custom is not None and listing.custom.proof_mockup is not None:
        yield listing.custom.proof_mockup.template


def _shared(workspace: Workspace, facts: WorkspaceFacts) -> _Shared:
    known = _SHARED.get(facts)
    if known is None:
        read = (
            workspace.root / layout.SHOP_FILE,
            workspace.root / layout.GARMENT_PROFILES_DIR,
            workspace.graphic_components_dir(),
            workspace.common_media_dir(),
            workspace.stickers_dir(),
            workspace.settings_file(),
        )
        root, currency = str(workspace.root).casefold(), workspace.defaults.etsy.currency
        known = _SHARED[facts] = _Shared(
            _digest((_SCHEMA, root, currency, *map(_stamp, read))),
            {workspace.template_dir(name): _digest(v) for name, v in facts.templates_token},
        )
    return known


def _stamp(path: Path) -> str:
    try:
        found = path.stat()
        folder = S_ISDIR(found.st_mode)
        return _digest(tree_version(path) if folder else file_version(path, found))
    except OSError:
        return _GONE


def _digest(value: object) -> str:
    return hashlib.sha256(repr(value).encode()).hexdigest()


def _load(workspace: Workspace) -> dict[str, _Indexed]:
    context = {"currency": workspace.defaults.etsy.currency}
    entries: dict[str, _Indexed] = {}
    for name, saved in Derived.of(workspace, LISTING_INDEX).all().items():
        with suppress(ValidationError):
            entries[name] = _INDEXED.validate_json(saved, context=context)
    return entries
