"""Fulfilment's print file (technical design, *Print files and fulfilment*; plan PR 16): the
approved version, already cut out to print, is checked with the print gates, then moves on to
``finishing``. A failed check blocks the order with its reason, and a print file the design
agent or the seller supplied is checked instead."""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw

from etsy_listings.core.application.orders import fulfilment
from etsy_listings.core.application.orders.fulfilment import (
    make_print_file,
    make_print_files,
    print_anyway,
    supply_print_file,
)
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.imaging.checks import NOT_TRANSPARENT, print_gate_problems
from etsy_listings.core.orders import transitions
from etsy_listings.core.orders.model import BlockedReason
from etsy_listings.core.orders.transitions import TransitionRefusedError
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.custom_order import BoughtOrder
from tests.support.orders import assert_regular_order_untouched, seed_regular_order
from tests.support.print_files import AT, approved_order, cut_design, key_design, print_png

VERSION = f"{layout.ORDER_VERSIONS_DIR}/v1.png"
PRINT_FILE = f"{layout.ORDER_PRINT_DIR}/{layout.ORDER_PRINT_FILE}"

pytestmark = pytest.mark.custom_listing


def _approved(workspace: Workspace, design: bytes, receipt: int = 4271093384) -> BoughtOrder:
    order = BoughtOrder(workspace, receipt)
    approved_order(order.store, receipt, design)
    return order


@pytest.fixture
def order(workspace: Workspace) -> BoughtOrder:
    return _approved(workspace, cut_design())


@pytest.fixture
def other(workspace: Workspace) -> BoughtOrder:
    """A second approved order, which the job comes to first."""
    return _approved(workspace, cut_design(), 4270811257)


@pytest.fixture
def failed(workspace: Workspace) -> BoughtOrder:
    """An order blocked by a print gate."""
    order = _approved(workspace, cut_design(hatched=True))
    make_print_file(workspace, order.receipt, at=AT)
    return order


def _make(order: BoughtOrder) -> str:
    return make_print_file(order.workspace, order.receipt, at=AT).status


def _blocked(order: BoughtOrder) -> BlockedReason:
    part = order.part
    assert part.status == "blocked"
    assert part.blocked_reason is not None
    return part.blocked_reason


def _shown_images(order: BoughtOrder) -> list[dict[str, str]]:
    [images] = [note["images"] for note in order.payloads("app") if note.get("images")]
    return [{"path": image["path"], "alt": image["alt"]} for image in images]


def _png(mode: str, size: tuple[int, int] = (4500, 5400)) -> bytes:
    """A design that fills most of ``size``: opaque when ``mode`` has no transparency."""
    image = Image.new(mode, size)
    width, height = size
    ImageDraw.Draw(image).ellipse((400, 400, width - 400, height - 400), fill=(30, 90, 160))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _supply(order: BoughtOrder, contents: bytes, version: str = "v1") -> None:
    """The design agent's own print file for ``version``."""
    folder = order.folder / layout.ORDER_PRINT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / layout.ORDER_SUPPLIED_PRINT_FILE).write_bytes(contents)
    meta = f'{{"version": "{version}"}}'
    (folder / layout.ORDER_SUPPLIED_PRINT_META).write_bytes(meta.encode())


def test_the_approved_design_is_the_print_file_the_timeline_shows(order: BoughtOrder) -> None:
    assert _make(order) == "finishing"

    printed = (order.folder / PRINT_FILE).read_bytes()
    assert printed == (order.folder / VERSION).read_bytes()
    assert print_gate_problems(printed, semi_limit=0.025, required=(4050, 4860)) == []
    assert _shown_images(order) == [{"path": "print/print.png", "alt": "The print file"}]


def test_the_timeline_shows_the_print_file_that_failed_its_checks(failed: BoughtOrder) -> None:
    assert _shown_images(failed) == [{"path": "versions/v1.png", "alt": "The print file"}]
    assert failed.workspace.order_image(failed.receipt, "versions/v1.png").is_file()


@pytest.mark.parametrize(
    ("design", "reason"),
    [
        (key_design(), NOT_TRANSPARENT),
        (cut_design(hatched=True), "semi-transparent"),
        (b"not an image", "not an image"),
        (None, "no design file"),
    ],
    ids=["still on its background", "gate", "unreadable", "missing"],
)
def test_a_failed_step_blocks_the_order_with_its_reason(
    workspace: Workspace, design: bytes | None, reason: str
) -> None:
    order = _approved(workspace, design or b"")
    if design is None:
        (order.folder / VERSION).unlink()

    _make(order)

    blocked = _blocked(order)
    assert (blocked.cause, blocked.resume) == ("print_file", "approved")
    assert reason in blocked.detail
    assert not (order.folder / PRINT_FILE).exists()


