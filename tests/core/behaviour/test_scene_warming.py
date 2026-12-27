"""A saved listing's gallery scenes are composed in the background, into the
scene cache the Listing Images tab's previews read."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from etsy_listings.core.application.job_gate import JobGate
from etsy_listings.core.application.scene_warming import SceneWarmer, gallery_scenes
from etsy_listings.core.config.media import SampleChoice
from etsy_listings.core.errors import MissingError
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING, edit_listing
from tests.support.gates import Gate, backup_waits_out
from tests.support.scenes import expected_scene

DESIGN = "designs/take-a-hike.png"
FLAT = "flat-lay-01"
WAIT = 30.0


class Warming:
    """A warmer whose listings each show ``flat-lay-01`` in black, then ivory. It
    records the scenes it draws, holds a draw at ``held``, and fails a listing or
    colour in ``errors``."""

    def __init__(self, workspace: Workspace) -> None:
        self.gate = JobGate()
        self.held: Gate | None = None
        self.errors: dict[str, Exception] = {}
        self.drawn: list[tuple[str, str]] = []
        self.warmer = SceneWarmer(
            workspace,
            scenes=lambda _workspace, _name: [(FLAT, "black", None), (FLAT, "ivory", None)],
            warm=self._warm,
            gate=self.gate,
        )

    def _warm(self, _workspace, name: str, template: str, colour: str, _sample) -> None:
        assert template == FLAT
        self.drawn.append((name, colour))
        if self.held is not None:
            self.held.hold()
        error = self.errors.get(name) or self.errors.get(colour)
        if error is not None:
            raise error

    def hold(self) -> Gate:
        self.held = Gate("a scene's draw")
        return self.held

    def look(self, state: str) -> None:
        """A page shows the listing, its pictures in ``state``."""
        self.warmer.request_ahead({FIXTURE_LISTING: state})

    def settle(self) -> None:
        assert self.warmer.wait_idle(timeout=WAIT)


def _both(*names: str) -> list[tuple[str, str]]:
    return [(name, colour) for name in names for colour in ("black", "ivory")]


@pytest.fixture
def warming(workspace: Workspace) -> Iterator[Warming]:
    """Not started yet; stopped, and any held draw let go, on the way out."""
    warming = Warming(workspace)
    yield warming
    if warming.held is not None:
        warming.held.release()
    warming.gate.stop()
    warming.warmer.stop()


def _cached_after_warming(workspace: Workspace, name: str) -> set[bytes]:
    warmer = SceneWarmer(workspace)
    warmer.start()
    try:
        warmer.request(name)
        assert warmer.wait_idle(timeout=WAIT)
    finally:
        warmer.stop()
    files = workspace.scene_cache_dir().rglob("*")
    return {path.read_bytes() for path in files if path.is_file()}


def test_every_gallery_scene_is_cached_as_its_preview_composes_it(
    workspace_root: Path, workspace: Workspace
) -> None:
    colours = ("black", "ivory")
    black, ivory = ({"template": FLAT, "colour": colour} for colour in colours)
    edit_listing(workspace_root, media=[black, "common-media/size-chart.png", ivory])

    assert _cached_after_warming(workspace, FIXTURE_LISTING) == {
        expected_scene(workspace_root, FLAT, colour, {colour: DESIGN}) for colour in colours
    }


def test_a_listing_that_does_not_load_warms_nothing(workspace: Workspace) -> None:
    assert _cached_after_warming(workspace, "no-such-listing") == set()


def test_a_custom_listings_scenes_carry_each_entrys_sample(
    workspace_root: Path, workspace: Workspace
) -> None:
    """Two mockups of one scene printing different samples are two scenes to warm."""
    samples = [SampleChoice(id=sample, proof="v1") for sample in ("s1", "s2")]
    edit_listing(
        workspace_root,
        kind="custom",
        custom={"brief": "A badge.", "questions": []},
        media=[
            {"template": FLAT, "colour": "black", "sample": sample.model_dump()}
            for sample in samples
        ],
    )

    assert gallery_scenes(workspace, FIXTURE_LISTING) == [
        (FLAT, "black", sample) for sample in samples
    ]


def test_a_scene_that_cannot_compose_is_skipped(warming: Warming) -> None:
    warming.errors["black"] = MissingError("no such photo")
    warming.warmer.start()
    warming.warmer.request(FIXTURE_LISTING)
    warming.settle()
    assert warming.drawn == _both(FIXTURE_LISTING)


def test_a_bug_is_logged_and_the_next_listing_still_warms(
    warming: Warming, caplog: pytest.LogCaptureFixture
) -> None:
    warming.errors["broken"] = RuntimeError("a bug")
    warming.warmer.start()
    with caplog.at_level(logging.ERROR):
        warming.warmer.request("broken")
        warming.warmer.request(FIXTURE_LISTING)
        warming.settle()

    assert warming.drawn[-2:] == _both(FIXTURE_LISTING)
    assert "'broken'" in caplog.text


def test_a_listing_saved_again_mid_warm_starts_over_from_its_new_state(warming: Warming) -> None:
    """The first pass stops after the scene in hand; the second reads the
    listing again and warms all of it."""
    held = warming.hold()
    warming.warmer.start()
    warming.warmer.request(FIXTURE_LISTING)
    held.wait_entered()
    warming.warmer.request(FIXTURE_LISTING)
    held.release()
    warming.settle()

    assert warming.drawn == [(FIXTURE_LISTING, "black"), *_both(FIXTURE_LISTING)]


def test_a_listing_requested_twice_while_queued_is_warmed_once(warming: Warming) -> None:
    warming.warmer.request(FIXTURE_LISTING)
    warming.warmer.request(FIXTURE_LISTING)
    warming.warmer.start()
    warming.settle()

    assert warming.drawn == _both(FIXTURE_LISTING)


def test_listings_about_to_be_looked_at_go_ahead_and_leave_the_one_in_hand_alone(
    warming: Warming,
) -> None:
    """A page that asks again while its first listing is being drawn doesn't start it over."""
    held = warming.hold()
    warming.warmer.request("shown")
    warming.warmer.request("saved")
    warming.warmer.start()
    held.wait_entered()
    for _ in range(2):
        warming.warmer.request_ahead({"shown": "s", "next": "n", "after": "a"})
    held.release()
    warming.settle()

    assert warming.drawn == _both("shown", "next", "after", "saved")


