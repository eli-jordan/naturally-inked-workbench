"""Pydantic ``before`` validators for a section or list present but null, which
YAML writes as ``key:`` and Etsy sends as ``null``."""

from __future__ import annotations


def section_or_empty(value: object) -> object:
    return {} if value is None else value


def list_or_empty(value: object) -> object:
    return () if value is None else value
