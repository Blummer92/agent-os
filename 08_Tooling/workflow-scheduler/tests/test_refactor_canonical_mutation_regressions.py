"""Mutation regression oracles for shared Scheduler canonical behavior."""
import hashlib
import json
import pytest
from workflow_scheduler import canonical


def test_scheduler_canonical_bytes_and_digest_exact_contract(monkeypatch):
    original = json.dumps
    options = []

    def capture(*args, **kwargs):
        options.append(dict(kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(canonical.json, "dumps", capture)
    payload = {"z": "café", "a": 1}
    expected = '{"a":1,"z":"café"}'.encode("utf-8")
    assert canonical.canonical_bytes(payload) == expected
    assert canonical.semantic_digest("trial", payload) == hashlib.sha256(b"trial:v1\0" + expected).hexdigest()
    assert options == [{
        "sort_keys": True, "separators": (",", ":"), "ensure_ascii": False, "allow_nan": False
    }] * 2


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_scheduler_rejects_nonfinite_digest_input(bad):
    with pytest.raises(ValueError):
        canonical.canonical_bytes({"value": bad})
    with pytest.raises(ValueError):
        canonical.semantic_digest("trial", {"value": bad})
