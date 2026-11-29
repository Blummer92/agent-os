"""Focused PR 4174 M0004/M0005 source-budget and config-validation regressions."""
from types import SimpleNamespace
import json
import pytest
from scripts import jscpd_advisory as scanner

@pytest.mark.parametrize("delta,reason", [
    (-1, "no-eligible-source-input"),
    (0, "no-eligible-source-input"),
    (1, "tree-budget-exceeded"),
], ids=["below-limit", "at-limit-not-over-budget", "above-limit"])
def test_tree_budget_exact_size_boundaries(monkeypatch, tmp_path, delta, reason):
    # Synthetic inventory metadata exercises exact MAX_TREE boundary without
    # allocating 96MB or launching a native scanner.
    item = SimpleNamespace(path="scripts/other.xyz", blob="0" * 40,
                           size=scanner.MAX_TREE + delta,
                           component="scripts", profile="production", language="unsupported")
    monkeypatch.setattr(scanner, "discover", lambda root, sha: SimpleNamespace(files=[item]))
    monkeypatch.setattr(scanner, "classify", lambda *args: (None, "unsupported-format"))
    with pytest.raises(scanner.ScanError, match=f"^{reason}$"):
        scanner._stage(tmp_path, "a" * 40, tmp_path / "stage", "production", {}, 8)

@pytest.mark.parametrize("field", ["min_lines", "min_tokens"])
@pytest.mark.parametrize("bad", [0, -1, True, False, 5.5, "5", None],
                         ids=["zero", "negative", "true", "false", "float", "string", "null"])
def test_threshold_rejects_invalid_value_with_stable_reason(field, bad):
    data = json.loads(scanner.PROFILES.read_bytes())
    data["thresholds"]["balanced"][field] = bad
    try:
        scanner._load_config(json.dumps(data).encode())
    except scanner.ScanError as exc:
        assert str(exc) == "invalid-config-threshold", (
            f"{field}={bad!r} unexpectedly failed a later guard: {exc}"
        )
    except Exception as exc:
        pytest.fail(f"{field}={bad!r}: wrong exception {type(exc).__name__}: {exc}")
    else:
        pytest.fail(f"{field}={bad!r} unexpectedly accepted")

def test_threshold_valid_config_control():
    assert isinstance(scanner._load_config(scanner.PROFILES.read_bytes()), dict)
