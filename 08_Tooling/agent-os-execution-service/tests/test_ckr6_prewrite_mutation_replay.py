"""Scratch-only exact-source mutation replay; no repository sources are edited."""
import inspect
import json
import pytest

from agent_os_execution_service import ckr6_actions_prewrite as pre
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service import ckr6_mutation_gate as gate
from agent_os_execution_service.ckr6_github_reader import GitHubIssueCommentReadUnavailable
from test_ckr6_actions_prewrite import event, pull, FakeTransport, FakeReader, decision, REPO
from test_ckr6_result_consumption import _result
from test_ckr6_mutation_gate import _fake_http, _noise_comment, _token_provider, REPOSITORY, ISSUE


def _mutant(func, original, replacement):
    source = inspect.getsource(func)
    assert source.count(original) == 1, "source changed: mutation not replayed"
    ns = vars(inspect.getmodule(func)).copy()
    exec(compile(source.replace(original, replacement), "<scratch-mutant>", "exec"), ns)
    return ns[func.__name__]


@pytest.mark.parametrize("indicator", ["retrieval_required", "notion_read_performed"])
@pytest.mark.parametrize("value", [False, None])
def test_read_evidence_removal_is_killed(indicator, value):
    check = """    if payload.get("status") == "sufficient" and (
        payload.get("retrieval_required") is not True
        or payload.get("notion_read_performed") is not True
    ):
        return False
"""
    mutant = _mutant(bridge.ckr6_result_admits_boundary, check, "")
    evidence = _result()
    if value is None:
        del evidence[indicator]
    else:
        evidence[indicator] = value
    assert bridge.ckr6_result_admits_boundary(evidence) is False
    assert mutant(evidence) is True


def test_wrong_linked_issue_is_killed(monkeypatch):
    monkeypatch.setattr(pre, "verify_producer", lambda *args, **kwargs: 900)
    check = """        if issue != expected_issue:
            raise PrewriteBlocked("prewrite-linked-issue-mismatch")
"""
    mutant = _mutant(pre.prewrite_decision, check, "")
    wrong = pull()
    wrong["body"] = "Part of #2426"
    monkeypatch.setattr(pre.gate, "run_gate", lambda **_: decision())
    def run(fn):
        return fn(event(), transport=FakeTransport([wrong]), reader=FakeReader([]))
    real = run(pre.prewrite_decision)
    assert real["admitted"] is False
    assert real["reason"] == "prewrite-linked-issue-mismatch"
    # The linked-issue check is load-bearing on its own: with the final
    # newest-request recheck neutralized, removing only that check admits.
    original_recheck = gate.recheck_mutation_boundary
    monkeypatch.setattr(pre.gate, "recheck_mutation_boundary",
                        lambda *args, **kwargs: True)
    assert run(mutant)["admitted"] is True
    # Defense in depth: with the real recheck active, the same mutant is
    # still blocked because the fresh populations hold no admitted request
    # for the wrong linked issue.
    monkeypatch.setattr(pre.gate, "recheck_mutation_boundary", original_recheck)
    blocked = run(mutant)
    assert blocked["admitted"] is False
    assert blocked["reason"] == "prewrite-ckr6-changed"


def test_main_forces_success_is_killed(monkeypatch, tmp_path, capsys):
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps(event()), encoding="utf-8")
    for key, value in {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_EVENT_NAME": "issue_comment",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_PATH": str(payload),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        pre, "prewrite_decision",
        lambda *a, **kw: {"admitted": False, "reason": "ckr6-boundary-blocked"},
    )
    mutant = _mutant(
        pre.main,
        '    return 0 if decision.get("admitted") is True else 1',
        '    return 0',
    )
    assert pre.main() == 1
    capsys.readouterr()
    assert mutant() == 0


@pytest.mark.parametrize("second_page", [[_noise_comment(100)], [_noise_comment(99)]])
def test_duplicate_comment_population_mutant_is_killed(monkeypatch, second_page):
    first_page = [_noise_comment(i) for i in range(1, 101)]
    def reader():
        http_get, _ = _fake_http([(200, first_page), (200, second_page)])
        return gate.PaginatedIssueCommentReader(
            token_provider=_token_provider(), http_get=http_get)
    with pytest.raises(GitHubIssueCommentReadUnavailable):
        reader().read_issue_comments(REPOSITORY, ISSUE)
    original = gate.read_bounded_comment_pages
    def mutated_read(fetch_page, *, require_unique_ids=False):
        return original(fetch_page, require_unique_ids=False)
    monkeypatch.setattr(gate, "read_bounded_comment_pages", mutated_read)
    assert len(reader().read_issue_comments(REPOSITORY, ISSUE)) == 101
