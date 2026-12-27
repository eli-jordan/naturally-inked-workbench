"""`setup` installs the layer renderer: the pinned Node and the renderer packages (spec,
*Rendering*; plan, PR 2). The download is a local archive with a matching digest, and every
install goes into a temp home (P2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from etsy_listings.cli import app as cli_app
from etsy_listings.core.layers.runtime import NODE_VERSION, LayerRuntime
from etsy_listings.core.workspace import layout

from tests.support.layer_runtime import fake_layer_runtime
from tests.support.setup_wizard import SetupWizard


def test_setup_installs_node_and_the_renderer_into_the_home(
    tmp_path: Path, wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    runtime = fake_layer_runtime(tmp_path)

    wizard.run(layer_runtime=runtime)

    installed = runtime.installed()
    assert installed is not None
    assert installed.node.is_relative_to(tmp_path / "home" / ".etsy-listings" / "node")
    assert (installed.script.parent / "node_modules" / "konva").is_dir()
    said = f"layer renderer: Node {NODE_VERSION} and the renderer packages are installed"
    assert said in capsys.readouterr().out


def test_a_corrupt_download_is_refused_and_setup_still_writes_the_workspace(
    tmp_path: Path, wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    runtime = fake_layer_runtime(tmp_path, corrupt=True)

    wizard.run(layer_runtime=runtime)

    assert runtime.installed() is None
    out = capsys.readouterr().out
    assert "warning: the layer renderer could not be installed" in out
    assert "SHA-256" in out
    assert (wizard.root / layout.SHOP_FILE).is_file()


def test_the_setup_command_installs_into_the_users_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr(cli_app, "run_setup", lambda root, **kwargs: seen.update(kwargs))

    result = CliRunner().invoke(cli_app.app, ["setup", "--root", str(tmp_path)])

    assert result.exit_code == 0, result.output
    runtime = seen["layer_runtime"]
    assert isinstance(runtime, LayerRuntime)
    assert runtime.node_dir == Path.home() / ".etsy-listings" / "node" / NODE_VERSION
