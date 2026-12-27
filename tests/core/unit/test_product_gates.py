"""The listing-level things `plan` refuses before any remote write.

Each exists because nothing downstream would catch the mistake. Printify
accepted a 120x140 PNG onto a 4200x4800 print area without a warning, and it
requires a title, so an empty one would be published as an empty string.

The garment-change refusal used to live here too. It reads the product stage's
own applied document, so it moved beside it -- see
tests/core/unit/test_product_document.py.

A stage raises its refusal and `plan` reports it as that stage's blocked entry,
alongside everything else the run would do. The message is the whole of what
these tests check.

`config/listing_validation.py` owns the rules themselves, for a stage and for
the editor's issues banner alike.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from etsy_listings.core.config import DescriptionConfig, EtsyListingConfig
from etsy_listings.core.config.garment_profile import BlueprintRef, GarmentProfile, PrintArea
from etsy_listings.core.config.listing_validation import (
    Issue,
    check_copy_is_concrete,
    check_design_resolution,
    check_garment_profile_chosen,
    check_videos,
)
from etsy_listings.core.config.media import ProbeFailure, VideoFacts
from etsy_listings.core.engine.stage import StageBlockedError
from etsy_listings.core.engine.stages.gates import concrete_description, refuse
from etsy_listings.core.workspace.common_copy import CommonCopyError

PROFILE = GarmentProfile(
    blueprint=BlueprintRef(brand="Comfort Colors", model="1717"),
    print_provider="Monster Digital",
    placeholder="front",
    print_area=PrintArea(width=420, height=480),
    sizes=["S", "M", "L"],
)
"""A tenth of the real 1717 front panel (T05): the rule is a ratio, and a
full-size RGBA design costs each case a ~80 MB encode. One case below keeps
the real dimensions."""
FULL_PROFILE = PROFILE.model_copy(update={"print_area": PrintArea(width=4200, height=4800)})


def test_description_loading_errors_are_stage_refusals():
    config = EtsyListingConfig(title="Title", description=DescriptionConfig(lead="Lead"))

    def compose(description):
        raise CommonCopyError("body file is missing")

    with pytest.raises(StageBlockedError, match=r"^body file is missing$"):
        concrete_description(config, compose)


def _design(tmp_path: Path, size: tuple[int, int], mode: str = "RGBA") -> Path:
    path = tmp_path / "design.png"
    Image.new(mode, size, (0, 0, 0, 0) if mode == "RGBA" else (0, 0, 0)).save(path)
    return path


def _refusal(issues: list[Issue]) -> str:
    """The message of a refusal that must have happened."""
    with pytest.raises(StageBlockedError) as refused:
        refuse(issues)
    return str(refused.value)


# ------------------------------------------------- design resolution


def test_a_design_at_the_print_area_passes(tmp_path: Path) -> None:
    refuse(check_design_resolution(_design(tmp_path, (420, 480)), PROFILE))


def test_a_design_exactly_at_the_ninety_percent_floor_passes(tmp_path: Path) -> None:
    refuse(check_design_resolution(_design(tmp_path, (378, 432)), PROFILE))


def test_the_workspace_s_real_design_passes_the_real_print_area(tmp_path: Path) -> None:
    """The workspace's own 4000x4800 file against a 4200x4800 area -- 4.8%
    short, invisible in print. A gate that rejects it is a gate that gets
    switched off. Kept at full size as the representative real-scale case."""
    refuse(check_design_resolution(_design(tmp_path, (4000, 4800)), FULL_PROFILE))


def test_a_design_larger_than_the_print_area_passes(tmp_path: Path) -> None:
    """The rule is a floor, not a target: extra pixels cost nothing."""
    refuse(check_design_resolution(_design(tmp_path, (840, 960)), PROFILE))


@pytest.mark.parametrize("size", [(377, 480), (420, 431), (120, 140)])
def test_a_design_short_on_either_axis_is_refused(tmp_path: Path, size) -> None:
    assert _refusal(check_design_resolution(_design(tmp_path, size), PROFILE))


def test_the_refusal_names_the_size_it_wanted(tmp_path: Path) -> None:
    """ "Too small" sends someone back to the tool. The required number sends
    them back to their design software, which is where the fix is."""
    message = _refusal(check_design_resolution(_design(tmp_path, (120, 140)), PROFILE))

    assert "120x140" in message
    assert "378x432" in message, "the 90% floor, spelled out"
    assert "420x480" in message, "and the print area it came from"


def test_a_design_without_an_alpha_channel_is_refused(tmp_path: Path) -> None:
    """A print file with no transparency prints its background as a rectangle
    of ink on the shirt."""
    opaque = _design(tmp_path, (420, 480), mode="RGB")

    assert "alpha" in _refusal(check_design_resolution(opaque, PROFILE))


def test_a_missing_design_is_refused_by_name(tmp_path: Path) -> None:
    assert "nope.png" in _refusal(check_design_resolution(tmp_path / "nope.png", PROFILE))


def test_a_file_that_is_not_an_image_is_refused(tmp_path: Path) -> None:
    """A.png that is really a text file is a mistake worth naming rather
    than a traceback out of Pillow."""
    path = tmp_path / "design.png"
    path.write_text("not a png", encoding="utf-8")

    assert "not readable as an image" in _refusal(check_design_resolution(path, PROFILE))


# ------------------------------------------------------ concrete copy


def test_real_copy_passes() -> None:
    refuse(check_copy_is_concrete(title="Take A Hike Tee", lead="A retro sunset."))


@pytest.mark.parametrize("title", ["", "   "])
def test_an_empty_title_is_refused(title: str) -> None:
    assert "title" in _refusal(check_copy_is_concrete(title=title, lead="A retro sunset."))


@pytest.mark.parametrize("lead", ["", "   "])
def test_an_empty_lead_is_refused(lead: str) -> None:
    assert "description" in _refusal(check_copy_is_concrete(title="Take A Hike Tee", lead=lead))


def test_the_refusal_says_why_a_product_needs_a_title() -> None:
    """Not obvious: ADR-0021 says copy is ours and goes straight to Etsy. It is
    needed here because Printify's create call requires it and because it is
    the duplicate guard's match key."""
    message = _refusal(check_copy_is_concrete(title="", lead="x"))

    assert "Printify" in message


