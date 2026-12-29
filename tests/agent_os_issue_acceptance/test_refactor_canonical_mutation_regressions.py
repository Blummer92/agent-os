"""Negative and boundary oracles for extracted issue-acceptance primitives."""
import json
import pytest
from scripts.agent_os_issue_acceptance import canonical


def test_exact_serializers_keep_unicode_and_explicit_canonical_json_options(monkeypatch):
    original = json.dumps
    options = []

    def capture(*args, **kwargs):
        options.append(dict(kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(canonical.json, "dumps", capture)
    payload = {"z": "café", "a": 1}
    expected = '{"a":1,"z":"café"}'
    assert canonical.canonical_bytes(payload) == expected.encode("utf-8")
    assert canonical.canonical_json(payload) == expected
    assert options == [
        {"ensure_ascii": False, "sort_keys": True, "separators": (",", ":")},
        {"sort_keys": True, "separators": (",", ":"), "ensure_ascii": False},
    ]


def test_exact_text_checks_bounds_type_and_control_characters():
    assert canonical.exact_text("x" * 4096, "source") == "x" * 4096
    assert canonical.exact_text("€", "source", maximum=3) == "€"
    with pytest.raises(ValueError, match="source is outside bounds"):
        canonical.exact_text("x" * 4097, "source")  # default 4096, not explicit override
    for bad in ("", "x" * 4097, "ab\n", "\x7f", "éé"):
        with pytest.raises(ValueError, match="source is outside bounds"):
            canonical.exact_text(bad, "source", maximum=3 if bad == "éé" else 4096)
    for bad in (None, 7, True, ["x"], type("S", (str,), {})("x")):
        with pytest.raises(TypeError, match="source must be a built-in string"):
            canonical.exact_text(bad, "source")


def test_strict_keys_reject_missing_and_unknown_with_exact_reasons():
    expected = frozenset({"a", "b"})
    assert canonical.strict_keys({"a": 1, "b": 2}, expected, "request") is None
    with pytest.raises(ValueError, match=r"request is missing fields: \['b'\]"):
        canonical.strict_keys({"a": 1}, expected, "request")
    with pytest.raises(ValueError, match=r"request contains unknown fields: \['c'\]"):
        canonical.strict_keys({"a": 1, "b": 2, "c": 3}, expected, "request")