def test_a_listing_a_page_shows_again_is_drawn_once_for_each_state_of_its_pictures(
    warming: Warming,
) -> None:
    warming.warmer.start()
    for state, drawn in [("as made", 2), ("as made", 2), ("edited", 4)]:
        warming.look(state)
        warming.settle()
        assert len(warming.drawn) == drawn

    # A save asks without saying what changed, so it draws whatever the page asked for before.
    warming.warmer.request(FIXTURE_LISTING)
    warming.settle()
    assert len(warming.drawn) == 6


def test_a_scene_that_was_not_ready_is_tried_again_without_the_ones_that_were(
    warming: Warming,
) -> None:
    warming.warmer.start()
    warming.errors["ivory"] = MissingError("not ready")
    for _ in range(3):
        warming.look("as made")
        warming.settle()
        warming.errors.clear()

    assert [colour for _, colour in warming.drawn] == ["black", "ivory", "ivory"]


def test_a_draw_cut_short_goes_on_where_it_stopped(warming: Warming) -> None:
    """Cut short by a save, whose own pass then draws everything."""
    held = warming.hold()
    warming.warmer.start()
    warming.look("as made")
    held.wait_entered()
    warming.warmer.request(FIXTURE_LISTING)
    held.release()
    warming.settle()
    for _ in range(2):
        warming.look("as made")
        warming.settle()

    assert [colour for _, colour in warming.drawn] == ["black", "black", "ivory", "ivory"]


def test_pictures_that_change_while_they_are_drawn_are_drawn_again(warming: Warming) -> None:
    held = warming.hold()
    warming.warmer.start()
    warming.look("as made")
    held.wait_entered()
    warming.look("edited")
    held.release()
    warming.settle()

    assert [colour for _, colour in warming.drawn] == ["black", "black", "ivory"]


def test_a_stopped_warmer_takes_no_more_requests(warming: Warming) -> None:
    warming.warmer.start()
    warming.warmer.stop()

    warming.warmer.request(FIXTURE_LISTING)

    warming.settle()
    assert warming.drawn == []


# -------------------------------------------------------- pausing for a backup


def test_while_paused_nothing_warms_and_resume_warms_in_request_order(warming: Warming) -> None:
    """Workspace-backup spec, *Backup run* steps 2 and 4."""
    warming.gate.pause()
    warming.warmer.start()
    warming.warmer.request("second")
    warming.warmer.request(FIXTURE_LISTING)
    assert not warming.warmer.wait_idle(timeout=0.3)
    assert warming.drawn == []

    warming.gate.resume()
    warming.settle()
    assert warming.drawn == _both("second", FIXTURE_LISTING)


def test_a_backup_waits_for_the_warming_pass_in_flight_and_names_it(warming: Warming) -> None:
    held = warming.hold()
    warming.warmer.start()
    warming.warmer.request(FIXTURE_LISTING)
    held.wait_entered()
    assert backup_waits_out(warming.gate, held) == [f"Scene warming for {FIXTURE_LISTING}"]


def test_shutdown_during_a_pause_drops_the_held_requests(warming: Warming) -> None:
    warming.gate.pause()
    warming.warmer.start()
    warming.warmer.request(FIXTURE_LISTING)

    warming.gate.stop()
    warming.warmer.stop()

    assert warming.drawn == []
