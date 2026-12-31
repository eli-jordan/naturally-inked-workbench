"""``samples`` design runs (technical design, *Jobs*, *Samples' proofs*; plan PR 19):
**Generate** on the Customisation tab queues one run over every sample, the design-run queue
sends it into the listing's one thread like an order's, and the agent saves each sample's
proofs through ``add-version --sample``, each replacing the sample's proof from its model."""

from __future__ import annotations

import json
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.application.orders import samples, turns
from etsy_listings.core.application.orders.agent_api import (
    AgentVersion,
    VersionCapError,
    add_version,
    context,
    log,
    open_session,
)
from etsy_listings.core.clients.t3 import ThreadRun
from etsy_listings.core.errors import ConflictError, MissingError, RefusedError
from etsy_listings.core.orders.runs import Owner, load_run, run_dir, samples_owners, save_run
from etsy_listings.core.orders.samples import Sample, list_samples
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import edit_listing
from tests.support.custom_order import custom_designs, custom_shop
from tests.support.print_files import FakeUpscaler
from tests.support.t3 import (
    LINK,
    THREAD,
    DesignAgent,
    Turn,
    design_queue,
    key_design,
    name_t3_project,
    turn_finished,
)

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
PHOTO = {"id": "photo", "type": "photo", "label": "Photo", "required": True, "fills": "subject"}
NAME = {"id": "name", "type": "text", "label": "Name", "fills": "name"}
NB, GPT = "nano-banana-2.1", "gpt-image-2"


@pytest.fixture
def workspace(workspace_root: Path) -> Workspace:
    name_t3_project(workspace_root)
    asks = {"questions": [PHOTO, NAME], "proofs": [{"model": NB}, {"model": GPT}]}
    workspace = custom_shop(workspace_root, **asks)
    _save(workspace, {"name": "BISCUIT"}, label="Golden, BISCUIT")
    _save(workspace, {"name": ""}, label="Frenchie, no name")
    return workspace


def _save(
    workspace: Workspace,
    answers: dict[str, str],
    *,
    label: str = "Golden",
    photo: bool = True,
    **where: Any,
) -> Sample:
    """The Customisation tab saves a sample: a new one, or the ``sample`` in ``where``."""
    file = key_design((40, 40)) if photo else None
    said = {"label": label, "answers": answers, "photo": file, "sample": None, "at": NOW}
    return samples.save_sample(workspace, LISTING, **{**said, **where})


def _request(workspace: Workspace) -> str:
    return samples.request_run(workspace, LISTING, max_spend=None, at=NOW).id


def _running(workspace: Workspace) -> str:
    run = _request(workspace)
    save_run(workspace, load_run(workspace, run).model_copy(update={"state": "running"}))
    return run


def _add(workspace: Workspace, run: str, sample: str | None, model: str = NB) -> Any:
    said = AgentVersion(model, "Ok")
    return add_version(workspace, run, key_design(), said, FakeUpscaler(), sample=sample, at=NOW)


def _end(workspace: Workspace, run: str) -> None:
    ending = turns.RUNNING | turns.ASKING
    turns.end(Owner.of(workspace, run), run, ThreadRun("completed"), NOW, ending=ending)


def _made(workspace: Workspace, *models: str) -> None:
    """A run that ended with a proof of the first sample from each of ``models``."""
    run = _running(workspace)
    for model in models:
        _add(workspace, run, "s1", model)
    _end(workspace, run)


def _proofs(workspace: Workspace) -> list[tuple[str, str]]:
    first = list_samples(workspace, LISTING)[0]
    return [(proof.id, proof.model) for proof in first.proofs]


def _retired(workspace: Workspace) -> list[str]:
    """The ids of the first sample's proofs kept in its history."""
    history = workspace.listing_samples_dir(LISTING) / "s1" / "proofs" / "history"
    return [path.name.partition("-")[0] for path in history.glob("*.png")]


BADGE = {
    "id": "size",
    "type": "choice",
    "label": "Badge",
    "options": ["Round", "Oval"],
    "fills": "shape",
}


@pytest.mark.parametrize(
    ("answers", "photo", "refusal"),
    [
        ({"name": "BISCUIT"}, False, "Photo"),
        ({"name": "THIRTEEN LETTERS"}, True, "'Name' takes up to 12"),
        ({"size": "Square"}, True, "isn't one of the options for 'Badge'"),
        ({"colour": "red"}, True, "no question 'colour'"),
        ({"photo": "photo.jpg"}, True, "takes a photo file"),
    ],
)
def test_a_sample_s_answers_must_fit_the_listing_s_questions(
    workspace: Workspace, answers: dict[str, str], *, photo: bool, refusal: str
) -> None:
    name = {**NAME, "max_length": 12}
    edit_listing(workspace.root, custom={"questions": [PHOTO, name, BADGE], "proofs": []})
    before = list_samples(workspace, LISTING)

    with pytest.raises(RefusedError, match=refusal):
        _save(workspace, answers, photo=photo)

    assert list_samples(workspace, LISTING) == before


