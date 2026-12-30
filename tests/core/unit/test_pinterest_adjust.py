"""Auto-adjust (technical design, *Auto-adjust*; spec, *Which listings get pinned*): after each
read-back the balance leans toward the reasons, and the mix toward the pin types, whose pins
posted in the last 8 weeks earned more outbound clicks a pin. A pure function over the pins and
their clicks, so it is tested without the scheduler."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from etsy_listings.core.config.pinterest import PinterestSettings, Shares
from etsy_listings.core.pinterest.adjust import (
    AutoValues,
    MixShares,
    Reasons,
    Standing,
    adjust,
    effective,
    explain,
    measured,
    mix_shares,
    mix_slots,
)
from etsy_listings.core.pinterest.model import Pin, SeasonalOccasion, ShortlistReasons

from tests.support.pinterest import make_pin

NOW = datetime(2026, 12, 28, 9, tzinfo=UTC)
DEFAULT = Shares()
MIX = MixShares(app_made=57, scenes=29, videos=14)
REASONS: dict[str, dict[str, Any]] = {
    "seasonal": {
        "seasonal": (
            SeasonalOccasion(id="nye", name="New Year's Eve", day=date(2026, 12, 31), days_until=3),
        )
    },
    "new": {"created_at": NOW - timedelta(days=20)},
    "best": {"units_sold": 2},
}
_count = iter(range(1, 10_000))


def _pin(clicks: int, *reasons: str, **changes: Any) -> tuple[Pin, int]:
    """A pin posted 10 days ago that earned ``clicks``, picked for ``reasons``."""
    held = {name: value for reason in reasons for name, value in REASONS[reason].items()}
    given = {"slot_at": NOW - timedelta(days=10), "status": "posted", **changes}
    return make_pin(next(_count), reasons=ShortlistReasons(**held), **given), clicks


def _adjusted(*pins: tuple[Pin, int], start: Shares = DEFAULT) -> AutoValues:
    clicks = {pin.id: earned for pin, earned in pins}
    counted = measured([pin for pin, _ in pins], clicks, at=NOW)
    return adjust(counted, Standing(shares=start, mix=MIX), now=NOW)


def _explained(*pins: tuple[Pin, int]) -> Reasons:
    return explain(_adjusted(*pins), pins)


def _shares(values: Shares) -> tuple[int, int, int]:
    return (values.seasonal, values.new, values.best)


def test_under_20_clicks_in_8_weeks_nothing_moves() -> None:
    pins = _pin(15, "seasonal"), _pin(4, "new")

    auto = _adjusted(*pins)

    assert (_shares(auto.shares), auto.mix, auto.enough) == ((60, 20, 20), MIX, False)
    assert "Fewer than 20" in _explained(*pins).balance


def test_only_pins_posted_in_the_8_weeks_before_the_read_back_count() -> None:
    old = _pin(30, "new", slot_at=NOW - timedelta(weeks=9))
    since = _pin(30, "new", slot_at=NOW + timedelta(hours=1))
    counting = _pin(5, "seasonal")

    auto = _adjusted(old, since, _pin(30, "new", status="scheduled"), counting)

    assert (auto.pins, auto.enough) == ((counting[0].id,), False)


@pytest.mark.parametrize(
    ("start", "clicks", "expected"),
    [
        # New earns everything: its target is far above 20, but a share moves at most 10 points.
        (DEFAULT, (0, 40, 0), (52, 30, 18)),
        # Shares stay between 10 and 70, hand-set ones outside the range brought inside.
        (Shares(seasonal=65, new=20, best=15), (60, 1, 0), (70, 17, 13)),
        (Shares(seasonal=100, new=0, best=0), (30, 30, 30), (70, 15, 15)),
    ],
)
def test_a_share_moves_toward_the_clicks_within_its_limits(
    start: Shares, clicks: tuple[int, int, int], expected: tuple[int, int, int]
) -> None:
    pins = [_pin(earned, reason) for reason, earned in zip(REASONS, clicks, strict=True)]

    shares = _shares(_adjusted(*pins, start=start).shares)

    assert shares == expected
    assert sum(shares) == 100


def test_a_pin_with_two_reasons_counts_half_to_each() -> None:
    # Seasonal-and-new earns 40: 20 to each, as one half pin each. Best's pin earns 20.
    # Clicks per pin: seasonal 40, new 40, best 20: best loses ground, the others gain.
    auto = _adjusted(
        _pin(40, "seasonal", "new"), _pin(20, "best"), start=Shares(seasonal=40, new=30, best=30)
    )

    assert _shares(auto.shares) == (40, 40, 20)


@pytest.mark.parametrize(
    ("seasonal", "new", "best", "reason"),
    [
        (30, 20, 10, "Seasonal pins earned 3× the clicks of best sellers in 8 weeks"),
        (
            *(21, 20, 20),
            "Seasonal pins and new listings earned about the same clicks a pin in 8 weeks",
        ),
    ],
)
def test_the_reason_says_which_reason_earned_more(
    seasonal: int, new: int, best: int, reason: str
) -> None:
    pins = _pin(seasonal, "seasonal"), _pin(best, "best"), _pin(new, "new")

    assert _explained(*pins).balance == reason


def test_the_mix_leans_toward_the_type_with_more_clicks_per_pin() -> None:
    earned = {"mockup": 5, "artwork": 5, "video": 30, "model": 5}

    pins = [_pin(n, "best", pattern=pattern) for pattern, n in earned.items()]

    auto = _adjusted(*pins)

    assert auto.mix.videos == 24
    assert auto.mix.app_made + auto.mix.scenes + auto.mix.videos == 100
    assert _explained(*pins).mix.startswith("Videos earned")


def test_clicks_on_pins_the_seller_chose_move_the_mix_and_leave_the_balance() -> None:
    chosen = [_pin(30, pattern="video"), _pin(2, pattern="mockup")]
    unclicked = _pin(0, "seasonal")

    for pins in (chosen, [*chosen, unclicked]):
        auto = _adjusted(*pins)

        assert (_shares(auto.shares), auto.enough) == ((60, 20, 20), True)
        assert auto.mix.videos == 24
        why = _explained(*pins)
        assert why.balance.endswith("so it stays")
        assert why.mix.startswith("Videos earned")


def test_what_is_kept_has_no_number_of_pinterest_s_and_the_reasons_need_them() -> None:
    pins = _pin(4321, "seasonal"), _pin(1234, "best")

    auto = _adjusted(*pins)

    kept = auto.model_dump_json()
    assert not [number for number in ("4321", "1234", "5555", "3.5") if number in kept]
    assert "3.5×" in explain(auto, pins).balance
    without = explain(auto, None)
    assert (without.balance, without.mix) == (
        "Set from the outbound clicks on the last 8 weeks' pins",
        "Set from the outbound clicks on the last 8 weeks' pins",
    )


@pytest.mark.parametrize("per_week", [1, 2, 7, 14])
def test_the_mix_keeps_at_least_one_app_made_slot(per_week: int) -> None:
    scenes, videos = mix_slots(MixShares(app_made=10, scenes=45, videos=45), per_week)

    assert per_week - scenes - videos >= 1
    assert min(scenes, videos) >= 0


def test_the_mix_turns_into_slots_for_the_pins_per_week_and_back() -> None:
    assert mix_slots(MIX, 7) == (2, 1)
    assert mix_slots(MIX, 14) == (4, 2)
    assert mix_shares(scenes=2, videos=1, per_week=7) == MIX


def test_auto_adjust_s_values_replace_the_hand_set_ones_only_while_auto_is_on() -> None:
    auto = AutoValues(
        at=NOW,
        shares=Shares(seasonal=30, new=20, best=50),
        mix=MixShares(app_made=30, scenes=10, videos=60),
    )
    settings = PinterestSettings()
    off = PinterestSettings.model_validate({"balance": {"auto": False}, "mix": {"auto": False}})

    used = effective(settings, auto)

    assert _shares(used.balance.shares) == (30, 20, 50)
    assert (used.mix.scenes_per_week, used.mix.videos_per_week) == (1, 4)
    assert effective(off, auto) == off
    assert effective(settings, None) == settings  # before a read-back
