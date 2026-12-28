"""A template's prediction files are unpacked to check them once, not on every start."""

from __future__ import annotations

from pathlib import Path

import pytest

from etsy_listings.core.preparation import evidence_reader, predictions
from etsy_listings.core.preparation.evidence_reader import EvidenceReader

from tests.support.marigold import listing_with_prepared_marigold


def _count_checks(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """As after a restart: what this process remembers is gone."""
    predictions._validated_file.cache_clear()
    checked: list[Path] = []
    real = evidence_reader.validate_prediction_file

    def counting(path: Path, *, role: str, checksum: str, size: tuple[int, int]) -> None:
        checked.append(path)
        real(path, role=role, checksum=checksum, size=size)

    monkeypatch.setattr(evidence_reader, "validate_prediction_file", counting)
    return checked


def test_evidence_found_sound_is_not_unpacked_again_after_a_restart(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = listing_with_prepared_marigold(workspace_root)
    (evidence,) = EvidenceReader(workspace).current("shirt")
    assert EvidenceReader(workspace).valid(evidence)
    checked = _count_checks(monkeypatch)

    assert EvidenceReader(workspace).valid(evidence)
    assert checked == []


def test_a_prediction_file_that_changes_is_checked_again(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = listing_with_prepared_marigold(workspace_root)
    reader = EvidenceReader(workspace)
    (evidence,) = reader.current("shirt")
    assert reader.valid(evidence)
    checked = _count_checks(monkeypatch)
    depth = next(p for p in evidence.predictions if p.role == "depth")
    reader.path(depth.path).write_bytes(b"not an archive")

    assert not reader.valid(evidence)
    assert not reader.valid(evidence), "a file that failed is never remembered as sound"
    assert set(checked) == {reader.path(depth.path)}
