"""The custom-order-design skill's ``kie_designs.py``: generations through Kie.ai, counted in
the run's ledger and refused past the run's budget."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from PIL import Image

from tests.support.scripts import SKILLS, load_script

MAGENTA = (255, 0, 255)
NANO, GPT = "nano-banana-2.1", "gpt-image-2"
KITTL_FIRST, KIE_FIRST = ["kittl", "kie"], ["kie", "kittl"]
NOW = "2026-12-03T12:00:00+00:00"


@pytest.fixture(scope="module")
def designs() -> ModuleType:
    return load_script(SKILLS / "custom-order-design/kie_designs.py")


@dataclass
class Run:
    """A design run's folder, with Kie.ai answered by a design on magenta."""

    designs: ModuleType
    folder: Path
    photo: Path
    capsys: pytest.CaptureFixture[str]
    tasks: list[dict[str, Any]] = field(default_factory=list)
    fail_with: Exception | None = None

    def budget(self, **changes: Any) -> None:
        budget = {
            "max_generations": 6,
            "max_spend": 1.0,
            "max_versions": 6,
            "allowed_models": [NANO, GPT],
        }
        text = json.dumps({**budget, **changes})
        (self.folder / "budget.json").write_text(text, encoding="utf-8")

    def make(self, model: str = NANO, look: str = "A woodcut badge of the dog.") -> None:
        prompt = self.designs.generate_prompt(look, text="REX")
        output = self.folder / "out" / f"{model}.png"
        self.designs.generate(self.folder, model, prompt, [self.photo], output)

    def spent(self) -> tuple[int, float]:
        totals = self.designs.Ledger(self.folder).totals()
        return totals.generations, totals.spend

    def ledger(self) -> list[dict[str, Any]]:
        text = (self.folder / "ledger.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def printed(self, command: str, *args: str) -> dict[str, Any]:
        self.capsys.readouterr()
        self.designs.main([command, str(self.folder), *args])
        answer: dict[str, Any] = json.loads(self.capsys.readouterr().out)
        return answer

    def kie_generate(
        self, urls: list[str], brief: Path, output: Path, _key: str, ratio: str, *, model: Any
    ) -> None:
        if self.fail_with:
            raise self.fail_with
        prompt = brief.read_text(encoding="utf-8")
        task = {"urls": urls, "prompt": prompt, "ratio": ratio, "model": model.slug}
        self.tasks.append({**task, "field": model.image_field, "format": model.output_format})
        output.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1856, 2304), MAGENTA).save(output)


