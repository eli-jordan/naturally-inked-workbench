"""`format_plan` over typed :class:`Plan` values: the terminal text for each
stage outcome, drift and group, with no engine run behind it. Moved from the
`plan` command's tests (test-suite quality plan, PR 9), which keep the
command's own output witnesses."""

from __future__ import annotations

from dataclasses import replace

import pytest

from etsy_listings.cli.render import format_plan
from etsy_listings.core.engine.change import Action, Drift, Plan, StagePlan, StageWork

from tests.support.builders import FIXTURE_LISTING as LISTING

NO_SHOP = (
    "this listing will not be uploaded to Printify: no Printify shop is configured.\n"
    "Run `naturally-inked-workbench setup` to point it at one."
)
"""A two-line stage message: the consequence, then the remedy."""
EMPTY_TITLE = "etsy.title is empty, and Printify requires it"
RENDER = StagePlan.work(
    "render",
    StageWork(
        "2 mockups to render",
        actions=(
            Action(
                description="render flat-lay-01 in black",
                inputs=("designs/take-a-hike.png", "mockup-templates/flat-lay-01"),
                outputs=(".cache/renders/black.png",),
                missing_outputs=(".cache/renders/black.png",),
            ),
            Action(description="render flat-lay-01 in ivory"),
        ),
    ),
)
# ADR-0045: one gallery, two stages -- a stage the engine groups under
# another is shown under it on every line that names it.
GROUPED = replace(
    StagePlan.work(
        "etsy_videos",
        StageWork("the videos in media: changed"),
        drift=(Drift(path="videos", last_applied=["a.mp4"], live="missing"),),
    ),
    group="etsy_media",
)
DRIFTED = StagePlan.no_work(
    "etsy_listing",
    drift=(
        # ADR-0038: a stage that could resolve a name for a drifted id shows it
        # rather than the id; one whose sides are plain text has no label at all.
        Drift(
            path="shipping_profile_id",
            last_applied=1,
            live=999,
            last_applied_label="NOK standard tee",
            live_label="US origin",
        ),
        Drift(path="title", last_applied="Old Title", live="New Title"),
    ),
)


def _report(*stage_plans: StagePlan) -> list[str]:
    plan = Plan(listing=LISTING, is_live=False, etsy_listing_id=None, stage_plans=stage_plans)
    return format_plan(plan).splitlines()


def test_the_whole_report() -> None:
    """Blocked stages lead the work, whatever order the engine planned them in:
    what a run will *not* do is the more surprising half. A gate refusal and an
    unconfigured stage read the same way: the consequence, in the user's terms,
    marked `!`, with the remedy and the stage name indented beneath it. Neither
    is "to run", so they are counted apart from the work beside them."""
    blocked = StagePlan.block("printify_product", NO_SHOP)
    refused = StagePlan.block("etsy_activate", EMPTY_TITLE)

    assert _report(RENDER, blocked, GROUPED, DRIFTED, refused) == [
        LISTING,
        "",
        "  ! this listing will not be uploaded to Printify: no Printify shop is configured.",
        "      Run `naturally-inked-workbench setup` to point it at one.",
        "      (printify_product will not run)",
        f"  ! {EMPTY_TITLE}",
        "      (etsy_activate will not run)",
        "  + render (2 mockups to render)",
        "      render flat-lay-01 in black",
        "        in   designs/take-a-hike.png",
        "             mockup-templates/flat-lay-01",
        "        out  .cache/renders/black.png   (missing)",
        "      render flat-lay-01 in ivory",
        "  + etsy_media/etsy_videos (the videos in media: changed)",
        "  ! drift  etsy_media/etsy_videos.videos was edited outside this tool",
        "  ! drift  etsy_listing.shipping_profile_id was edited outside this tool "
        "(was NOK standard tee, Etsy now says US origin)",
        "  ! drift  etsy_listing.title was edited outside this tool",
        "",
        "  2 to run (2 actions), 0 to change, 2 blocked, 3 drift warning(s)",
    ]


ONE_ACTION = StagePlan.work("render", StageWork("1 mockup", actions=(Action("render"),)))


@pytest.mark.parametrize(
    ("stage_plans", "body", "count"),
    [
        (
            (ONE_ACTION, StagePlan.no_work("printify_product")),
            ["  + render (1 mockup)", "      render"],
            "  1 to run (1 action), 0 to change, 0 drift warning(s)",
        ),
        (
            (StagePlan.block("printify_product", EMPTY_TITLE),),
            [f"  ! {EMPTY_TITLE}", "      (printify_product will not run)", "  No changes."],
            "  0 to run, 0 to change, 1 blocked, 0 drift warning(s)",
        ),
        ((), ["  (no stages configured)"], "  0 to run, 0 to change, 0 drift warning(s)"),
    ],
    ids=["nothing blocked", "only blocked", "no stages"],
)
def test_a_short_report(stage_plans: tuple[StagePlan, ...], body: list[str], count: str) -> None:
    assert _report(*stage_plans) == [LISTING, "", *body, "", count]


def test_a_live_listing_is_called_out_in_the_header() -> None:
    plan = Plan(listing=LISTING, is_live=True, etsy_listing_id=42, stage_plans=())

    assert format_plan(plan).splitlines()[0] == f"{LISTING}  [LIVE — etsy listing 42]"
