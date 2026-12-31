"""``naturally-inked-workbench simulator`` copies the live workspace once and serves a buyer
simulator on it, on this machine only and never on the live app's port."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from typer.testing import CliRunner, Result

from etsy_listings.cli.app import app
from etsy_listings.core.application.push_jobs import PUSH_JOB
from etsy_listings.core.push.sender import NoSender, WebPushSender
from etsy_listings.server.api.app_state import Services
from etsy_listings.server.api.simulator import SimulatorMode


class Simulator:
    """The ``simulator`` command for one live workspace, and what it handed uvicorn."""

    def __init__(self, live: Path, copy: Path) -> None:
        self.live = live
        self.copy = copy
        self.served: dict[str, Any] = {}

    def serve(self, app_: FastAPI, **kwargs: Any) -> None:
        self.served = {"app": app_, **kwargs}

    def run(self, *args: str, root: Path | None = None) -> Result:
        self.served = {}
        paths = ["--root", str(root or self.live), "--workspace", str(self.copy)]
        return CliRunner().invoke(app, ["simulator", *paths, *args])

    @property
    def services(self) -> Services:
        return self.served["app"].state.services


@pytest.fixture
def simulator(monkeypatch: pytest.MonkeyPatch, workspace_root: Path, tmp_path: Path) -> Simulator:
    simulator = Simulator(workspace_root, tmp_path / "sim")
    monkeypatch.setattr("uvicorn.run", simulator.serve)
    return simulator


def test_copies_the_workspace_and_serves_a_simulator_on_it(simulator: Simulator) -> None:
    """A copy of the live workspace carries its devices, so only --push may reach the phone
    (plan, P5)."""
    result = simulator.run("--static", "--port", "8123")

    assert result.exit_code == 0, result.output
    assert "http://localhost:8123/messages" in result.output
    assert (simulator.copy / "shop.yaml").is_file()
    services = simulator.services
    assert services.workspace.root == simulator.copy.resolve()
    assert services.simulator is not None
    assert services.simulator == SimulatorMode(
        base_url="http://localhost:8123", page=services.simulator.page, seed_pin_week=True
    )
    assert (simulator.served["host"], simulator.served["port"]) == ("127.0.0.1", 8123)
    assert isinstance(services.push_sender, NoSender)
    assert PUSH_JOB in services.scheduler.job_names, "checks, but reaches no phone"

    pushing = simulator.run("--static", "--push")
    assert pushing.exit_code == 0, pushing.output
    assert isinstance(simulator.services.push_sender, WebPushSender)


def test_pin_agent_runs_real_pin_weeks_without_the_sample_week(simulator: Simulator) -> None:
    result = simulator.run("--static", "--pin-agent")

    assert result.exit_code == 0, result.output
    mode = simulator.services.simulator
    assert mode is not None
    assert (mode.pin_agent, mode.seed_pin_week) == (True, False)


def test_local_checkout_uses_hot_reload_but_network_binding_does_not(
    simulator: Simulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    launches: list[tuple[str | None, int, int]] = []

    def dev(config: uvicorn.Config, _ui: Path, port: int, _host: object) -> None:
        launches.append((config.host, config.port, port))

    monkeypatch.setattr("etsy_listings.server.hosting.serve_development", dev)

    local = simulator.run()
    assert local.exit_code == 0, local.output
    assert (launches, simulator.served) == ([("127.0.0.1", 0, 8100)], {})

    lan = simulator.run("--host", "0.0.0.0")
    assert lan.exit_code == 0, lan.output
    assert simulator.served["host"] == "0.0.0.0"
    assert len(launches) == 1


def test_refuses_the_live_apps_port_and_a_folder_that_is_not_its_own(simulator: Simulator) -> None:
    simulator.copy.mkdir()

    for args, reason in (((), "not a simulator workspace"), (("--port", "8000"), "8000")):
        result = simulator.run(*args)
        assert result.exit_code == 1
        assert reason in result.output
        assert simulator.served == {}


def test_refuses_a_simulator_workspace_as_the_live_one(simulator: Simulator) -> None:
    first = simulator.run("--static")
    assert first.exit_code == 0, first.output

    result = simulator.run(root=simulator.copy)

    assert result.exit_code == 1
    assert "is a simulator workspace" in result.output
    assert simulator.served == {}
