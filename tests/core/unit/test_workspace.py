from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from etsy_listings.core.config.errors import ConfigLoadError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.trees import remove_tree
from etsy_listings.core.workspace.workspace import (
    AmbiguousColourSuffixError,
    InvalidNameError,
    InvalidRefError,
    PathEscapesWorkspaceError,
    Workspace,
    WorkspaceNotFoundError,
)

from tests.support.environment import clear_env
from tests.support.refusals import refuse_reads


def test_prune_previews_keeps_current_images_and_removes_folders_that_keep_none(
    ws: Workspace,
) -> None:
    current = ws.preview_file("take-a-hike", "flat-lay-01", "moss", "current")
    stale = ws.preview_file("take-a-hike", "flat-lay-01", "moss", "stale")
    removed = ws.preview_file("take-a-hike", "removed", None, "old")
    layered = ws.layer_preview_file("take-a-hike", "moss", "current")
    stale_layered = ws.layer_preview_file("take-a-hike", "moss", "stale")
    for path in (current, stale, removed, layered, stale_layered):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"preview")

    ws.prune_previews("take-a-hike", {current, layered})
    assert (current.read_bytes(), layered.read_bytes()) == (b"preview", b"preview")
    assert not any(path.exists() for path in (stale, stale_layered, removed.parent))

    ws.prune_previews("take-a-hike", {current})
    assert current.is_file()
    assert not layered.exists()


