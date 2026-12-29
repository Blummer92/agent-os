"""Shared bounded preflight field validation (no retrieval or policy decisions)."""


def _text(value: object, name: str, *, max_chars: int = 512) -> None:
    if type(value) is not str:
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be non-empty")
    if len(value) > max_chars:
        raise ValueError(f"{name} is oversized")


def _items(value: object, name: str, *, max_chars: int = 512) -> None:
    if type(value) is not tuple:
        raise TypeError(f"{name} must be a tuple")
    if len(value) > 20:
        raise ValueError(f"{name} is oversized")
    for item in value:
        _text(item, name, max_chars=max_chars)