@pytest.mark.parametrize(("version", "prints"), [("v1", "supplied"), ("v0", "approved")])
def test_a_supplied_print_file_prints_only_for_the_version_it_was_made_for(
    order: BoughtOrder, version: str, prints: str
) -> None:
    """The buyer can ask for changes after it was supplied, and approve a later version."""
    _supply(order, print_png(), version)

    assert _make(order) == "finishing"

    files = {"supplied": print_png(), "approved": (order.folder / VERSION).read_bytes()}
    assert (order.folder / PRINT_FILE).read_bytes() == files[prints]


def test_a_supplied_print_file_that_fails_a_gate_blocks_the_order(order: BoughtOrder) -> None:
    _supply(order, _png("RGB"))

    _make(order)

    assert NOT_TRANSPARENT in _blocked(order).detail


def test_a_supplied_file_too_small_for_the_print_area_is_blocked_with_the_size_it_needs(
    order: BoughtOrder,
) -> None:
    _supply(order, _png("RGBA", (3000, 3600)))

    _make(order)

    assert _blocked(order).problems == [
        "3000x3600 is too small for the garment's print area: it needs at least 4050x4860."
    ]


def test_an_unexpected_failure_blocks_that_order_and_the_job_goes_on(
    order: BoughtOrder, other: BoughtOrder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_: object, **__: object) -> None:
        raise PermissionError("print.png is open in another program")

    monkeypatch.setattr(fulfilment, "print_gate_problems", locked)

    make_print_files(order.workspace, now=AT)

    assert "open in another program" in _blocked(order).detail
    assert "open in another program" in _blocked(other).detail


def test_the_job_makes_print_files_only_for_approved_custom_orders(
    order: BoughtOrder, other: BoughtOrder
) -> None:
    detail = "earlier failure"
    transitions.blocked(other.store, other.receipt, cause="print_file", detail=detail, at=AT)
    regular = seed_regular_order(order.workspace, at=AT)

    make_print_files(order.workspace, now=AT)

    assert order.status == "finishing"
    assert _blocked(other).detail == detail
    assert_regular_order_untouched(order.workspace, regular)


def test_an_order_cancelled_while_it_is_checked_is_left_cancelled_and_the_job_goes_on(
    order: BoughtOrder, other: BoughtOrder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cancelled_meanwhile(*_: object, **__: object) -> list[str]:
        if other.status != "cancelled":
            transitions.cancelled(other.store, other.receipt, at=AT)
        return []

    monkeypatch.setattr(fulfilment, "print_gate_problems", cancelled_meanwhile)

    make_print_files(order.workspace, now=AT)

    assert (other.status, order.status) == ("cancelled", "finishing")


def test_an_older_semi_transparency_setting_no_longer_changes_the_limit(
    order: BoughtOrder,
) -> None:
    """The limit is 2.5% for every shop: a settings.yaml that still names a stricter
    ``print_files.semi_transparent_limit`` loads, and the print file passes."""
    strict = b"custom_designs:\n  print_files:\n    semi_transparent_limit: 0.0001\n"
    (order.workspace.root / "settings.yaml").write_bytes(strict)

    assert _make(order) == "finishing"


def test_a_supplied_print_file_that_passes_moves_the_blocked_order_on(failed: BoughtOrder) -> None:
    supplied = supply_print_file(failed.workspace, failed.receipt, print_png(), at=AT)

    assert supplied.status == "finishing"
    assert (failed.folder / PRINT_FILE).read_bytes() == print_png()
    approved = (failed.folder / VERSION).read_bytes()
    assert approved == cut_design(hatched=True), "the design the buyer saw never changes"


def test_a_supplied_print_file_that_fails_blocks_the_order_until_it_is_printed_anyway(
    failed: BoughtOrder,
) -> None:
    supply_print_file(failed.workspace, failed.receipt, _png("RGB"), at=AT)

    assert NOT_TRANSPARENT in _blocked(failed).problems
    print_anyway(failed.workspace, failed.receipt, at=AT)
    assert (failed.folder / PRINT_FILE).read_bytes() == _png("RGB")


def test_a_print_file_can_be_supplied_only_while_the_order_is_blocked_on_it(
    order: BoughtOrder,
) -> None:
    with pytest.raises(ConflictError, match="not blocked on its print file"):
        supply_print_file(order.workspace, order.receipt, print_png(), at=AT)


def test_print_anyway_sends_the_failed_file_and_records_the_override(failed: BoughtOrder) -> None:
    problems = _blocked(failed).problems
    assert "semi-transparent" in problems[0]

    printed = print_anyway(failed.workspace, failed.receipt, at=AT)

    assert printed.status == "finishing"
    assert (failed.folder / PRINT_FILE).read_bytes() == (failed.folder / VERSION).read_bytes()
    [override] = [note for note in failed.payloads("app") if note.get("override")]
    assert override["problems"] == problems
    assert "Printed anyway" in override["note"]


def test_print_anyway_needs_a_file_that_failed_its_checks(workspace: Workspace) -> None:
    order = _approved(workspace, b"not an image")
    _make(order)

    with pytest.raises(TransitionRefusedError, match="no print file failed its checks"):
        print_anyway(workspace, order.receipt, at=AT)

    assert order.status == "blocked"
