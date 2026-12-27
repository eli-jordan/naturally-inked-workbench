"""What `plan` tells the user when a stage cannot run.

Both cases here were found by running the tool rather than by testing it, and
both had the same shape: the engine knew exactly what was wrong and the
terminal said nothing useful.

- A stage that opts out (no Printify shop configured) rendered as *silence*,
  so a workspace with a whole unrun stage reported "No changes."
- A gate refusal escaped `plan` as a traceback, which is both unreadable and,
  worse, fatal to the *rest of the plan*: the exception unwound the stage
  walk, so an undersized design cost the user the render stage's report too.

Both are now the same thing -- a blocked stage -- and `plan` reports either
the same way, in full, without exiting non-zero. `plan` is a report; a
workspace that is not ready for a stage yet is not an error, it is the thing
the report is for.

These are the command's own output witnesses, through the real pipeline:
one blocked stage, one gate refusal, a batch, and `apply`. Which stages
block is ``tests/core/behaviour/test_run.py``'s; how a blocked stage, its
remedy and the summary are laid out is ``tests/cli/unit/test_format_plan.py``'s
over typed plans (test-suite quality plan, PR 9).
"""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from etsy_listings.cli.app import app

from tests.support.builders import copy_listing, edit_listing, set_copy, set_shop_id

runner = CliRunner()
SHOP_ID = 28819281


def _plan(root: Path, *args: str):
    return runner.invoke(app, ["plan", *args, "--root", str(root)])


def _apply(root: Path, *args: str):
    return runner.invoke(app, ["apply", *args, "--root", str(root)])


def test_a_stage_that_cannot_run_is_named_by_plan_and_apply_in_the_same_words(
    workspace_root: Path,
) -> None:
    """The fixture workspace has no `printify.shop_id`, so the product stage
    opts out. Reporting "No changes." there is a lie by omission: there is a
    stage that would do something and cannot. `apply` prints no plan, so it
    would otherwise be invisible on the route where it matters most.

    A blocked stage is not a failed run: the render stage has nothing to do
    with Printify, so the mockups are rendered and the exit code stays clean."""
    plan = _plan(workspace_root, "take-a-hike")

    assert plan.exit_code == 0, plan.output
    lines = plan.output.splitlines()
    blocked = (
        "  ! this listing will not be uploaded to Printify: no Printify shop is "
        "configured for this workspace."
    )
    warning = lines.index(blocked)
    assert "setup" in lines[warning + 1]
    assert lines[warning + 2] == "      (printify_product will not run)"
    assert "+ render" in plan.output
    assert "0 to change, 4 blocked, 0 drift warning(s)" in plan.output
    # Publishing is opt-in: the default pipeline has no activation stage at all.
    assert "etsy_activate" not in plan.output

    apply = _apply(workspace_root, "take-a-hike")

    assert apply.exit_code == 0, apply.output
    applied = apply.output.splitlines()
    said = applied.index(blocked)
    assert applied[said + 1] == lines[warning + 1]
    renders = workspace_root / ".cache" / "renders" / "take-a-hike" / "flat-lay-01"
    assert (renders / "black.png").is_file()


def test_a_gate_refusal_is_a_message_and_does_not_halt_a_batch(workspace_root: Path) -> None:
    """The fixture's copy is still blank, which ADR-0022 refuses. The user
    needs the sentence, not a stack, and one listing that cannot be planned must
    not stop the rest -- which is the whole reason `--all` is safe to run."""
    root = set_shop_id(workspace_root, SHOP_ID)

    alone = _plan(root, "--all")
    assert alone.exit_code == 0, alone.output
    assert "Traceback" not in alone.output
    assert "  ! etsy.title is empty" in alone.output

    copy_listing(root, "walk-on")
    set_copy(root, title="A Real Title", description="Real copy.", listing="walk-on")
    batch = _plan(root, "--all").output
    assert batch.index("take-a-hike") < batch.index("  ! etsy.title is empty")
    assert batch.index("  ! etsy.title is empty") < batch.index("walk-on")


def test_a_broken_image_blocks_the_listing_in_plan_and_apply(workspace_root: Path) -> None:
    entry = {"id": "ivory", "template": "flat-lay-01", "colour": "ivory"}
    edit_listing(workspace_root, media=[{**entry, "layers": "./layers/ivory.yaml"}])

    for run in (_plan, _apply):
        output = run(workspace_root, "take-a-hike").output
        assert "Image 1: its layer file ./layers/ivory.yaml can't be read" in output
        assert "+ render" not in output
    assert not (workspace_root / ".cache" / "renders").exists()


def test_plan_with_publish_adds_the_activation_stage(workspace_root: Path) -> None:
    """With no Etsy shop configured the stage is blocked, and says so."""
    result = _plan(workspace_root, "take-a-hike", "--publish")

    assert result.exit_code == 0, result.output
    assert "this listing will stay a draft on Etsy" in result.output
    assert "0 to change, 5 blocked" in result.output
