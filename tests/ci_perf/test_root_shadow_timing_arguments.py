"""External QA: PR 4171 M0001 timing option pairing differential."""
import pytest
from scripts.ci_perf import root_shadow as shadow

@pytest.mark.parametrize(("operation", "flags", "rc_expected", "plans_expected"), [
    ("plan", [], 0, 1),
    ("plan", ["--timing-junit", "ref.xml"], 2, 0),
    ("plan", ["--timing-junit-sha256", "a" * 64], 2, 0),
    ("plan", ["--timing-junit", "ref.xml", "--timing-junit-sha256", "a" * 64], 0, 1),
    ("run", ["--timing-junit", "ref.xml", "--timing-junit-sha256", "a" * 64], 2, 0),
    ("compare", ["--timing-junit", "ref.xml", "--timing-junit-sha256", "a" * 64], 2, 0),
], ids=["no-flags", "only-junit", "only-digest", "both-on-plan", "both-on-run", "both-on-compare"])
def test_cli_timing_option_pairing_before_execution(monkeypatch, tmp_path, operation, flags, rc_expected, plans_expected):
    # Exercise real CLI argument handling; no root collection, workflow, or network.
    plans = []
    monkeypatch.setattr(shadow.sys, "argv", ["root_shadow", operation, str(tmp_path / "out.json"), *flags])
    monkeypatch.setattr(shadow, "identity", lambda: {"head": "a" * 40, "run": "1", "attempt": "1"})
    monkeypatch.setattr(shadow, "plan", lambda *args, **kwargs: plans.append((args, kwargs)))
    monkeypatch.setattr(shadow, "run_lane", lambda *args, **kwargs: pytest.fail("unexpected lane execution"))
    monkeypatch.setattr(shadow, "compare", lambda *args, **kwargs: pytest.fail("unexpected parity execution"))
    actual = shadow.main()
    assert actual == rc_expected, f"CLI exit {actual}, expected {rc_expected} for {operation} {flags!r}"
    assert len(plans) == plans_expected, "a rejected argument set reached plan()"
    if plans_expected:
        assert (plans[0][0][2] is not None) == bool(flags), "timing reference incorrectly forwarded"