def test_discover_finds_root_from_nested_cwd(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arranged, not inherited: a contributor's shell may export a workspace
    # root, which discovery deliberately prefers over walking up (T03).
    clear_env(monkeypatch, layout.ROOT_ENV_VAR)
    nested = workspace_root / "listings" / "take-a-hike"
    ws = Workspace.discover(start=nested)
    assert ws.root == workspace_root.resolve()


def test_discover_prefers_an_override_then_the_environment_to_walking_up(
    ws: Workspace, workspace_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert Workspace.discover(start=tmp_path, root_override=workspace_root).root == ws.root
    monkeypatch.setenv("ETSY_LISTINGS_ROOT", str(workspace_root))
    assert Workspace.discover(start=tmp_path).root == ws.root


def test_discover_raises_when_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_env(monkeypatch, layout.ROOT_ENV_VAR)
    with pytest.raises(WorkspaceNotFoundError):
        Workspace.discover(start=tmp_path)


def test_resolve_within_root(ws: Workspace) -> None:
    resolved = ws.resolve("designs/take-a-hike.png", relative_to=ws.root)
    assert resolved == (ws.root / "designs" / "take-a-hike.png").resolve()


@pytest.mark.parametrize(
    ("ref", "relative_to"),
    [
        ("../../../outside.png", "listings/take-a-hike"),
        ("/etc/passwd", ""),
        (r"C:\Windows\System32\config", ""),
        ("C:secrets.txt", ""),
        ("\\\\server\\share\\file.txt", ""),
    ],
    ids=["parent-escape", "posix-absolute", "drive-absolute", "drive-relative", "unc"],
)
def test_resolve_rejects_a_path_outside_the_root(ws: Workspace, ref: str, relative_to: str) -> None:
    with pytest.raises(PathEscapesWorkspaceError):
        ws.resolve(ref, relative_to=ws.root / relative_to)


@pytest.mark.skipif(os.name != "nt", reason="the extended-length prefix exists only on Windows")
def test_resolve_accepts_a_path_windows_returns_in_extended_length_form(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ntpath.realpath keeps the `\\?\` prefix when its two lookups of a path
    # disagree -- a directory another thread creates in between, or a path
    # past MAX_PATH -- so a path inside a plain-form root can come back
    # prefixed. It is still inside the workspace.
    plain_resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self: Path("\\\\?\\" + str(plain_resolve(self))))

    resolved = ws.resolve("mockup-templates/flat-lay-01/_renderer/masks", relative_to=ws.root)

    assert resolved == ws.root / "mockup-templates" / "flat-lay-01" / "_renderer" / "masks"


@pytest.mark.skipif(os.name != "nt", reason="symlink escape test targets Windows path semantics")
def test_resolve_rejects_symlink_escape(ws: Workspace, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.png").write_text("secret")
    link = ws.root / "designs" / "escape-link"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("creating symlinks requires elevated privileges on this machine")

    with pytest.raises(PathEscapesWorkspaceError):
        ws.resolve("escape-link/secret.png", relative_to=ws.root / "designs")


class TestResolveRef:
    """ADR-0046: every path in `listing.yaml` is a ref with two roots."""

    @pytest.mark.parametrize(
        ("ref", "path"),
        [
            ("designs/take-a-hike.png", "designs/take-a-hike.png"),
            ("pricing-plans/tees/basic.yaml", "pricing-plans/tees/basic.yaml"),
            ("./close-up.mp4", "listings/take-a-hike/close-up.mp4"),
            ("./shots/back.png", "listings/take-a-hike/shots/back.png"),
        ],
    )
    def test_a_ref_is_under_the_workspace_or_with_a_dot_under_the_listing(
        self, ws: Workspace, ref: str, path: str
    ) -> None:
        listing_dir = ws.listing_dir("take-a-hike")
        assert ws.resolve_ref(ref, listing_dir=listing_dir) == ws.root / path

    @pytest.mark.parametrize(
        ("ref", "said"),
        [
            *(
                (ref, r"'\.\.'")
                for ref in [
                    "designs/../listings/x/secret.png",
                    "./shots/../../other/listing.yaml",
                    "common-media/..",
                    "..",
                    "../../designs/take-a-hike.png",
                ]
            ),
            # Windows reads a rooted POSIX path as drive-relative: inside no root.
            ("/etc/passwd", "escapes" if os.name == "nt" else "absolute"),
            *(
                (ref, "absolute")
                for ref in ["C:\\Windows\\x.png", "C:x.png", "//server/share/x.png"]
            ),
            ("designs\\take-a-hike.png", "backslash"),
            *((ref, "empty") for ref in ["", "./", "."]),
        ],
    )
    def test_a_ref_that_is_not_plainly_under_a_root_is_refused(
        self, ws: Workspace, ref: str, said: str
    ) -> None:
        with pytest.raises(InvalidRefError, match=said) as caught:
            ws.resolve_ref(ref, listing_dir=ws.listing_dir("x"))
        assert isinstance(caught.value, ConfigLoadError)
        assert caught.value.path == ws.listing_dir("x") / "listing.yaml"

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need elevation on Windows")
    def test_it_still_refuses_a_symlink_out_of_the_root(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        (ws.root / "designs" / "escape-link").symlink_to(outside)
        with pytest.raises(InvalidRefError, match="escapes"):
            ws.resolve_ref("designs/escape-link/secret.png", listing_dir=ws.listing_dir("x"))


def test_layout_accessors_point_at_the_documented_locations(ws: Workspace) -> None:
    listing, tee = "take-a-hike", "heavyweight-tee"
    located = {
        "exceptions.yaml": ws.exceptions_file(),
        "prompts/seo.md": ws.seo_prompt_file(),
        "pricing-plans": ws.pricing_plans_dir(),
        "listings/take-a-hike/listing.yaml": ws.listing_file(listing),
        "listings/take-a-hike/state.lock.json": ws.lock_file(listing),
        "garment-profiles/cc-1717.yaml": ws.garment_profile_file("cc-1717"),
        # Named in full: a shared file may be a JPEG or a video, in a folder of its own.
        "common-media/size-guide.png": ws.common_media_file("size-guide.png"),
        "common-media/videos/intro.mp4": ws.common_media_file("videos/intro.mp4"),
        "listing-templates/heavyweight-tee": ws.listing_template_dir(tee),
        "listing-templates/heavyweight-tee/template.yaml": ws.listing_template_file(tee),
        "listing-templates/heavyweight-tee/assets": ws.listing_template_assets_dir(tee),
        "mockup-templates/flat-lay-01": ws.template_dir("flat-lay-01"),
        "mockup-templates/flat-lay-01/template.yaml": ws.template_config_file("flat-lay-01"),
        "mockup-templates/flat-lay-01/_renderer/derived": ws.template_derived_dir("flat-lay-01"),
        "mockup-templates/flat-lay-01/black.png": ws.template_base_image("flat-lay-01", "black"),
        "mockup-templates/chart/scene.png": ws.template_scene_image("chart"),
        ".cache/catalog/blueprints.json": ws.cache("catalog", "blueprints.json"),
        ".cache/market/snapshots/take-a-hike.json": ws.market_snapshot_file(listing),
        ".cache/renders/take-a-hike": ws.renders_dir(listing),
        ".cache/renders/take-a-hike/flat/black.png": ws.render_file(listing, "flat", "black"),
        ".cache/renders/take-a-hike/chart/scene.png": ws.render_file(listing, "chart"),
        ".cache/previews/take-a-hike": ws.preview_dir(listing),
        ".cache/previews/take-a-hike/flat/black-beef.png": ws.preview_file(
            listing, "flat", "black", "beef"
        ),
        ".cache/previews/take-a-hike/chart/scene-beef.png": ws.preview_file(
            listing, "chart", None, "beef"
        ),
    }
    assert located == {path: ws.root / path for path in located}


def _write_empty(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"")


def _names_under(folder: Path, files: list[Path]) -> list[str]:
    return [path.relative_to(folder).as_posix() for path in files]


def test_common_media_files_lists_every_image_and_video_recursively(ws: Workspace) -> None:
    shared = ws.root / "common-media"
    media = ["care.JPG", "clip.MOV", "photo.jpeg", "size-guide.png", "videos/intro.mp4"]
    _write_empty(shared, *reversed(media), "notes.txt", "videos/raw.webm")

    assert _names_under(shared, ws.common_media_files()) == media


@pytest.mark.skipif(os.name == "nt", reason="symlinks need elevation on Windows")
def test_common_media_refuses_a_symlink_out_of_common_media(ws: Workspace) -> None:
    """Inside the root is not enough: `shop.yaml` behind a `.png` name is not
    a shared picture, and neither listed nor served."""
    shared = ws.root / "common-media"
    shared.mkdir()
    (shared / "shop.png").symlink_to(ws.root / "shop.yaml")

    assert ws.common_media_files() == []
    with pytest.raises(InvalidNameError):
        ws.common_media_file("shop.png")


class TestListingMediaFiles:
    """A listing's own files, the `./` half of `media:`.

    A security boundary: the listing name and the path both arrive from
    URLs, and the directory also holds `listing.yaml` and the lockfile, which
    are no business of a picture endpoint."""

    def test_lists_and_resolves_every_image_and_video_and_nothing_else(self, ws: Workspace) -> None:
        listing = ws.listing_dir("take-a-hike")
        media = ["a.mov", "close-up.MP4", "shots/back.png", "shots/detail.jpeg"]
        _write_empty(listing, *reversed(media), "notes.txt", "state.lock.json")

        assert _names_under(listing, ws.listing_media_files("take-a-hike")) == media
        assert ws.listing_media_file("take-a-hike", "shots/back.png") == listing / "shots/back.png"

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need elevation on Windows")
    def test_neither_lists_nor_resolves_a_symlink_out_of_the_listing(self, ws: Workspace) -> None:
        """Inside the root is not enough: a link to another listing's files, or
        to `shop.yaml` behind a `.png` name, is outside this listing."""
        listing = ws.listing_dir("take-a-hike")
        (listing / "shop.png").symlink_to(ws.root / "shop.yaml")
        (listing / "design.png").symlink_to(ws.root / "designs" / "take-a-hike.png")
        (listing / "self.png").symlink_to(listing / "listing.yaml")

        assert ws.listing_media_files("take-a-hike") == []
        for path in ("shop.png", "design.png"):
            with pytest.raises(InvalidNameError):
                ws.listing_media_file("take-a-hike", path)


@pytest.mark.parametrize(
    "ref",
    [
        "designs/take-a-hike.png",
        "orders/4271093384/proofs/1/mockup.png",
        "orders/not-a-receipt/versions/v1.png",
        "listings/take-a-hike/../other/samples/p.png",
        "listings/take-a-hike/listing.yaml",
        "shop.yaml",
    ],
)
def test_a_mockup_design_is_an_image_among_an_orders_pictures_or_a_listings_files(
    ws: Workspace, ref: str
) -> None:
    with pytest.raises(InvalidNameError):
        ws.mockup_design(ref)


def test_common_copy_files_lists_the_shared_bodies(ws: Workspace) -> None:
    _write_empty(ws.root / "common-copy", "comfort-colors.md", "care.md", "notes.txt")

    assert [p.name for p in ws.common_copy_files()] == ["care.md", "comfort-colors.md"]


def test_listing_names_are_directories_with_a_listing_file_or_a_lockfile(ws: Workspace) -> None:
    """A lockfile-only directory still lists: its yaml is gone, and the row still appears."""
    (ws.root / "listings" / "not-a-listing").mkdir()
    orphan = ws.root / "listings" / "orphan"
    orphan.mkdir()
    (orphan / "state.lock.json").write_text("{}", encoding="utf-8")
    assert ws.listing_names() == ["orphan", "take-a-hike"]


def test_template_names_lists_only_calibrated_templates_unless_asked(ws: Workspace) -> None:
    """A directory without a template.yaml has no kind and no geometry to pick; the calibrator,
    which writes that file, has to see it."""
    (ws.root / "mockup-templates" / "not-calibrated-yet").mkdir()
    _write_empty(ws.root / "mockup-templates", "stray.png")

    calibrated = ["colour-chart-01", "flat-lay-01"]
    assert ws.template_names() == calibrated
    assert ws.template_names(include_uncalibrated=True) == [*calibrated, "not-calibrated-yet"]


def test_a_templates_photos_are_everything_but_the_scene(ws: Workspace) -> None:
    assert ws.template_colours("flat-lay-01") == ["black", "blue-jean", "ivory", "moss"]
    assert ws.template_colours("colour-chart-01") == []  # one photo, and it is the scene


@pytest.mark.parametrize(
    ("photos", "colour", "found"),
    [
        # A vendor's pack shares one prefix across every file.
        (["cc-flat-black.png", "cc-flat-blue-jean.png"], "black", "cc-flat-black.png"),
        (["cc-flat-black.png", "cc-flat-blue-jean.png"], "blue-jean", "cc-flat-blue-jean.png"),
        (["flat-lay-flo-blue.png"], "flo-blue", "flat-lay-flo-blue.png"),
        (["flat-lay-flo-blue.png"], "o-blue", "o-blue.png"),
        (["black.png", "vendor-black.png"], "black", "black.png"),
        # No photo of it: the caller's own error names the exact path.
        (["black.png"], "teal", "teal.png"),
    ],
)
def test_a_colours_photo_is_its_own_name_or_its_whole_trailing_segments(
    ws: Workspace, photos: list[str], colour: str, found: str
) -> None:
    pack = ws.template_dir("vendor-pack")
    _write_empty(pack, *photos)

    assert ws.template_base_image("vendor-pack", colour) == pack / found


def test_template_base_image_refuses_an_ambiguous_suffix_match(ws: Workspace) -> None:
    _write_empty(ws.template_dir("vendor-pack"), "front-black.png", "back-black.png")

    with pytest.raises(AmbiguousColourSuffixError):
        ws.template_base_image("vendor-pack", "black")


def test_a_template_directory_that_is_not_there_answers_empty_not_raises(
    ws: Workspace,
) -> None:
    assert ws.has_template("flat-lay-01") is True
    assert ws.has_template("never-existed") is False
    assert ws.template_photos("never-existed") == []
    assert ws.template_colours("never-existed") == []


def test_test_design_names_lists_uploaded_targets_by_their_id(ws: Workspace) -> None:
    """The id the library offers is the filename stem, which is what
    ``test_design_file`` resolves back -- so the two have to agree, and they
    agree by being written here together."""
    assert ws.test_design_names() == []

    ws.test_designs_dir().mkdir(parents=True)
    ws.test_design_file("ink-weight").write_bytes(b"")

    assert ws.test_design_names() == ["ink-weight"]


def test_workspace_loads_listing_with_the_workspace_currency(ws: Workspace) -> None:
    """The workspace owns shop.yaml, so callers never pass `currency=`
    themselves -- the one argument it was possible to get quietly wrong."""
    listing = ws.load_listing("take-a-hike")
    assert listing.prices["S"].currency == ws.defaults.etsy.currency


def test_workspace_loads_garment_profile_and_exceptions(ws: Workspace) -> None:
    blueprint = ws.load_garment_profile("comfort-colors-1717").blueprint
    assert (blueprint.brand, blueprint.model) == ("Comfort Colors", "1717")
    assert blueprint.title == "Unisex Garment-Dyed T-shirt"
    assert ws.load_exceptions().root == {}  # absent exceptions.yaml means "no exceptions"


def test_pricing_plans_are_found_at_any_depth_and_loaded_in_the_shops_currency(
    ws: Workspace,
) -> None:
    plans = ws.pricing_plans_dir()
    (plans / "comfort-colors-1717").mkdir(parents=True)
    document = "garment_profile: comfort-colors-1717\nprices:\n  S: 100 NOK\n"
    files = [plans / "comfort-colors-1717" / "premium.yaml", plans / "launch-low.yaml"]
    for path in files:
        path.write_text(document, encoding="utf-8")

    assert ws.pricing_plan_files() == files
    plan = ws.load_pricing_plan(files[1])
    assert plan.garment_profile == "comfort-colors-1717"
    assert plan.prices["S"].currency == ws.defaults.etsy.currency


def test_remove_tree_survives_a_read_only_directory(tmp_path: Path) -> None:
    """A tree this project owns is deletable whatever flag the filesystem has
    put on it -- a workspace synced by Google Drive arrives with every
    directory marked read-only, which Windows turns into a bare "Access is
    denied" on the final `rmdir` of each one.

    The two platforms refuse at different points, which is why the fixture has
    both a read-only directory and a file inside it: Windows blocks removing
    the directory itself, POSIX blocks unlinking its entries. One assertion
    covers both.
    """
    root = tmp_path / "listing"
    protected = root / "renders"
    protected.mkdir(parents=True)
    (protected / "black.png").write_bytes(b"png")
    protected.chmod(stat.S_IREAD | stat.S_IEXEC)

    remove_tree(root)

    assert not root.exists()


def test_remove_tree_still_raises_a_refusal_it_cannot_widen(tmp_path: Path) -> None:
    """The hook widens exactly one refusal. A path that is not there at all is
    not a permission problem, and must not be quietly swallowed on the way to
    looking like a successful delete."""
    with pytest.raises(FileNotFoundError):
        remove_tree(tmp_path / "never-existed")


class TestListingTemplateLayout:
    """ADR-0047: listing templates live under `listing-templates/<name>/`, and only
    `Workspace` knows that -- names from URLs pass the single-segment rule."""

    @pytest.fixture
    def tee(self, ws: Workspace) -> Path:
        """A listing template with one file of its own, ``assets/chart.png``."""
        path = ws.listing_template_file("heavyweight-tee")
        _write_empty(path.parent, "assets/chart.png")
        path.write_text(
            "garment_profile: comfort-colors-1717\ncolors: [black]\nmedia: []\n", encoding="utf-8"
        )
        return path.parent

    def test_names_are_the_directories_holding_a_template_file(self, ws: Workspace) -> None:
        assert ws.listing_template_names() == []

        _write_empty(
            ws.root / "listing-templates", "tee/template.yaml", "crew/template.yaml", "half/a.png"
        )
        assert ws.listing_template_names() == ["crew", "tee"]

    def test_remove_takes_the_whole_directory(self, ws: Workspace, tee: Path) -> None:
        ws.remove_listing_template(tee.name)

        assert not tee.exists()

    def test_its_own_files_are_the_ones_under_assets_only(self, ws: Workspace, tee: Path) -> None:
        _write_empty(tee, "stray.png")

        assert ws.listing_template_media_files(tee.name) == [tee / "assets" / "chart.png"]
        assert ws.listing_template_media_file(tee.name, "assets/chart.png") == (
            tee / "assets" / "chart.png"
        )
        with pytest.raises(InvalidNameError):
            ws.listing_template_media_file(tee.name, "template.yaml")

    def test_a_ref_is_under_the_workspace_or_with_a_dot_under_the_template(
        self, ws: Workspace, tee: Path
    ) -> None:
        own = ws.resolve_template_ref("./assets/chart.png", template=tee.name)
        shared = ws.resolve_template_ref("common-media/chart.png", template=tee.name)
        assert own == tee / "assets" / "chart.png"
        assert shared == ws.root / "common-media" / "chart.png"

        with pytest.raises(InvalidRefError) as caught:
            ws.resolve_template_ref("./../x.png", template=tee.name)
        assert caught.value.path == tee / "template.yaml"

    def test_one_read_while_it_is_replaced_still_loads(
        self, ws: Workspace, tee: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``template.yaml`` is written atomically, and Windows refuses to open it while the
        editor's save is replacing it; the read waits that out."""
        refuse_reads(monkeypatch, 3)

        assert ws.load_listing_template(tee.name).colors == ["black"]


def test_design_files_lists_only_flat_pngs(ws: Workspace) -> None:
    _write_empty(ws.root / "designs", "notes.txt", "archive/old.png")

    assert [p.name for p in ws.design_files()] == ["take-a-hike.png"]


@pytest.mark.parametrize(
    "listed",
    [
        Workspace.common_media_files,
        Workspace.common_copy_files,
        Workspace.pricing_plan_files,
        Workspace.template_names,
        Workspace.design_files,
        lambda ws: ws.listing_media_files("no-such-listing"),
    ],
    ids=["common-media", "common-copy", "pricing-plans", "templates", "designs", "listing-media"],
)
def test_a_listing_is_empty_when_its_directory_is_absent(
    tmp_path: Path, listed: Callable[[Workspace], list[object]]
) -> None:
    """A workspace that has never needed one of these folders still lists."""
    shop = "etsy:\n  shop_id: 1\n  currency: NOK\n"
    (tmp_path / "shop.yaml").write_text(shop, encoding="utf-8")
    assert listed(Workspace.discover(root_override=tmp_path)) == []


def test_design_content_hash_tolerates_an_empty_slot(ws: Workspace) -> None:
    """A light/dark pair saved before both files are chosen still has an
    identity, and emptying a slot changes it -- the whole map is hashed,
    ``null`` slots included (multi-artwork plan, *Settled decisions*)."""
    listing_dir = ws.listing_dir("take-a-hike")
    partial = ws.design_content_hash(
        {"on-light": None, "on-dark": "designs/take-a-hike.png"}, listing_dir=listing_dir
    )
    without = ws.design_content_hash(
        {"on-dark": "designs/take-a-hike.png"}, listing_dir=listing_dir
    )
    empty_pair = ws.design_content_hash(
        {"on-light": None, "on-dark": None}, listing_dir=listing_dir
    )

    assert partial is not None
    assert empty_pair is not None
    assert len({partial, without, empty_pair}) == 3


_SEGMENTS = ["..", ".", "", "../escape", "nested/name", "back\\slash", "C:evil"]
_ESCAPES = ["../../shop.yaml", "shots/../../../shop.yaml", "../other/x.png"]
NAME_REFUSALS: dict[str, tuple[Callable[[Workspace, str], object], list[str]]] = {
    # It takes names from URLs: a security boundary.
    "common_media_file": (
        Workspace.common_media_file,
        [
            "../shop.yaml",
            "videos/../../shop.yaml",
            "",
            "a//b.png",
            "C:x.png",
            "a\\b.png",
            "notes.txt",
        ],
    ),
    "listing_media_files": (Workspace.listing_media_files, ["..", "../take-a-hike", "", "a\\b"]),
    "listing_media_file": (
        lambda ws, path: ws.listing_media_file("take-a-hike", path),
        [
            "listing.yaml",
            "state.lock.json",
            *_ESCAPES,
            "",
            "a//b.png",
            "C:x.png",
            "a\\b.png",
            "notes.txt",
        ],
    ),
    # Names reach these from config files and from URLs, so a traversal attempt must be
    # refused before it is ever joined to the root.
    "template_dir": (Workspace.template_dir, _SEGMENTS),
    "listing_file": (Workspace.listing_file, _SEGMENTS),
    "listing_template_dir": (Workspace.listing_template_dir, ["", "..", "a/b", "a\\b", "C:x"]),
    "renders_dir": (Workspace.renders_dir, ["../escape"]),
    "market_snapshot_file": (Workspace.market_snapshot_file, ["../escape"]),
    # A caller must strip a hash's `sha256:` prefix before handing it here: a colon is
    # refused the same way a `..` component in a name would be.
    "preview_file": (
        lambda ws, digest: ws.preview_file("take-a-hike", "flat-lay-01", "black", digest),
        ["sha256:deadbeef"],
    ),
}


@pytest.mark.parametrize(
    ("accessor", "name"),
    [(accessor, name) for accessor, (_, names) in NAME_REFUSALS.items() for name in names],
)
def test_an_accessor_refuses_a_name_that_could_leave_its_directory(
    ws: Workspace, accessor: str, name: str
) -> None:
    with pytest.raises(InvalidNameError):
        NAME_REFUSALS[accessor][0](ws, name)