def test_the_lead_refusal_names_the_lead() -> None:
    """The description model's lead is required, its body optional  -- the refusal has to say
    *lead*, not *description*,
    or a seller with a filled-in body would not know what is still missing."""
    message = _refusal(check_copy_is_concrete(title="Take A Hike Tee", lead=""))

    assert "lead" in message.lower()


# ------------------------------------------- the refusal's shape (cli.render)


def test_a_refusal_leads_with_the_consequence_and_follows_with_the_remedy(
    tmp_path: Path,
) -> None:
    """`cli.render` indents everything after the first line as the remedy, so
    a refusal that buries the consequence on line two renders as a heading
    that says nothing."""
    message = _refusal(check_design_resolution(_design(tmp_path, (120, 140)), PROFILE))
    head, *rest = message.splitlines()

    assert "too small" in head
    assert rest, "a refusal a user can act on says what to do about it"
    assert not any(line.startswith(" ") for line in rest), "cli.render owns the indenting"


# ------------------------------------------- a garment profile to print on


def test_a_chosen_garment_profile_passes() -> None:
    refuse(check_garment_profile_chosen("comfort-colors-1717"))


@pytest.mark.parametrize("name", ["", "   "])
def test_no_garment_profile_is_refused_rather_than_raised(name: str) -> None:
    """The listings editor writes a listing as soon as it has a name and a
    price source, so an unfilled `garment_profile:` is an ordinary state on
    disk. Loading one goes through `_segment`, which raises `InvalidNameError`
    -- a plain ValueError that would unwind the stage walk and take a whole
    `--all` batch down with it. Refused here instead, like any
    other."""
    assert "garment_profile" in _refusal(check_garment_profile_chosen(name))


SILENT_CLIP = VideoFacts(
    size_bytes=2_643, duration_seconds=3.2, width=512, height=512, has_audio=False
)


def test_a_video_gate_refuses_what_the_banner_blocks() -> None:
    videos = {"./close-up.mov": ProbeFailure("has no video stream")}
    assert _refusal(check_videos(videos)) == check_videos(videos)[0].message


def test_a_video_s_audio_note_never_refuses_a_stage() -> None:
    """ADR-0045: Etsy strips the sound, which is worth telling a seller and no
    reason to stop a deploy."""
    videos = {"common-media/size-guide.mp4": replace(SILENT_CLIP, has_audio=True)}
    assert [i.severity for i in check_videos(videos)] == ["info"]
    refuse(check_videos(videos))


def test_a_video_gate_skips_a_note_to_refuse_on_the_block_after_it() -> None:
    videos = {
        "common-media/a.mp4": VideoFacts(
            size_bytes=1, duration_seconds=5.0, width=600, height=600, has_audio=True
        ),
        "common-media/b.mp4": ProbeFailure("was not found"),
    }
    assert "common-media/b.mp4 was not found" in _refusal(check_videos(videos))
