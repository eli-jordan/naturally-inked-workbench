"""A scene's gallery tile is one picture, however its requests interleave."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Literal

import pytest
from PIL import Image, ImageDraw

from etsy_listings.server.api import scene_responses

IDENTITY = "sha256:tile-race"
_Shrunk = Literal["tile", "editor"]


def _scene() -> Image.Image:
    scene = Image.new("RGB", (1500, 1800), (60, 90, 70))
    draw = ImageDraw.Draw(scene)
    for line in range(40):
        draw.text((200, 100 + line * 40), "Meet Hello Rocky " * 6, fill=(250, 240, 230))
    return scene


def _tile_now(cache_dir: Path) -> bytes | None:
    return scene_responses._cached_shrunk(IDENTITY, "tile", cache_dir)


def test_a_request_while_the_previews_are_stored_gets_the_same_tile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = scene_responses.keep
    between: list[bytes | None] = []

    def store_then_ask(name: str, data: bytes, cache_dir: Path | None) -> None:
        store(name, data, cache_dir)
        if len(between) < 2:
            between.append(None)
            between[-1] = _tile_now(tmp_path)

    monkeypatch.setattr(scene_responses, "keep", store_then_ask)
    tile = scene_responses._shrunk_webp(IDENTITY, _scene, tmp_path, scale="tile")

    assert [seen for seen in between if seen is not None and seen != tile] == []
    assert _tile_now(tmp_path) == tile


def test_a_request_that_missed_the_tile_just_before_it_was_stored_gets_the_same_tile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = scene_responses.kept
    stored: list[bytes] = []

    def miss_then_store(name: str, cache_dir: Path | None) -> bytes | None:
        found = read(name, cache_dir)
        if not stored:
            stored.append(b"")
            stored[0] = scene_responses._shrunk_webp(IDENTITY, _scene, tmp_path, scale="tile")
        return found

    monkeypatch.setattr(scene_responses, "kept", miss_then_store)

    assert _tile_now(tmp_path) == stored[0]


@pytest.mark.parametrize(("first", "second"), [("editor", "tile"), ("tile", "editor")])
def test_an_editor_and_a_tile_asked_at_once_encode_the_scene_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: _Shrunk, second: _Shrunk
) -> None:
    identity = f"sha256:single-flight-{first}"
    composing, second_missed = threading.Event(), threading.Event()
    encodes: list[_Shrunk] = []
    cached, encode = scene_responses._cached_shrunk, scene_responses._encode_shrunk_webp

    def looking(wanted: str, scale: _Shrunk, cache_dir: Path | None) -> bytes | None:
        found = cached(wanted, scale, cache_dir)
        if scale == second:
            second_missed.set()
        return found

    def encoding(*args, scale: _Shrunk, **kwargs) -> bytes:
        encodes.append(scale)
        return encode(*args, scale=scale, **kwargs)

    def slow_draw() -> Image.Image:
        composing.set()
        assert second_missed.wait(5)
        return _scene()

    monkeypatch.setattr(scene_responses, "_cached_shrunk", looking)
    monkeypatch.setattr(scene_responses, "_encode_shrunk_webp", encoding)
    answers: dict[_Shrunk, bytes] = {}

    def ask(scale: _Shrunk) -> None:
        answers[scale] = scene_responses._shrunk_webp(identity, slow_draw, tmp_path, scale=scale)

    asked = [threading.Thread(target=ask, args=(scale,)) for scale in (first, second)]
    asked[0].start()
    assert composing.wait(5)
    asked[1].start()
    for thread in asked:
        thread.join(10)

    assert encodes == [first]
    assert answers["tile"] == cached(identity, "tile", tmp_path)
    assert answers["editor"] != answers["tile"]