@pytest.fixture
def run(
    designs: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Run:
    """At NOW, with Kie's credits read as 1840."""
    folder = tmp_path / ".state" / "orders" / "3301" / "runs" / "3301-1"
    folder.mkdir(parents=True)
    photo = tmp_path / "crop.png"
    Image.new("RGB", (64, 64), (120, 90, 60)).save(photo)
    run = Run(designs, folder, photo, capsys)
    run.budget()
    monkeypatch.setattr(designs.kie, "generate", run.kie_generate)
    monkeypatch.setattr(designs.kie, "upload", lambda path, _key: f"https://kie/{path.name}")
    monkeypatch.setattr(designs.kie, "api_key", lambda: "secret-key")
    monkeypatch.setattr(designs.kie, "balance", lambda key: 1840 if key == "secret-key" else 0)
    monkeypatch.setattr(designs, "now", lambda: designs.datetime.fromisoformat(NOW))
    return run


def test_a_generation_saves_the_design_and_counts_it_in_the_ledger(run: Run) -> None:
    run.make(GPT)

    assert (run.folder / "out" / "gpt-image-2.png").is_file()
    task = run.tasks[0]
    assert task["model"] == "gpt-image-2-image-to-image"
    assert task["field"] == "input_urls"
    assert task["format"] is None  # Kie's GPT Image 2 task has no output_format
    assert task["urls"] == ["https://kie/crop.png"]
    assert run.spent() == (1, 0.05)

    run.make(NANO)
    assert run.printed("spend") == {"generations": 2, "spend": 0.08}
    written = [p.read_bytes() for p in run.folder.rglob("*") if p.is_file() and p.suffix != ".png"]
    assert written
    assert all(b"secret-key" not in data for data in written)


@pytest.mark.parametrize(
    ("budget", "made", "refused", "message", "spent"),
    [
        ({"max_generations": 2}, [NANO, NANO], NANO, "2 generations", (2, 0.06)),
        ({"max_spend": 0.07}, [GPT], NANO, r"\$0\.07", (1, 0.05)),
        ({"allowed_models": [NANO]}, [], GPT, "gpt-image-2", (0, 0)),
    ],
)
def test_a_generation_past_the_budget_is_refused_before_kie_is_asked(
    run: Run,
    *,
    budget: dict[str, Any],
    made: list[str],
    refused: str,
    message: str,
    spent: tuple[int, float],
) -> None:
    run.budget(**budget)
    for model in made:
        run.make(model)

    with pytest.raises(run.designs.BudgetError, match=message):
        run.make(refused)

    assert len(run.tasks) == len(made)
    assert run.spent() == spent
    assert (run.folder / "ledger.jsonl").exists() == bool(made)


def test_a_generation_costs_the_budget_s_price_or_else_the_helper_s_own(run: Run) -> None:
    run.budget(model_costs={NANO: 0.04})
    run.make(NANO)
    run.make(GPT)
    assert [line["cost"] for line in run.ledger()] == [0.04, 0.05]
    assert run.spent() == (2, 0.09)


def test_a_failed_generation_costs_nothing(run: Run) -> None:
    run.budget(max_generations=1)
    run.fail_with = run.designs.kie.KieError("task t1: content policy")
    with pytest.raises(run.designs.kie.KieError):
        run.make()
    assert run.spent() == (0, 0)

    run.fail_with = None
    run.make()
    assert [line["state"] for line in run.ledger()] == ["reserved", "failed", "reserved"]


def test_a_rerun_collects_a_timed_out_task_once_unless_its_prompt_changed(run: Run) -> None:
    run.budget(max_generations=1)
    timed_out = run.designs.kie.TransientError("task t1 unfinished; rerun to collect it")

    def time_out() -> None:
        run.fail_with = timed_out
        with pytest.raises(run.designs.kie.TransientError):
            run.make()
        run.fail_with = None

    time_out()
    assert run.spent()[0] == 1
    run.make()
    assert [line["state"] for line in run.ledger()] == ["reserved"]
    assert not (run.folder / "out" / "nano-banana-2.1.entry").exists()

    run.budget()
    time_out()
    run.make(look="A metal poster of the dog.")
    assert run.spent()[0] == 3


def test_a_kittl_generation_is_counted_against_the_same_budget(run: Run) -> None:
    run.budget(max_generations=1)
    ledger = run.designs.Ledger(run.folder)
    entry = ledger.reserve(NANO, provider="kittl")

    with pytest.raises(run.designs.BudgetError):
        ledger.reserve(GPT, provider="kittl")

    ledger.refund(entry)
    assert run.spent()[0] == 0


def kittl(remaining: int, expires: str) -> tuple[str, ...]:
    return ("--kittl-monthly-remaining", str(remaining), "--kittl-monthly-expires", expires)


PLENTY = kittl(5500, "2026-12-11T14:42:28.000Z")
SHORT = kittl(49, "2026-12-08T12:00:00.000Z")


@pytest.mark.parametrize(
    ("balance", "providers", "reason"),
    [
        # The real balance read on 2026-12-03: 5500 over 9 days (8 and a part) is 611 a day.
        (PLENTY, KITTL_FIRST, "a day"),
        (SHORT, KIE_FIRST, "9.8 a day"),  # over 5 days
        # Exactly 10 a day keeps Kittl.
        (kittl(50, "2026-12-08T12:00:00.000Z"), KITTL_FIRST, "10.0 a day"),
        # A part day counts: 55 over 6 days.
        (
            kittl(55, "2026-12-08T13:00:00.000Z"),
            KIE_FIRST,
            "Kittl has 55 monthly credits for 6 days, 9.2 a day",
        ),
        # Two hours left count as a day.
        (kittl(5, "2026-12-03T14:00:00.000Z"), KIE_FIRST, "5.0 a day"),
        ((), KIE_FIRST, "couldn't be read, so Kie goes first"),
        (kittl(5500, "2026-12-03T11:00:00.000Z"), KIE_FIRST, "out of date and Kie goes first"),
    ],
)
def test_kittl_goes_after_kie_when_its_credits_a_day_fall_below_the_reserve(
    run: Run, balance: tuple[str, ...], providers: list[str], reason: str
) -> None:
    run.budget(providers=KITTL_FIRST, kittl_reserve_per_day=10)
    answer = run.printed("order", *balance)
    assert (answer["providers"], answer["reserve_per_day"]) == (providers, 10)
    assert reason in answer["reason"]


@pytest.mark.parametrize(
    ("budget", "balance", "providers", "reason"),
    [
        ({"kittl_reserve_per_day": 0}, (), KITTL_FIRST, "check is off"),
        ({"kittl_reserve_per_day": 0}, SHORT, KITTL_FIRST, "check is off"),
        ({"providers": KIE_FIRST}, SHORT, KIE_FIRST, "doesn't apply"),
        ({"providers": ["kie"]}, SHORT, ["kie"], "doesn't apply"),
        ({"providers": ["kittl"]}, SHORT, ["kittl"], "doesn't apply"),
        # A budget without an order or a reserve takes the app's defaults.
        ({}, PLENTY, KITTL_FIRST, "the 10 a day"),
        ({}, SHORT, KIE_FIRST, "the 10 a day"),
    ],
)
def test_the_budget_s_order_and_reserve_decide_when_the_balance_counts(
    run: Run,
    budget: dict[str, Any],
    balance: tuple[str, ...],
    providers: list[str],
    reason: str,
) -> None:
    run.budget(**budget)
    answer = run.printed("order", *balance)
    assert answer["providers"] == providers
    assert answer["reserve_per_day"] == budget.get("kittl_reserve_per_day", 10)
    assert reason in answer["reason"]


def test_order_records_the_balances_it_saw_in_the_run_folder(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    def recorded() -> dict[str, Any]:
        seen: dict[str, Any] = json.loads((run.folder / "providers.json").read_bytes())
        return seen

    answer = run.printed("order", *kittl(55, "2026-12-08T13:00:00.000Z"))
    assert answer["kittl_per_day"] == 9.2
    assert recorded() == {
        "seen_at": NOW,
        "kittl": {"remaining": 55, "expires": "2026-12-08T13:00:00+00:00"},
        "kie": {"credits": 1840},
        "providers": KIE_FIRST,
        "reason": answer["reason"],
    }

    def no_key() -> str:
        raise SystemExit("Set KIE_API_KEY")

    monkeypatch.setattr(run.designs.kie, "api_key", no_key)
    run.printed("order")
    seen = recorded()
    assert (seen["kittl"], seen["kie"], seen["providers"]) == (None, None, KIE_FIRST)


def test_the_generate_prompt_holds_the_rules_and_states_the_key_colour_twice(
    designs: ModuleType,
) -> None:
    prompt = designs.generate_prompt("A woodcut badge of the dog.", text="REX")

    paragraphs = prompt.split("\n\n")
    assert "#FF00FF" in paragraphs[0]
    assert "#FF00FF" in paragraphs[-1]
    assert "A woodcut badge of the dog." in prompt
    assert '"REX"' in prompt
    assert "shirt colour" not in prompt.lower()
    assert "second attached image is the style reference" in prompt
    assert "no text" in designs.generate_prompt("A badge.", text=None).lower()


def test_with_no_style_reference_the_prompt_names_only_the_photo(designs: ModuleType) -> None:
    without = designs.generate_prompt("A badge.", text="REX", reference=False)

    assert "second attached image" not in without
    assert "attached image is the buyer's photo" in without
    assert "\n\n\n" not in without


def test_an_edit_sends_the_current_version_with_the_change(run: Run, tmp_path: Path) -> None:
    current = tmp_path / "versions" / "v1.png"
    current.parent.mkdir()
    version = Image.new("RGBA", (4500, 5400), (0, 0, 0, 0))
    version.paste((200, 30, 30, 255), (500, 150, 4000, 4800))
    version.save(current)
    change = run.folder / "change.txt"
    change.write_bytes(b"Make the collar red.")

    output = run.folder / "edit.png"
    files = [str(current), str(output), "--change", str(change)]
    run.designs.main(["edit", str(run.folder), GPT, *files])

    assert run.tasks[0]["urls"] == ["https://kie/v1-keyed.png"]
    with Image.open(run.folder / "v1-keyed.png") as sent:
        assert (sent.mode, sent.size) == ("RGB", (1536, 2048))
        assert sent.getpixel((8, 8)) == MAGENTA
        assert sent.getpixel((768, 1024)) == (200, 30, 30)
    assert "Make the collar red." in run.tasks[0]["prompt"]
    assert "#FF00FF" in run.tasks[0]["prompt"]


def test_a_crop_box_is_given_as_shares_of_the_photo(designs: ModuleType, tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    Image.new("RGB", (400, 300), (120, 90, 60)).save(photo)

    designs.main(
        ["crop", str(photo), str(tmp_path / "crop.png"), "--box", "0.25", "0", "0.75", "0.5"]
    )

    with Image.open(tmp_path / "crop.png") as crop:
        assert crop.size == (200, 150)


@pytest.mark.parametrize(
    ("base", "api", "upload"),
    [
        # The seam the real-T3 e2e run uses to reach its fake Kie server.
        (
            "http://127.0.0.1:8123/",
            "http://127.0.0.1:8123/api/v1",
            "http://127.0.0.1:8123/api/file-stream-upload",
        ),
        ("", "https://api.kie.ai/api/v1", "https://kieai.redpandaai.co/api/file-stream-upload"),
    ],
)
def test_a_base_url_points_every_kie_call_at_another_host(
    designs: ModuleType, monkeypatch: pytest.MonkeyPatch, base: str, api: str, upload: str
) -> None:
    monkeypatch.setattr(designs.kie, "API", designs.kie.API)
    monkeypatch.setattr(designs.kie, "UPLOAD", designs.kie.UPLOAD)
    monkeypatch.setenv("KIE_BASE_URL", base)
    designs.use_base_url()
    assert (api, upload) == (designs.kie.API, designs.kie.UPLOAD)
