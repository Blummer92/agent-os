"""Independent contract assertions for the canonical execution-service owner."""
import json
import pytest
from agent_os_execution_service import canonical


def test_canonical_bytes_are_exact_and_configured_with_boolean_controls(monkeypatch):
    original = json.dumps
    observed = []

    def checked_dump(*args, **kwargs):
        observed.append(dict(kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(canonical.json, "dumps", checked_dump)
    assert canonical.canonical_bytes({"z": "café", "a": 1}) == '{"a":1,"z":"café"}'.encode("utf-8")
    assert len(observed) == 1
    assert observed[0] == {
        "sort_keys": True, "separators": (",", ":"),
        "ensure_ascii": False, "allow_nan": False,
    }


def test_canonical_bytes_reject_nonfinite_values():
    for value in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(ValueError):
            canonical.canonical_bytes({"value": value})


def test_canonical_json_preserves_exact_compact_unicode_contract(monkeypatch):
    original = json.dumps
    observed = []

    def checked_dump(*args, **kwargs):
        observed.append(dict(kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(canonical.json, "dumps", checked_dump)
    assert canonical.canonical_json({"z": "café", "a": 1}) == '{"a":1,"z":"café"}'
    assert observed == [{
        "sort_keys": True, "separators": (",", ":"), "ensure_ascii": False,
    }]
