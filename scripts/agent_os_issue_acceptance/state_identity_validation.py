"""Shared identity-validation sequence for two non-authorizing state readers.

Callers supply their own exact-text validator and regex, preserving the
operational-state distinction for empty strings and all legacy error text.
"""
from __future__ import annotations

from collections.abc import Callable
from re import Pattern


def require_repository(
    value: object,
    validate_text: Callable[[object, str, int], str],
    pattern: Pattern[str],
) -> str:
    text = validate_text(value, "repository", 255)
    if not pattern.fullmatch(text):
        raise ValueError("repository is malformed")
    return text


def require_sha40(
    value: object,
    name: str,
    validate_text: Callable[[object, str, int], str],
    pattern: Pattern[str],
) -> str:
    text = validate_text(value, name, 40)
    if not pattern.fullmatch(text):
        raise ValueError(f"{name} must be a lowercase 40-character SHA")
    return text
