"""Read-only acceptance audit of the ChatGPT -> GitHub write boundary."""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ckr6_write_boundary_audit", HERE / "scripts/agent_os_ckr6_write_boundary_audit.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def test_untrusted_repository_refused_before_network(monkeypatch):
    monkeypatch.setattr(mod, "_read", lambda path: (_ for _ in ()).throw(AssertionError(path)))
    try:
        mod.audit("another/repo")
    except ValueError as error:
        assert str(error) == "github-repository-unapproved"
    else:
        raise AssertionError("foreign repository must be refused")


def test_positive_readback_cannot_falsely_claim_enforcement(monkeypatch):
    called = []

    def reader(path):
        called.append(path)
        if path.endswith("/rulesets"):
            return [{"enforcement": "active", "name": "protected-branches"}]
        if "/environments/" in path:
            return {"protection_rules": [{"type": "required_reviewers"}]}
        return {"name": "CKR6 prewrite"}

    monkeypatch.setattr(mod, "_read", reader)
    result = mod.audit()
    assert result["active_ruleset_count"] == 1
    assert result["protected_environment_reviewers_configured"] is True
    assert result["trusted_workflow_present"] is True
    assert result["production_enforcement_qualified"] is False
    assert result["chatgpt_connector_contents_read_only"] == "NOT_VERIFIED"
    assert len(called) == 3


def test_missing_environment_reviewers_is_visible(monkeypatch):
    def reader(path):
        if path.endswith("/rulesets"):
            return []
        if "/environments/" in path:
            return {"protection_rules": []}
        return {"name": "CKR6 prewrite"}
    monkeypatch.setattr(mod, "_read", reader)
    r = mod.audit()
    assert r["protected_environment_reviewers_configured"] is False
    assert r["active_ruleset_count"] == 0
    assert not r["production_enforcement_qualified"]


def test_only_gh_api_get_calls_allowed(monkeypatch):
    class Result:
        returncode = 0
        stdout = "[]"
    observed = []
    def fake_run(argv, **kwargs):
        observed.append(tuple(argv))
        return Result()
    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    assert mod._read("repos/Blummer92/agent-os/rulesets") == []
    assert observed == [("gh", "api", "repos/Blummer92/agent-os/rulesets")]