def test_a_text_answer_is_cut_at_the_256_etsy_takes_when_the_question_sets_no_limit(
    workspace: Workspace,
) -> None:
    with pytest.raises(RefusedError, match="takes up to 256"):
        _save(workspace, {"name": "X" * 257})


def test_a_stock_listing_has_no_samples_and_generate_needs_one(workspace: Workspace) -> None:
    for sample in list_samples(workspace, LISTING):
        samples.remove_sample(workspace, LISTING, sample.id)
    with pytest.raises(ConflictError, match="add a sample first"):
        _request(workspace)

    edit_listing(workspace.root, kind="stock", custom=None)
    with pytest.raises(ConflictError, match="isn't a custom listing"):
        _save(workspace, {}, photo=False)


def test_generate_is_refused_while_a_samples_run_is_queued(workspace: Workspace) -> None:
    queued = _request(workspace)

    with pytest.raises(ConflictError, match=f"samples run {queued} is still queued"):
        _request(workspace)


def test_the_queue_runs_the_samples_jobs_in_the_listing_s_one_thread(
    workspace: Workspace,
) -> None:
    def make_proofs(run: str) -> Turn:
        for sample in ("s1", "s2"):
            for model in (NB, GPT):
                _add(workspace, run, sample, model)
        log(workspace, run, "Four proofs made.")
        return turn_finished({"summary": "Proofs for both samples.", "spend": 0.22})

    agent = DesignAgent(workspace, {"samples": make_proofs})
    queue = design_queue(agent, clock=lambda: NOW)
    run = _request(workspace)
    queue.tick()
    assert queue.wait(timeout=60)

    assert "Job: samples" in agent.briefs[0]
    assert f"`naturally-inked-workbench design finish {run}`" in agent.briefs[0]
    ended = load_run(workspace, run)
    assert (ended.state, ended.summary) == ("finished", "Proofs for both samples.")
    assert (ended.spend, ended.thread_id, ended.link) == (0.22, THREAD, LINK)
    assert [line.text for line in ended.log] == ["Four proofs made."]
    found = list_samples(workspace, LISTING)
    assert [[p.model for p in s.proofs] for s in found] == [[NB, GPT], [NB, GPT]]
    assert (workspace.listing_samples_dir(LISTING) / "s2" / "proofs" / "v2.png").is_file()

    _request(workspace)
    queue.tick()
    assert queue.wait(timeout=60)

    assert agent.sent == [("start", THREAD), ("send", THREAD)]
    assert agent.titles == [f"Samples: {LISTING}"]
    assert all("t3_thread_group" not in brief for brief in agent.briefs)
    thread = Owner(workspace, listing=LISTING).thread()
    assert thread is not None
    assert (thread.thread_id, thread.link) == (THREAD, LINK)


def test_a_new_proof_replaces_the_samples_proof_from_its_model_under_the_same_id(
    workspace: Workspace,
) -> None:
    """So a listing mockup that prints ``samples/s1/proofs/v2.png`` shows the new proof."""
    _made(workspace, NB, GPT)
    second = _running(workspace)
    _add(workspace, second, "s1", GPT)

    assert _proofs(workspace) == [("v1", NB), ("v2", GPT)]
    assert list_samples(workspace, LISTING)[0].run == second
    folder = workspace.listing_samples_dir(LISTING) / "s1" / "proofs"
    assert sorted(p.name for p in folder.glob("*.png")) == ["v1.png", "v2.png"]
    [old] = (folder / "history").glob("v2-*.json")
    replaced = json.loads(old.read_text(encoding="utf-8"))
    assert (replaced["model"], replaced["replaced_by"]) == (GPT, second)
    assert old.with_suffix(".png").is_file()


def test_generate_retires_proofs_from_models_no_longer_on_the_listing(
    workspace: Workspace,
) -> None:
    _made(workspace, NB, GPT)
    custom_shop(workspace.root, questions=[PHOTO, NAME])

    _request(workspace)

    assert _proofs(workspace) == [("v1", NB)]
    assert _retired(workspace) == ["v2"]


def test_a_proof_takes_an_id_no_retired_proof_used(workspace: Workspace) -> None:
    _made(workspace, GPT)
    custom_shop(workspace.root, questions=[PHOTO, NAME])

    _add(workspace, _running(workspace), "s1")

    assert _proofs(workspace) == [("v2", NB)]


