"""What the CLI actually shows: the help surface (every flag, and the
environment variables that configure the tool), the plan report, and the
progress lines `apply` prints.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from etsy_listings.cli import app as cli
from etsy_listings.cli.app import app
from etsy_listings.core.engine.context import Event
from etsy_listings.core.engine.events import EngineProgress

from tests.support.scripted import Scripted

runner = CliRunner()


ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _help(*args: str) -> str:
    """The help text, with styling stripped.

    rich turns colour on by itself when it detects CI, and its option
    highlighter styles the leading dash as its own span -- so `--root` reaches
    the buffer as `\x1b[1m-\x1b[0m\x1b[1m-root\x1b[0m` and a substring search
    for the flag finds nothing. These assertions are about what the help
    documents, not how it is painted.
    """
    result = runner.invoke(app, [*args, "--help"])
    assert result.exit_code == 0, result.output
    return ANSI.sub("", result.output)


ROOT = ["--root", "NATURALLY_INKED_WORKBENCH_ROOT"]
BACKUP_COMMANDS = ["init", "run", "check", "snapshots", "status", "restore"]


@pytest.mark.parametrize(
    ("command", "documented"),
    [
        (
            "",
            [
                *(
                    "NATURALLY_INKED_WORKBENCH_ROOT",
                    "NATURALLY_INKED_WORKBENCH_BACKUP_PASSWORD",
                    "NATURALLY_INKED_WORKBENCH_RESTIC_BINARY",
                    "NATURALLY_INKED_WORKBENCH_SERVER",
                    "ETSY_LISTINGS_*",
                    "PRINTIFY_API_TOKEN",
                    "NO_COLOR",
                    "FORCE_COLOR",
                ),
                *("setup", "plan", "apply", "new", "ui"),
                *("perf-dashboard", "marigold", "backup", "design"),
            ],
        ),
        ("setup", [*ROOT, "--replace-prompts"]),
        ("plan", [*ROOT, "--all"]),
        ("apply", [*ROOT, "--all"]),
        ("new", [*ROOT, "--category"]),
        ("ui", [*ROOT, "--host", "--port"]),
        ("backup", BACKUP_COMMANDS),
        *((f"backup {command}", ROOT) for command in BACKUP_COMMANDS),
    ],
)
def test_help_documents_every_command_flag_and_environment_variable(
    command: str, documented: list[str]
) -> None:
    output = _help(*command.split())

    assert [word for word in documented if word not in output] == []


def test_ui_help_describes_foreground_http_serving() -> None:
    # The specification's one intentional user-visible change (ADR-0052):
    # `ui` serves HTTP in the foreground; there is no native window.
    ui_help = " ".join(_help("ui").split())
    assert "in the foreground" in ui_help
    # Word-bounded: the shared epilog's "native Windows forms" is about paths.
    assert not re.search(r"native window\b", ui_help, re.IGNORECASE)
    assert "--browser" not in ui_help
    assert "--debug" not in ui_help


def test_plan_reports_the_work_until_it_is_done_and_when_its_output_goes_missing(
    workspace_root: Path,
) -> None:
    root = {"ETSY_LISTINGS_ROOT": str(workspace_root)}

    first = runner.invoke(app, ["plan", "take-a-hike"], env=root)
    assert first.exit_code == 0, first.output
    assert "take-a-hike" in first.output
    assert "+ render" in first.output
    assert "render flat-lay-01/black" in first.output
    assert "in   designs/take-a-hike.png" in first.output
    assert "out  .cache/renders/take-a-hike/flat-lay-01/black.png" in first.output
    assert "1 to run (4 actions)" in first.output

    applied = runner.invoke(app, ["apply", "take-a-hike", "--root", str(workspace_root)])
    assert applied.exit_code == 0, applied.output
    clean = runner.invoke(app, ["plan", "take-a-hike", "--root", str(workspace_root)])
    assert "No changes." in clean.output
    assert "0 to run," in clean.output

    (workspace_root / ".cache/renders/take-a-hike/flat-lay-01/ivory.png").unlink()
    again = runner.invoke(app, ["plan", "take-a-hike", "--root", str(workspace_root)])
    assert "1 rendered file missing from the cache" in again.output
    assert "ivory.png   (missing)" in again.output


@pytest.mark.parametrize(
    ("args", "said"),
    [(["does-not-exist"], "does-not-exist"), ([], "--all"), (["take-a-hike"], "bare number")],
    ids=["an unknown listing", "neither a listing nor --all", "a config error"],
)
def test_plan_refuses_with_something_to_act_on(
    workspace_root: Path, args: list[str], said: str
) -> None:
    listing_path = workspace_root / "listings" / "take-a-hike" / "listing.yaml"
    listing_path.write_text(listing_path.read_text().replace("349 NOK", "349"))

    result = runner.invoke(app, ["plan", *args, "--root", str(workspace_root)])

    assert result.exit_code != 0
    assert said in result.output


@pytest.mark.usefixtures("no_token")
def test_new_without_a_token_explains_what_to_do(workspace_root: Path) -> None:
    """The reported failure was a raw httpx `401 Unauthorized` traceback out of
    `blueprints()`. The catalog needs a token; not having one is a setup step,
    not a crash. A design the fixture has no listing for, so the run reaches
    the catalog rather than stopping at the already-exists guard."""
    result = runner.invoke(app, ["new", "second-design", "--root", str(workspace_root)])

    assert result.exit_code == 1
    assert "PRINTIFY_API_TOKEN" in result.output
    assert "catalog.read" in result.output
    assert str(workspace_root) in result.output


@pytest.fixture
def plain_env(monkeypatch):
    for variable in ("NO_COLOR", "FORCE_COLOR"):
        monkeypatch.delenv(variable, raising=False)
    return monkeypatch


def test_swatches_are_dropped_when_stdout_is_not_a_terminal(plain_env, capsys) -> None:
    """A redirected run would otherwise collect a column of identical,
    meaningless blocks -- click strips the colour that gave them meaning."""
    cli._echo_event(Event(message="rendered flat-lay-01/black", swatches=((10, 20, 30),)))
    assert capsys.readouterr().out == "  rendered flat-lay-01/black\n"


@pytest.mark.parametrize(
    ("environ", "encoding", "glyph"),
    [
        ({"NO_COLOR": "1"}, "utf-8", None),
        # A cygwin pty is a named pipe: native-Windows Python reports isatty()
        # false inside one, even though the terminal renders colour fine.
        ({"FORCE_COLOR": "1"}, "utf-8", cli.SWATCH_GLYPH),
        ({"FORCE_COLOR": "1", "NO_COLOR": "1"}, "utf-8", None),
        # cp1252 cannot encode the block glyph -- that used to abort `apply` with
        # a UnicodeEncodeError. The colour is the part that matters, so keep it
        # and change the character.
        ({"FORCE_COLOR": "1"}, "cp1252", cli.SWATCH_FALLBACK),
        ({"FORCE_COLOR": "1"}, "not-a-real-codec", cli.SWATCH_FALLBACK),
    ],
)
def test_the_swatch_is_what_the_environment_and_stdout_can_show(
    plain_env: pytest.MonkeyPatch, environ: dict[str, str], encoding: str, glyph: str | None
) -> None:
    for variable, value in environ.items():
        plain_env.setenv(variable, value)
    terminal = "FORCE_COLOR" not in environ
    stdout = SimpleNamespace(encoding=encoding, isatty=lambda: terminal)
    plain_env.setattr(cli.sys, "stdout", stdout)

    assert cli._swatch_glyph() == glyph


def test_each_swatch_is_styled_with_the_colour_the_stage_sampled(plain_env, capsys) -> None:
    """One block per garment, in the colour that scene actually rendered, in
    the order the stage sampled them.

    Asserted on what reached stdout, not on a record of calls to
    `typer.style`. Patching the styler and checking its arguments verifies
    that the code asked for a colour -- it cannot see whether the answer was
    ever written, and the failure this guards against (click stripping the
    escapes from a stream it believes is not a terminal) happens entirely
    after that call returns.
    """
    plain_env.setenv("FORCE_COLOR", "1")

    cli._echo_event(
        Event(message="rendered colour-chart-01", swatches=((10, 20, 30), (200, 100, 50)))
    )

    out = capsys.readouterr().out
    assert "38;2;10;20;30" in out
    assert "38;2;200;100;50" in out
    assert out.index("38;2;10;20;30") < out.index("38;2;200;100;50"), "sampled order is kept"
    assert out.endswith(" rendered colour-chart-01\n")


def test_an_event_with_no_swatch_is_printed_plainly(capsys) -> None:
    cli._echo_event(Event(message="applying render"))
    assert capsys.readouterr().out == "  applying render\n"


def test_apply_names_a_listing_again_when_its_lines_follow_another_one_s(capsys) -> None:
    show = cli._ApplyLines()

    for listing, message in (("a", "one"), ("a", "two"), ("b", "three"), ("a", "four")):
        show(EngineProgress(listing, "publish", message))

    assert capsys.readouterr().out.splitlines() == [
        "continuing a",
        "  one",
        "  two",
        "continuing b",
        "  three",
        "continuing a",
        "  four",
    ]


@pytest.fixture
def no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """`new` stops at the Printify catalog, which needs a token."""
    monkeypatch.delenv("PRINTIFY_API_TOKEN", raising=False)


@pytest.mark.usefixtures("no_token")
def test_new_takes_no_design_and_offers_a_picker(
    workspace_root: Path, scripted: Callable[..., Scripted]
) -> None:
    """`new` is a wizard: the design is picked from `designs/` like every
    other answer, so the argument is optional. Ctrl-C out of the picker is an
    ordinary way to leave it, so it earns a line rather than a traceback --
    and rather than nothing."""
    (workspace_root / "designs" / "brand-new.png").write_bytes(b"")

    picked = scripted({"Design": "brand-new"})
    result = runner.invoke(app, ["new", "--root", str(workspace_root)])
    # Stopped at the catalog, i.e. the design question was answered without one.
    assert picked.asked == ["Design"]
    assert any(row.endswith("brand-new") for row in picked.rows_for("Design"))
    assert "PRINTIFY_API_TOKEN" in result.output

    scripted({"Design": None})
    cancelled = runner.invoke(app, ["new", "--root", str(workspace_root)])
    assert cancelled.exit_code == 1
    assert "cancelled" in cancelled.output
    assert "Traceback" not in cancelled.output
    assert "PRINTIFY_API_TOKEN" not in cancelled.output


@pytest.mark.usefixtures("no_token")
def test_new_refuses_a_design_that_already_has_a_listing_before_any_question(
    workspace_root: Path, scripted: Callable[..., Scripted]
) -> None:
    """Creating the listing is the last thing `new` does; without the early
    check the whole wizard would run before saying no."""
    script = scripted({})

    result = runner.invoke(app, ["new", "take-a-hike", "--root", str(workspace_root)])

    assert result.exit_code == 1
    assert "a listing already exists" in result.output
    assert "PRINTIFY_API_TOKEN" not in result.output
    assert script.asked == []


@pytest.mark.usefixtures("no_token")
def test_new_without_any_designs_says_where_to_put_one(tmp_path: Path) -> None:
    (tmp_path / "shop.yaml").write_text(
        "etsy:\n  shop_id: 1\n  currency: NOK\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["new", "--root", str(tmp_path)])

    assert result.exit_code == 1
    assert "no designs under" in result.output
