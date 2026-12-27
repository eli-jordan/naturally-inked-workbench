"""The design-review skill's `review.py`: scan idea folders into review.json, build the
review page, and read the seller's tags back."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from PIL import Image

from tests.support.scripts import SKILLS, load_script

KIE_PROMPT = (
    'The artwork includes exactly this text, spelled exactly, on these lines: "Starry New Year", '
    "set in a bold script.\n"
    "Concept: Van Gogh's Starry Night with firework stars.\n"
    "It will be printed on a black shirt (#1c1c1c), so every element must read clearly.\n"
)
CODEX_PROMPT = (
    "- **Concept:** A Sankofa bird cut as a folk linocut.\n"
    '- **Text:** exactly "Sankofa / Go Back And Fetch It", letter case as shown; "/" marks a '
    "line break.\n"
    "- **Printed on:** a moss t-shirt, so the artwork must read clearly on that colour.\n"
)


def make_idea(ideas: Path, name: str, prompt: str, refs: list[str]) -> Path:
    idea = ideas / name
    (idea / "out").mkdir(parents=True)
    art = Image.new("RGBA", (450, 540), (0, 0, 0, 0))
    art.paste((255, 0, 0, 255), (100, 100, 350, 440))
    art.save(idea / "out" / f"{name}.png")
    (idea / "prompt.md").write_text(prompt, encoding="utf8")
    if refs:
        (idea / "refs").mkdir()
    for ref in refs:
        Image.new("RGB", (300, 200), (0, 0, 255)).save(idea / "refs" / ref)
    return idea


@dataclass
class Review:
    """The review of a run's ideas."""

    module: ModuleType
    ideas: Path
    out: Path

    def saved(self, name: str = "review.json") -> Any:
        return json.loads((self.out / name).read_text(encoding="utf8"))

    def scan(self) -> list[dict[str, Any]]:
        self.module.scan(self.out, [self.ideas])
        designs: list[dict[str, Any]] = self.saved()["designs"]
        return designs

    def fill(self) -> list[str]:
        """Scans, fills in what the page needs, and returns the designs' ids."""
        self.scan()
        data = self.saved()
        data["title"], data["intro"] = "Test Review", "Two designs."
        data["groups"][0]["name"] = "Round 1"
        for d in data["designs"]:
            d["style"], d["idea"] = "Neon line art", "A test idea."
        (self.out / "review.json").write_text(json.dumps(data), encoding="utf8")
        return [d["id"] for d in data["designs"]]

    def tag(self, *notes: str) -> list[str]:
        """Tags designs Iterate with these notes, in order, and reads the tags back."""
        ids = self.fill()
        rows = [
            json.dumps({"id": i, "data": {"verdict": "iterate", "note": note}})
            for i, note in zip(ids, notes, strict=False)
        ]
        header = '2 documents from collection "reviews":'
        self.tags.write_text("\n".join([header, *rows]) + "\n", encoding="utf8")
        self.module.results(self.out, self.tags)
        return ids

    @property
    def tags(self) -> Path:
        return self.ideas / "tags.txt"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    return load_script(SKILLS / "design-review/review.py")


@pytest.fixture
def review(script: ModuleType, tmp_path: Path) -> Review:
    ideas = tmp_path / "nye-2026-11-20" / "ideas"
    make_idea(ideas, "01-starry-new-year", KIE_PROMPT, ["ref-1-4496909341.jpg"])
    make_idea(ideas, "02-sankofa", CODEX_PROMPT, [])
    (ideas / "03-no-print-yet").mkdir()
    rejected = ideas / "rejected" / "out"
    rejected.mkdir(parents=True)
    Image.new("RGBA", (10, 10)).save(rejected / "old.png")
    return Review(script, ideas, tmp_path / "review")


def test_scan_reads_both_prompt_formats(review: Review) -> None:
    by_n = {d["n"]: d for d in review.scan()}
    assert sorted(by_n) == ["01", "02"]
    assert by_n["01"]["title"] == "Starry New Year"
    assert (by_n["01"]["shirtName"], by_n["01"]["shirt"]) == ("Black", "#1c1c1c")
    assert by_n["01"]["concept"].startswith("Van Gogh")
    assert by_n["01"]["refs"][0]["link"] == "https://www.etsy.com/listing/4496909341"
    assert by_n["02"]["title"] == "Sankofa / Go Back And Fetch It"
    assert (by_n["02"]["shirtName"], by_n["02"]["shirt"]) == ("Moss", "#707a5c")
    assert by_n["02"]["refs"] == []


def test_scan_again_keeps_filled_records(review: Review) -> None:
    review.fill()
    assert [d["idea"] for d in review.scan()] == ["A test idea."] * 2


def test_build_refuses_gaps_then_writes_page_images_and_batches(review: Review) -> None:
    review.scan()
    page = review.out / "site" / "design-review.html"
    with pytest.raises(SystemExit):
        review.module.build(review.out)
    assert not page.exists()

    review.fill()
    review.module.build(review.out)
    html = page.read_text(encoding="utf8")
    assert "<title>Test Review</title>" in html
    assert "__DATA__" not in html
    assert len(list((review.out / "site" / "d").iterdir())) == 4
    with Image.open(next((review.out / "site" / "d").glob("*01-starry*-s.webp"))) as im:
        assert im.mode == "RGBA"
    plan = review.saved("publish-batches.json")
    assert sum(len(b) for b in plan) == 6
    assert "design-review.html" not in plan[0]


def test_batches_split_at_the_file_limit(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "BATCH_FILES", 2)
    site = tmp_path / "site"
    site.mkdir()
    for i in range(5):
        (site / f"{i}.jpg").write_bytes(b"x")
    html = site / "design-review.html"
    html.write_text("", encoding="utf8")
    assert [len(b) for b in script.batches(site, html)] == [2, 2, 1]


def test_results_group_tags_and_a_second_round_keeps_the_first_rounds(review: Review) -> None:
    tagged, untagged = review.tag("bigger text")
    recs = {r["id"]: r for r in review.saved("review-results.json")}
    assert (recs[tagged]["verdict"], recs[tagged]["note"]) == ("iterate", "bigger text")
    assert recs[untagged]["verdict"] == "untagged"

    first = (review.out / "review-results.json").read_bytes()
    review.module.results(review.out, review.tags)
    assert (review.out / "review-results-round1.json").read_bytes() == first
    assert (review.out / "review-results.json").exists()


def test_iterate_writes_a_numbered_brief_per_noted_design(
    review: Review, capsys: pytest.CaptureFixture[str]
) -> None:
    idea = review.ideas / "01-starry-new-year"
    (idea / "rejected").mkdir()
    Image.new("RGBA", (10, 10)).save(idea / "rejected" / "01-starry-new-year-v1.png")
    review.tag("Drop the\n outline", "")

    review.module.iterate(review.out)

    brief = (idea / "revision-2.md").read_text(encoding="utf8")
    assert "> Drop the outline" in brief
    assert "## Revision 2" in brief
    assert "Black (#1c1c1c)" in brief
    assert str(idea) in brief
    assert "__" not in brief
    assert not list((review.ideas / "02-sankofa").glob("revision-*.md"))
    assert "no note" in capsys.readouterr().out