def test_editing_a_sample_moves_its_proofs_to_the_history(workspace: Workspace) -> None:
    _add(workspace, _running(workspace), "s1")

    _save(workspace, {"name": "BISCUIT II"}, photo=False, sample="s1")

    assert _proofs(workspace) == []
    assert _retired(workspace) == ["v1"]


def test_a_proof_is_refused_for_a_sample_saved_since_the_run_read_its_context(
    workspace: Workspace,
) -> None:
    run = _running(workspace)
    context(workspace, run, at=NOW)
    later = NOW.replace(hour=10)
    _save(workspace, {"name": "REX"}, photo=False, sample="s1", at=later)
    with pytest.raises(ConflictError, match="last read it"):
        _add(workspace, run, "s1")

    context(workspace, run, at=later.replace(minute=5))
    _add(workspace, run, "s1")


def test_the_context_lists_every_samples_answers(workspace: Workspace) -> None:
    run = _running(workspace)

    found = context(workspace, run)

    assert found.order is None
    assert found.run.job == "samples"
    assert [s.label for s in found.samples] == ["Golden, BISCUIT", "Frenchie, no name"]
    photo = Path(found.samples[0].answers["photo"])
    assert photo.is_file()
    assert photo.parent.name == "s1"
    assert found.samples[1].answers == {"photo": str(photo.parent.parent / "s2" / "photo.png")}
    assert found.allowed_models == [NB, GPT]
    assert found.budget["max_versions"] == 4
    assert Path(found.paths["run"]).name == run


def test_a_samples_run_tries_providers_in_the_shop_s_order(workspace: Workspace) -> None:
    """The Admin page's Custom designs panel orders Kie and Kittl, and sets the Kittl reserve,
    for every design run, samples included (plan PR 20)."""
    custom_designs(workspace.root, providers=["kie", "kittl"], kittl_reserve_per_day=4)

    found = context(workspace, _running(workspace))

    assert found.budget["providers"] == ["kie", "kittl"]
    assert found.budget["kittl_reserve_per_day"] == 4


def test_a_samples_proof_must_name_an_allowed_model_its_sample_and_fit_the_cap(
    workspace: Workspace,
) -> None:
    run = _running(workspace)

    with pytest.raises(RefusedError, match="makes samples' proofs: name the sample"):
        _add(workspace, run, None)
    with pytest.raises(MissingError, match="has no sample"):
        _add(workspace, run, "s9")
    with pytest.raises(RefusedError, match="isn't a model this listing allows; it"):
        _add(workspace, run, "s1", "flux-2")
    for _ in range(4):
        _add(workspace, run, "s1")
    with pytest.raises(VersionCapError):
        _add(workspace, run, "s2")


def test_a_seller_session_on_the_samples_goes_in_the_listing_s_thread(
    workspace: Workspace,
) -> None:
    def one_proof(run: str) -> Turn:
        _add(workspace, run, "s1")
        return turn_finished({"summary": "One proof."})

    queue = design_queue(DesignAgent(workspace, {"samples": one_proof}), clock=lambda: NOW)
    _request(workspace)
    queue.tick()
    assert queue.wait(timeout=60)

    record = open_session(workspace, LISTING, at=NOW)

    assert (record.state, record.thread_id, record.link) == ("interactive", THREAD, LINK)
    assert record.caps is not None
    assert record.caps.max_versions is None
    brief = (run_dir(workspace, record.id) / "brief.txt").read_text("utf-8")
    assert (
        "save each proof they ask for with `naturally-inked-workbench design add-version --sample`"
        in brief
    )
    assert "design finish" not in brief
    for _ in range(6):
        _add(workspace, record.id, "s2")
    assert [p.model for p in list_samples(workspace, LISTING)[1].proofs] == [NB]
    assert open_session(workspace, LISTING, at=NOW).id == record.id


def test_a_locked_listing_with_no_run_in_hand_doesnt_hold_up_the_queue(
    workspace: Workspace,
) -> None:
    _end(workspace, _running(workspace))
    tick = threading.Thread(target=design_queue(DesignAgent(workspace, {})).tick)

    with Owner(workspace, listing=LISTING).lock():
        tick.start()
        tick.join(timeout=10)
        waited = tick.is_alive()
    tick.join()

    assert not waited


def test_runs_named_for_another_listing_are_left_out(workspace: Workspace) -> None:
    """A renamed or copied listing folder carries runs whose ids name the old listing; their
    folders resolve there, so the queue and the panel leave them alone."""
    run = _request(workspace)
    copy = workspace.listing_dir("pet-copy")
    copy.mkdir()
    shutil.copytree(workspace.listing_samples_dir(LISTING), copy / "samples")

    assert Owner(workspace, listing="pet-copy").runs() == []
    assert [r.id for owner in samples_owners(workspace) for r in owner.runs()] == [run]
    assert len(list_samples(workspace, "pet-copy")) == 2
