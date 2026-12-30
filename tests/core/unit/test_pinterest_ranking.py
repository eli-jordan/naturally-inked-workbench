"""Pinterest rankings for the weekly brief (D3, ADR-0082; technical design, *The brief: rankings,
not numbers*): thirds by outbound clicks per pin over the last 8 weeks, saves per pin as the
tie-break, and ``unknown`` under 3 pins with data."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from etsy_listings.core.clients.pinterest import PinDay
from etsy_listings.core.pinterest.model import Pattern, Pin
from etsy_listings.core.pinterest.ranking import rank_pins

from tests.support.pinterest import make_pin
from tests.support.pinterest_stats import day

NOW = datetime(2026, 12, 26, 9, tzinfo=UTC)
DAY = date(2026, 12, 20)
_seq = iter(range(1, 10_000))


def _posted(
    listing: str,
    clicks: int,
    *,
    saves: int = 0,
    pattern: Pattern = "mockup",
    age: timedelta = timedelta(days=10),
    status: str = "posted",
) -> tuple[Pin, tuple[str, list[PinDay]]]:
    n = next(_seq)
    pid = f"pin-{n}"
    pin = make_pin(
        n,
        listing_name=listing,
        status=status,
        pattern=pattern,
        pinterest_id=pid,
        slot_at=NOW - age,
    )
    return pin, (pid, [day(DAY, clicks, saves=saves)])


def _build(
    specs: list[tuple[Pin, tuple[str, list[PinDay]]]],
) -> tuple[list[Pin], dict[str, list[PinDay]]]:
    return [pin for pin, _ in specs], dict(entry for _, entry in specs)


def test_nine_listings_split_into_thirds_by_outbound_clicks_per_pin() -> None:
    specs = [_posted(f"shirt-{i}", clicks=i * 2) for i in range(1, 10) for _ in range(3)]
    pins, read = _build(specs)

    ranked = rank_pins(pins, read, now=NOW)

    assert {name: ranked.for_listing(name) for name in (f"shirt-{i}" for i in range(1, 10))} == {
        "shirt-9": "strong",
        "shirt-8": "strong",
        "shirt-7": "strong",
        "shirt-6": "average",
        "shirt-5": "average",
        "shirt-4": "average",
        "shirt-3": "weak",
        "shirt-2": "weak",
        "shirt-1": "weak",
    }


def test_ranking_uses_average_per_pin_not_raw_totals() -> None:
    # 6 pins x 1 click = 1.0/pin loses to 3 pins x 3 (3.0/pin) and 3 pins x 2 (2.0/pin).
    specs = [
        *(_posted("many-low", clicks=1) for _ in range(6)),
        *(_posted("few-mid", clicks=2) for _ in range(3)),
        *(_posted("few-high", clicks=3) for _ in range(3)),
    ]
    pins, read = _build(specs)

    ranked = rank_pins(pins, read, now=NOW)

    assert (
        ranked.for_listing("few-high"),
        ranked.for_listing("few-mid"),
        ranked.for_listing("many-low"),
    ) == ("strong", "average", "weak")


def test_ties_on_clicks_per_pin_are_broken_by_saves_per_pin() -> None:
    specs = [
        *(_posted("a-top", clicks=5, saves=8) for _ in range(3)),
        *(_posted("b-mid", clicks=5, saves=4) for _ in range(3)),
        *(_posted("c-bot", clicks=5, saves=1) for _ in range(3)),
    ]
    pins, read = _build(specs)

    ranked = rank_pins(pins, read, now=NOW)

    assert (
        ranked.for_listing("a-top"),
        ranked.for_listing("b-mid"),
        ranked.for_listing("c-bot"),
    ) == ("strong", "average", "weak")


def test_identical_clicks_and_saves_share_average_rather_than_splitting_by_name() -> None:
    specs = [
        *(_posted(name, clicks=2, saves=1) for name in ("alpha", "beta", "gamma") for _ in range(3))
    ]
    pins, read = _build(specs)

    ranked = rank_pins(pins, read, now=NOW)

    assert [ranked.for_listing(name) for name in ("alpha", "beta", "gamma")] == [
        "average",
        "average",
        "average",
    ]


def test_under_three_posted_pins_with_data_in_8_weeks_stays_unknown() -> None:
    specs = [
        # Only 2 pins -> unknown.
        *(_posted("two-pins", clicks=20) for _ in range(2)),
        # 3 pins, but one is older than 8 weeks -> only 2 in window -> unknown.
        *(_posted("old-pin", clicks=20) for _ in range(2)),
        _posted("old-pin", clicks=20, age=timedelta(weeks=8, days=1)),
        # 3 pins, but one is scheduled rather than posted -> unknown.
        *(_posted("not-posted", clicks=20) for _ in range(2)),
        _posted("not-posted", clicks=20, status="scheduled"),
        # 3 pins, but one has no data (deleted on Pinterest) -> unknown.
        *(_posted("deleted-pin", clicks=20) for _ in range(2)),
        # 1 eligible listing with 3 pins -> average (not strong/weak against itself).
        *(_posted("only-eligible", clicks=4) for _ in range(3)),
    ]
    pins, read = _build(specs)
    gone_pin = make_pin(
        999,
        listing_name="deleted-pin",
        status="posted",
        pinterest_id="gone",
        slot_at=NOW - timedelta(days=5),
    )
    pins.append(gone_pin)
    read["gone"] = []

    ranked = rank_pins(pins, read, now=NOW)

    assert ranked.for_listing("two-pins") == "unknown"
    assert ranked.for_listing("old-pin") == "unknown"
    assert ranked.for_listing("not-posted") == "unknown"
    assert ranked.for_listing("deleted-pin") == "unknown"
    assert ranked.for_listing("never-pinned") == "unknown"
    assert ranked.for_listing("only-eligible") == "average"


def test_pattern_types_rank_across_app_made_scenes_and_videos() -> None:
    specs = [
        # app_made combines mockup + artwork: (1 + 1 + 1) / 3 = 1 click/pin.
        _posted("s1", clicks=1, pattern="mockup"),
        _posted("s2", clicks=1, pattern="artwork"),
        _posted("s3", clicks=1, pattern="mockup"),
        # scenes combines model + flatlay: (6 + 6 + 6) / 3 = 6 clicks/pin.
        _posted("s1", clicks=6, pattern="model"),
        _posted("s2", clicks=6, pattern="flatlay"),
        _posted("s3", clicks=6, pattern="model"),
        # videos: (3 + 3 + 3) / 3 = 3 clicks/pin.
        *(_posted(f"s{i}", clicks=3, pattern="video") for i in range(1, 4)),
    ]
    pins, read = _build(specs)

    ranked = rank_pins(pins, read, now=NOW)

    assert ranked.types == {"app_made": "weak", "scenes": "strong", "videos": "average"}


def test_two_eligible_types_rank_strong_and_weak_while_under_three_stays_unknown() -> None:
    specs = [
        *(_posted(f"a{i}", clicks=5, pattern="mockup") for i in range(3)),
        *(_posted(f"b{i}", clicks=1, pattern="model") for i in range(3)),
        *(_posted(f"v{i}", clicks=20, pattern="video") for i in range(2)),
    ]
    pins, read = _build(specs)

    ranked = rank_pins(pins, read, now=NOW)

    assert ranked.types == {"app_made": "strong", "scenes": "weak", "videos": "unknown"}


def test_empty_stats_leaves_every_listing_and_type_unknown() -> None:
    pins = [
        make_pin(i, listing_name="shirt", status="posted", pinterest_id=f"p{i}", slot_at=NOW)
        for i in range(1, 5)
    ]

    ranked = rank_pins(pins, {}, now=NOW)

    assert ranked.for_listing("shirt") == "unknown"
    assert ranked.types == {"app_made": "unknown", "scenes": "unknown", "videos": "unknown"}
