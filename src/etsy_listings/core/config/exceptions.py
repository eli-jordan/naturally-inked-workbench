"""Loads ``exceptions.yaml``, the sparse colour-slug override file."""

from __future__ import annotations

from pathlib import Path

from etsy_listings.core.config.errors import parse_model
from etsy_listings.core.config.slug import ColourExceptions


def load_exceptions(path: Path) -> ColourExceptions:
    if not path.is_file():
        return ColourExceptions(root={})
    return parse_model(ColourExceptions, path, path.read_bytes())
