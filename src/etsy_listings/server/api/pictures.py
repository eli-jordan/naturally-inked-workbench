"""A picture as an HTTP response. Its ETag names its content, so a browser that holds it is
answered ``304`` without the picture being read or drawn, and a smaller copy is drawn once."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from fastapi import Request
from fastapi.responses import Response
from PIL import Image

from etsy_listings.core.bounded_cache import BoundedCache
from etsy_listings.core.workspace.atomic import write_bytes_atomic
from etsy_listings.core.workspace.file_version import file_version
from etsy_listings.core.workspace.locks import keyed_lock
from etsy_listings.core.workspace.workspace import Workspace

WEBP = "image/webp"
IMMUTABLE_CACHE_CONTROL = "private, max-age=31536000, immutable"
KEPT_WEBP_QUALITY = 84
KEPT_WEBP_METHOD = 4
"""Higher effort and slightly tighter quality than an interactive frame's: encoded once and
served repeatedly over mobile links."""

_KEPT: BoundedCache[tuple[str, str], bytes] = BoundedCache(128 * 1024 * 1024, size=len)


@dataclass(frozen=True)
class Caching:
    if_none_match: str | None = None
    cache_dir: Path | None = None
    """Where small copies are kept across restarts."""
    immutable: bool = False
    """The URL names this content, so the browser never asks again."""

    @classmethod
    def of(
        cls, request: Request, workspace: Workspace, kind: str, *, immutable: bool = False
    ) -> Caching:
        return cls(request.headers.get("if-none-match"), workspace.cache(kind), immutable)


def file_key(path: Path, kind: str = "", longest: int | None = None) -> str:
    """Names one version of the file, and with ``kind`` and ``longest`` a copy made of it."""
    resolved = path.resolve()
    named = f"{kind}|{str(resolved).casefold()}|{longest}|{file_version(resolved)!r}"
    return hashlib.sha256(named.encode()).hexdigest()


def picture_response(
    etag: str,
    media_type: str,
    draw: Callable[[], bytes],
    caching: Caching,
    extra: Mapping[str, str] | None = None,
) -> Response:
    headers = {
        "ETag": f'"{etag}"',
        "Cache-Control": IMMUTABLE_CACHE_CONTROL if caching.immutable else "no-cache",
        **(extra or {}),
    }
    if caching.if_none_match == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return Response(draw(), media_type=media_type, headers=headers)


def _scope(cache_dir: Path | None) -> str:
    return "" if cache_dir is None else str(cache_dir.resolve()).casefold()


def drawing(name: str, cache_dir: Path | None) -> threading.RLock:
    """One drawing of ``name`` at a time: whoever waited reads what the first kept."""
    return keyed_lock(f"picture|{_scope(cache_dir)}|{name}")


def kept(name: str, cache_dir: Path | None) -> bytes | None:
    key = (_scope(cache_dir), name)
    held = _KEPT.get(key)
    if held is None and cache_dir is not None:
        with suppress(OSError):
            held = (cache_dir / name).read_bytes()
            _KEPT.put(key, held)
    return held


def keep(name: str, data: bytes, cache_dir: Path | None) -> None:
    _KEPT.put((_scope(cache_dir), name), data)
    if cache_dir is not None:
        with suppress(OSError):
            write_bytes_atomic(cache_dir / name, data)


def encode_webp(
    image: Image.Image, *, quality: int = KEPT_WEBP_QUALITY, method: int = KEPT_WEBP_METHOD
) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="WEBP", quality=quality, method=method)
    return buffer.getvalue()
