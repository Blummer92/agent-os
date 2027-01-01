"""Adversarial GitHub Actions CKR6 prewrite gate tests.

No network, GitHub write, model invocation or worker execution.
"""
from __future__ import annotations

from types import SimpleNamespace
from copy import deepcopy
import hashlib
import json
import re
from agent_os_execution_service.ckr6_github_bridge import COMMAND_PREFIX

import pytest

from agent_os_execution_service import ckr6_actions_prewrite as gate
from agent_os_execution_service import ckr6_github_bridge as bridge
from test_ckr6_result_consumption import _result

_REAL_RECHECK = gate.gate.recheck_mutation_boundary

REPO = "Blummer92/agent-os"
PR = 4281
ISSUE = 2425
HEAD = "a" * 40
OTHER = "b" * 40
OWNER_ID = 32861845


def event(*, head=HEAD, body=None):
    request_body = COMMAND_PREFIX + '{"issue_number":4281,"operation":"issue-start","repository":"Blummer92/agent-os","task_reference":"PR #4281 ' + head + '"}'
    digest = hashlib.sha256(request_body.encode("utf-8")).hexdigest()
    body = body if body is not None else f"/agent-os begin-coding {head} issue={ISSUE} request=700 task={digest}"
    return {
        "action": "created",
        "repository": {"full_name": REPO},
        "sender": {"id": OWNER_ID},
        "issue": {"number": PR, "pull_request": {"url": "https://api.github.com/pr"}},
        "comment": {
            "id": 701, "user": {"id": OWNER_ID, "login": "Blummer92"},
            "body": body,
            "created_at": "2026-12-09T16:00:00Z",
            "updated_at": "2026-12-09T16:00:00Z",
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{PR}",
            "html_url": f"https://github.com/{REPO}/pull/{PR}#issuecomment-701",
        },
    }


def pull(*, head=HEAD):
    return {
        "number": PR, "state": "open", "draft": True,
        "body": f"Part of #{ISSUE}",
        "head": {"sha": head, "ref": "agent/approved", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }


class FakeTransport:
    def __init__(self, records=None):
        self.records = list(records or [pull()])
        self.calls = 0

    def read_comment(self, comment_id):
        if comment_id == 701:
            return deepcopy(event()["comment"])
        if comment_id == 700:
            original = deepcopy(event()["comment"])
            original["id"] = 700
            original["body"] = COMMAND_PREFIX + '{"issue_number":4281,"operation":"issue-start","repository":"Blummer92/agent-os","task_reference":"PR #4281 ' + HEAD + '"}'
            original["html_url"] = f"https://github.com/{REPO}/pull/{PR}#issuecomment-700"
            original["created_at"] = "2026-12-09T15:59:00Z"
            original["updated_at"] = original["created_at"]
            return original
        raise AssertionError("unknown comment")

    def read_pull(self, number):
        assert number == PR
        self.calls += 1
        return self.records[min(self.calls - 1, len(self.records) - 1)]


class FakeReader:
    def __init__(self, decisions, populations=None):
        self.decisions = decisions
        self.calls = 0
        self.populations = populations or {}
        self.population_reads = []

    def read_issue_comments(self, repository, number):
        assert repository == REPO
        self.population_reads.append(number)
        return deepcopy(self.populations.get(number, []))


def decision(*, admitted=True, status="sufficient", operation="issue-start", request=700):
    return SimpleNamespace(admitted=admitted, status=status, operation=operation,
                           request_comment_id=request, reason_code="admitted" if admitted else "blocked")


@pytest.fixture(autouse=True)
def _stub_producer_proof(monkeypatch):
    monkeypatch.setattr(gate, "verify_producer", lambda *args, **kwargs: 900)
    # Existing tests stub the gate decision itself; the final newest-request
    # recheck is exercised for real in the injection tests below.
    monkeypatch.setattr(gate.gate, "recheck_mutation_boundary",
                        lambda *args, **kwargs: True)


@pytest.mark.parametrize("change", [
    lambda x: x.update(action="edited"),
    lambda x: x["repository"].update(full_name="other/repo"),
    lambda x: x["sender"].update(id=7),
    lambda x: x["comment"]["user"].update(id=7),
    lambda x: x["comment"].update(updated_at="2026-12-09T16:00:01Z"),
    lambda x: x["comment"].update(body="/agent-os begin-coding " + HEAD + " extra"),
    lambda x: x["issue"].pop("pull_request"),
    lambda x: x["comment"].update(html_url=f"https://github.com/{REPO}/issues/{PR}#issuecomment-701"),
])
def test_untrusted_event_never_reads_provider(change):
    obj = event()
    change(obj)
    transport = FakeTransport()
    reader = FakeReader([])
    assert gate.prewrite_decision(obj, transport=transport, reader=reader)["admitted"] is False
    assert transport.calls == 0


@pytest.mark.parametrize("changed", [
    {"head": OTHER}, {"draft": False}, {"body": "Part of #2425\nPart of #2426"},
    {"body": "No governing issue"}, {"base": {"ref": "dev", "repo": {"full_name": REPO}}},
])
def test_stale_or_invalid_pr_cannot_reach_gate(monkeypatch, changed):
    p = pull()
    for key, value in changed.items():
        if key == "head":
            p["head"]["sha"] = value
        else:
            p[key] = value
    transport = FakeTransport([p])
    reader = FakeReader([])
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: pytest.fail("CKR6 must not run"))
    assert gate.prewrite_decision(event(), transport=transport, reader=reader)["admitted"] is False


@pytest.mark.parametrize("value", [
    decision(admitted=False), decision(status="insufficient"),
    decision(status="manual-review"), decision(operation="failed-repair"),
    decision(status="unavailable-safe-fallback"),
])
def test_blocked_ckr6_never_admits(monkeypatch, value):
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: value)
    outcome = gate.prewrite_decision(event(), transport=FakeTransport(), reader=FakeReader([]))
    assert outcome["admitted"] is False and outcome["write_authorized"] is False


def test_valid_ckr6_is_rechecked_before_next_stage(monkeypatch):
    calls = []
    def check(**kwargs):
        calls.append(kwargs["head_sha"])
        return decision()
    monkeypatch.setattr(gate.gate, "run_gate", check)
    outcome = gate.prewrite_decision(event(), transport=FakeTransport(), reader=FakeReader([]))
    assert outcome["admitted"] is True
    assert outcome["write_authorized"] is False
    assert outcome["worker_executed"] is False
    assert calls == [HEAD]


def test_revocation_or_new_request_between_reads_blocks(monkeypatch):
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision(request=702))
    outcome = gate.prewrite_decision(event(), transport=FakeTransport(), reader=FakeReader([]))
    assert outcome["admitted"] is False


def test_head_changes_after_ckr6_blocks(monkeypatch):
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    outcome = gate.prewrite_decision(
        event(), transport=FakeTransport([pull(), pull(head=OTHER)]), reader=FakeReader([]))
    assert outcome["admitted"] is False


def test_mismatched_request_identity_blocks_even_with_valid_status(monkeypatch):
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision(request=999))
    outcome = gate.prewrite_decision(event(), transport=FakeTransport(), reader=FakeReader([]))
    assert outcome["admitted"] is False


def test_unavailable_provider_blocks_and_returns_no_secret(monkeypatch):
    transport = FakeTransport()
    def unavailable(_):
        raise RuntimeError("private-token-would-leak")
    transport.read_comment = unavailable
    outcome = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert outcome["reason"] == "prewrite-source-unavailable"
    assert "private-token" not in str(outcome)


def test_forged_github_comment_readback_cannot_admit(monkeypatch):
    transport = FakeTransport()
    def spoofed(_):
        altered = deepcopy(event()["comment"])
        altered["user"]["id"] = 9999
        return altered
    transport.read_comment = spoofed
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: pytest.fail("should not read gate"))
    result = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert result["admitted"] is False
    assert transport.calls == 0


def test_event_changed_after_github_readback_blocks(monkeypatch):
    transport = FakeTransport()
    bad = event()
    bad["comment"]["body"] = "/agent-os begin-coding " + OTHER
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: pytest.fail("should not run"))
    outcome = gate.prewrite_decision(bad, transport=transport, reader=FakeReader([]))
    assert outcome["admitted"] is False
    assert transport.calls == 0


def test_ordering_prewrite_before_guarded_coding_callback(monkeypatch):
    events = []
    def checked(**kwargs):
        events.append("ckr6-verified")
        return decision()
    monkeypatch.setattr(gate.gate, "run_gate", checked)
    result = gate.prewrite_decision(event(), transport=FakeTransport(), reader=FakeReader([]))
    if result["admitted"]:
        events.append("coding-callback")
    assert events == ["ckr6-verified", "coding-callback"]


@pytest.mark.parametrize("ckr_status", ["insufficient", "manual-review", "unavailable-safe-fallback"])
def test_blocked_ckr6_prevents_guarded_coding_callback(monkeypatch, ckr_status):
    events = []
    def checked(**kwargs):
        events.append("ckr6-refused")
        return decision(admitted=False, status=ckr_status)
    monkeypatch.setattr(gate.gate, "run_gate", checked)
    result = gate.prewrite_decision(event(), transport=FakeTransport(), reader=FakeReader([]))
    if result["admitted"]:
        events.append("coding-callback")
    assert events == ["ckr6-refused"]


def test_workflow_is_read_only_and_never_dispatches_worker():
    from pathlib import Path
    root = next(p for p in Path(__file__).resolve().parents if (p / ".github/workflows").is_dir())
    workflow = (root / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text()
    assert "issue_comment:" in workflow
    assert "persist-credentials: false" in workflow
    assert "python -m agent_os_execution_service.ckr6_actions_prewrite" in workflow
    assert "python -m agent_os_execution_service.ckr6_actions_receipt_guard" in workflow
    # Admission itself stays read-only; write permission exists only in the
    # separately gated hosted claim/publish jobs, never in admission or coding.
    jobs = {}
    current = None
    for line in workflow.splitlines():
        match = re.match(r"^  ([a-z][a-z0-9-]*):$", line)
        if match:
            current = match.group(1)
            jobs[current] = []
        elif current:
            jobs[current].append(line)
    sections = {name: "\n".join(lines) for name, lines in jobs.items()}
    for name in ("prewrite-admission", "claim-bound-coding", "hosted-coding"):
        assert "contents: write" not in sections[name], name
        assert "issues: write" not in sections[name], name
    assert "contents: read" in sections["prewrite-admission"]
    assert "vars.AGENT_OS_CKR6_HOSTED_WRITER_ENABLED == 'true'" in sections["hosted-preflight"]
    assert "AGENT_OS_CKR6_PROVIDER_CREDENTIAL" not in sections["hosted-claim"]
    assert "AGENT_OS_CKR6_PROVIDER_CREDENTIAL" not in sections["hosted-publish"]


def test_selector_revoked_during_final_ckr6_read_blocks(monkeypatch):
    transport = FakeTransport()
    reads = 0

    def read_comment(_):
        nonlocal reads
        reads += 1
        record = deepcopy(event()["comment"])
        if reads == 2:
            record["updated_at"] = "2026-12-09T16:01:00Z"
        return record

    transport.read_comment = lambda comment_id: (read_comment(comment_id) if comment_id == 701 else FakeTransport().read_comment(comment_id))
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert reads == 2
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-comment-changed"


def test_head_moves_during_final_ckr6_read_blocks(monkeypatch):
    # One final full gate (not two) still rejects a PR head that changes
    # after the first independently read PR binding.
    transport = FakeTransport([pull(), pull(head=OTHER)])
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert transport.calls == 2
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-head-not-current"


def test_final_read_unavailable_fails_closed(monkeypatch):
    transport = FakeTransport()
    reads = 0

    def read_comment(_):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise OSError("unavailable")
        return deepcopy(event()["comment"])

    transport.read_comment = lambda comment_id: (read_comment(comment_id) if comment_id == 701 else FakeTransport().read_comment(comment_id))
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["write_authorized"] is False
    assert result["reason"] == "prewrite-source-unavailable"


def test_final_read_owner_identity_change_blocks(monkeypatch):
    transport = FakeTransport()
    reads = 0
    def read_comment(_):
        nonlocal reads
        reads += 1
        record = deepcopy(event()["comment"])
        if reads == 2:
            record["user"]["login"] = "different-user"
        return record
    transport.read_comment = lambda comment_id: (read_comment(comment_id) if comment_id == 701 else FakeTransport().read_comment(comment_id))
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-comment-changed"


def test_wrong_linked_issue_mutation_blocks_before_ckr6(monkeypatch):
    altered = pull()
    altered["body"] = "Part of #2426"
    transport = FakeTransport([altered])
    monkeypatch.setattr(
        gate.gate, "run_gate",
        lambda **_: pytest.fail("wrong linked issue must not reach CKR6"),
    )
    result = gate.prewrite_decision(
        event(), transport=transport, reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-linked-issue-mismatch"
    assert result["write_authorized"] is False
    assert transport.calls == 1


def test_legacy_head_only_selector_cannot_admit():
    old = event(body="/agent-os begin-coding " + HEAD)
    result = gate.prewrite_decision(
        old, transport=FakeTransport(), reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-command-invalid"


def test_main_refusal_exit_is_nonzero_even_when_runner_could_be_green(
        monkeypatch, tmp_path, capsys):
    import json

    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event()), encoding="utf-8")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setattr(
        gate, "prewrite_decision",
        lambda *_args, **_kwargs: {
            "admitted": False, "write_authorized": False,
            "worker_executed": False, "merge_authorized": False,
            "reason": "ckr6-boundary-blocked",
        },
    )
    assert gate.main() == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["admitted"] is False
    assert receipt["write_authorized"] is False


def test_exact_request_task_digest_mismatch_blocks(monkeypatch):
    altered = event()
    altered["comment"]["body"] = altered["comment"]["body"].replace(
        "task=" + altered["comment"]["body"].split("task=")[1],
        "task=" + "f" * 64,
    )
    transport = FakeTransport()
    transport.read_comment = lambda comment_id: (
        deepcopy(altered["comment"]) if comment_id == 701
        else FakeTransport().read_comment(comment_id)
    )
    monkeypatch.setattr(
        gate.gate, "run_gate", lambda **_: pytest.fail("CKR6 must not run"),
    )
    result = gate.prewrite_decision(
        altered, transport=transport, reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-task-mismatch"


def test_different_request_id_same_pr_head_blocks(monkeypatch):
    altered = event()
    altered["comment"]["body"] = altered["comment"]["body"].replace(
        "request=700", "request=702")
    transport = FakeTransport()
    transport.read_comment = lambda comment_id: (
        deepcopy(altered["comment"]) if comment_id == 701
        else FakeTransport().read_comment(comment_id)
    )
    monkeypatch.setattr(
        gate.gate, "run_gate", lambda **_: pytest.fail("CKR6 must not run"),
    )
    result = gate.prewrite_decision(
        altered, transport=transport, reader=FakeReader([]))
    assert result["admitted"] is False


def test_producer_proof_unavailable_blocks(monkeypatch):
    monkeypatch.setattr(
        gate, "verify_producer",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("producer unavailable")),
    )
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(
        event(), transport=FakeTransport(), reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["write_authorized"] is False
    assert result["reason"] == "prewrite-source-unavailable"


def test_single_gate_evaluation_happens_after_producer_and_final_readbacks(monkeypatch):
    observed = []
    transport = FakeTransport()
    previous_read = transport.read_comment

    def record_read(identifier):
        observed.append("comment")
        return previous_read(identifier)

    def producer(*_args, **_kwargs):
        observed.append("producer")
        return 900

    def current_gate(**_kwargs):
        observed.append("gate")
        return decision()

    transport.read_comment = record_read
    monkeypatch.setattr(gate, "verify_producer", producer)
    monkeypatch.setattr(gate.gate, "run_gate", current_gate)
    monkeypatch.setattr(gate.gate, "recheck_mutation_boundary",
                        lambda *a, **k: observed.append("recheck") or True)
    result = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert result["admitted"] is True
    assert observed.count("gate") == 1
    # Stable baseline ID. Producer, then gate, then revocation rereads, and
    # the newest-request recheck is the last read before the receipt.
    assert observed.index("comment") < observed.index("producer") < observed.index("gate")
    assert observed[observed.index("gate") + 1:] == ["comment", "comment", "recheck"]


def test_late_new_request_refused_after_authenticated_producer(monkeypatch):
    observed = []
    monkeypatch.setattr(gate, "verify_producer",
                        lambda *_a, **_k: observed.append("producer") or 900)
    monkeypatch.setattr(gate.gate, "run_gate",
                        lambda **_kw: observed.append("gate") or decision(request=702))
    result = gate.prewrite_decision(event(), transport=FakeTransport(), reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-ckr6-changed"
    assert observed == ["producer", "gate"]


@pytest.mark.parametrize("status", ["sufficient", "not-needed"])
def test_exact_authority_arguments_and_complete_admission_receipt(monkeypatch, status):
    """A passing CKR6 flag is not proof unless the selected context is exact."""
    selector = event()
    transport = FakeTransport()
    reader = FakeReader([])
    request = transport.read_comment(700)
    observed = []

    def producer(actual_transport, actual_reader, **kwargs):
        assert actual_transport is transport
        assert actual_reader is reader
        assert kwargs == {
            "thread": PR,
            "kind": "pr",
            "request_id": 700,
            "request_created": request["created_at"],
            "request_body": request["body"],
            "selector_created": selector["comment"]["created_at"],
        }
        observed.append("producer")
        return 900

    def final_gate(**kwargs):
        assert kwargs == {
            "reader": reader,
            "repository": REPO,
            "issue_number": ISSUE,
            "pr_number": PR,
            "head_repository": REPO,
            "head_branch": "agent/approved",
            "head_sha": HEAD,
        }
        observed.append("gate")
        return decision(status=status)

    def final_recheck(actual_reader, **kwargs):
        assert actual_reader is reader
        assert kwargs["repository"] == REPO
        assert kwargs["issue_number"] == ISSUE
        assert kwargs["pr_number"] == PR
        assert kwargs["head_sha"] == HEAD
        assert kwargs["expected"].request_comment_id == 700
        assert kwargs["expected"].status == status
        observed.append("recheck")
        return True

    monkeypatch.setattr(gate, "verify_producer", producer)
    monkeypatch.setattr(gate.gate, "run_gate", final_gate)
    monkeypatch.setattr(gate.gate, "recheck_mutation_boundary", final_recheck)
    result = gate.prewrite_decision(selector, transport=transport, reader=reader)
    assert result == {
        "admitted": True,
        "write_authorized": False,
        "worker_executed": False,
        "merge_authorized": False,
        "reason": "prewrite-ckr6-admitted",
        "pr_number": PR,
        "head_sha": HEAD,
        "request_comment_id": 700,
        "selector_comment_id": 701,
        "linked_issue_number": ISSUE,
        "task_digest": selector["comment"]["body"].split("task=")[1],
        "producer_result_comment_id": 900,
    }
    assert observed == ["producer", "gate", "recheck"]
    assert transport.calls == 2


def _population():
    request = FakeTransport().read_comment(700)
    request["user"]["type"] = "User"
    result = {
        "id": 900,
        "body": bridge.serialize_ckr6_result_comment(
            _result(issue_number=PR), request_comment_id=700),
        "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
        "created_at": "2026-12-09T15:59:30Z",
        "updated_at": "2026-12-09T15:59:30Z",
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/{PR}",
        "html_url": f"https://github.com/{REPO}/pull/{PR}#issuecomment-900",
    }
    return {PR: [request, result], ISSUE: []}


def _newer_request(comment_id=702, *, thread=PR, body=None):
    record = FakeTransport().read_comment(700)
    record["user"]["type"] = "User"
    record["id"] = comment_id
    if body is not None:
        record["body"] = body
    record["created_at"] = record["updated_at"] = "2026-12-09T16:01:00Z"
    record["issue_url"] = f"https://api.github.com/repos/{REPO}/issues/{thread}"
    kind = "pull" if thread == PR else "issues"
    record["html_url"] = f"https://github.com/{REPO}/{kind}/{thread}#issuecomment-{comment_id}"
    return record


@pytest.mark.parametrize("injection", ["none", "identical-repost", "blocked", "other-pr"])
def test_newer_request_after_gate_snapshot_cannot_escape_receipt(monkeypatch, injection):
    reader = FakeReader([], _population())
    monkeypatch.setattr(gate.gate, "recheck_mutation_boundary", _REAL_RECHECK)

    def gate_then_inject(**_kwargs):
        # The gate snapshot admitted request 700; a newer owner request
        # lands after it, before the receipt is issued.
        if injection == "identical-repost":
            reader.populations[PR].append(_newer_request())
        elif injection == "blocked":
            reader.populations[PR].append(_newer_request())
            blocked = deepcopy(reader.populations[PR][1])
            blocked["id"] = 901
            blocked["body"] = bridge.serialize_ckr6_result_comment(
                _result(issue_number=PR, status="insufficient",
                        substantial_hypothesis_admissible=False,
                        selected_lesson_ids=[], selected_lessons=[]),
                request_comment_id=702)
            blocked["created_at"] = blocked["updated_at"] = "2026-12-09T16:01:30Z"
            blocked["html_url"] = f"https://github.com/{REPO}/pull/{PR}#issuecomment-901"
            reader.populations[PR].append(blocked)
        elif injection == "other-pr":
            body = COMMAND_PREFIX + (
                '{"issue_number":2425,"operation":"issue-start",'
                '"repository":"Blummer92/agent-os",'
                f'"task_reference":"PR #9999 {HEAD}"}}')
            reader.populations[ISSUE].append(
                _newer_request(703, thread=ISSUE, body=body))
        return decision()

    monkeypatch.setattr(gate.gate, "run_gate", gate_then_inject)
    result = gate.prewrite_decision(event(), transport=FakeTransport(), reader=reader)
    assert reader.population_reads == [ISSUE, PR]  # final population read is last
    if injection in ("none", "other-pr"):
        assert result["admitted"] is True
        assert result["request_comment_id"] == 700
    else:
        assert result["admitted"] is False
        assert result["reason"] == "prewrite-ckr6-changed"
        assert result["write_authorized"] is False


def test_final_population_read_unavailable_fails_closed(monkeypatch):
    reader = FakeReader([], _population())
    monkeypatch.setattr(gate.gate, "recheck_mutation_boundary", _REAL_RECHECK)
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())

    def unavailable(repository, number):
        raise OSError("unavailable")

    reader.read_issue_comments = unavailable
    result = gate.prewrite_decision(event(), transport=FakeTransport(), reader=reader)
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-source-unavailable"
    assert result["write_authorized"] is False


def test_issue_thread_request_retains_its_parent_issue_binding(monkeypatch):
    """The issue-thread route must not accidentally use the PR as its thread."""
    transport = FakeTransport()
    selector = event()
    request = transport.read_comment(700)
    request["issue_url"] = f"https://api.github.com/repos/{REPO}/issues/{ISSUE}"
    request["html_url"] = f"https://github.com/{REPO}/issues/{ISSUE}#issuecomment-700"
    request["body"] = request["body"].replace(
        f'"issue_number":{PR}', f'"issue_number":{ISSUE}'
    )
    selector["comment"]["body"] = (
        selector["comment"]["body"].split(" task=")[0]
        + " task=" + hashlib.sha256(request["body"].encode("utf-8")).hexdigest()
    )

    def read_comment(identifier):
        if identifier == 701:
            return deepcopy(selector["comment"])
        if identifier == 700:
            return deepcopy(request)
        raise AssertionError("unexpected comment")

    transport.read_comment = read_comment
    observed = []

    def producer(_transport, _reader, **kwargs):
        assert kwargs["thread"] == ISSUE
        assert kwargs["kind"] == "issue"
        assert kwargs["request_id"] == 700
        assert kwargs["request_body"] == request["body"]
        observed.append("producer")
        return 900

    monkeypatch.setattr(gate, "verify_producer", producer)
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(
        selector, transport=transport, reader=FakeReader([])
    )
    assert result["admitted"] is True
    assert result["linked_issue_number"] == ISSUE
    assert observed == ["producer"]


def test_final_pr_branch_drift_has_exact_refusal_reason(monkeypatch):
    changed = pull()
    changed["head"]["ref"] = "agent/changed"
    transport = FakeTransport([pull(), changed])
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(
        event(), transport=transport, reader=FakeReader([])
    )
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-pr-changed"
    assert result["merge_authorized"] is False


def test_final_request_timestamp_drift_has_exact_refusal_reason(monkeypatch):
    transport = FakeTransport()
    original_read = transport.read_comment
    request_reads = 0

    def changing_read(identifier):
        nonlocal request_reads
        record = original_read(identifier)
        if identifier == 700:
            request_reads += 1
            if request_reads == 2:
                record["created_at"] = "2026-12-09T15:59:01Z"
                record["updated_at"] = record["created_at"]
        return record

    transport.read_comment = changing_read
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(
        event(), transport=transport, reader=FakeReader([])
    )
    assert request_reads == 2
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-request-changed"


def test_comment_readback_failure_has_exact_refusal_reason():
    transport = FakeTransport()
    original_read = transport.read_comment

    def changed_read(identifier):
        fresh = original_read(identifier)
        if identifier == 701:
            fresh["body"] = "different-selector"
        return fresh

    transport.read_comment = changed_read
    result = gate.prewrite_decision(
        event(), transport=transport, reader=FakeReader([])
    )
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-comment-readback-mismatch"


@pytest.mark.parametrize("name,value", [
    ("GITHUB_REPOSITORY", "other/repo"),
    ("GITHUB_EVENT_NAME", "push"),
    ("GITHUB_REF", "refs/heads/feature"),
])
def test_main_rejects_each_untrusted_environment_without_reading(monkeypatch, capsys, name, value):
    import json
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(gate, "prewrite_decision", lambda *_a, **_kw: pytest.fail("unauthorized entry"))
    assert gate.main() == 1
    assert capsys.readouterr().out == json.dumps({
        "admitted": False, "reason": "prewrite-event-not-trusted"
    }) + "\n"


@pytest.mark.parametrize("payload", [b"{", b"not json"])
def test_main_invalid_event_fails_closed_with_refusal_receipt(monkeypatch, tmp_path, capsys, payload):
    import json
    path = tmp_path / "invalid-event.json"
    path.write_bytes(payload)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(path))
    assert gate.main() == 1
    assert json.loads(capsys.readouterr().out) == {
        "admitted": False, "reason": "prewrite-source-unavailable"
    }


def test_main_successfully_passes_event_and_exact_transport_dependencies(monkeypatch, tmp_path, capsys):
    import json
    selected = event()
    path = tmp_path / "event.json"
    path.write_text(json.dumps(selected))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(path))
    token, http, transport, reader, provider = (object() for _ in range(5))
    observed = []

    def make_http(**kwargs):
        assert kwargs == {"timeout": 15, "max_response_bytes": 4 * 1024 * 1024}
        observed.append("http")
        return http

    def make_transport(client, **kwargs):
        assert client is http
        assert kwargs == {"repository": REPO, "token_source": token}
        observed.append("transport")
        return transport

    def make_reader(**kwargs):
        assert kwargs == {"token_provider": provider}
        observed.append("reader")
        return reader

    def prewrite(actual_event, *, transport: object, reader: object):
        assert actual_event == selected
        assert transport is transport_value
        assert reader is reader_value
        observed.append("prewrite")
        return {"admitted": True, "reason": "prewrite-ckr6-admitted"}

    transport_value, reader_value = transport, reader
    monkeypatch.setattr(gate, "UrllibHttpClient", make_http)
    monkeypatch.setattr(gate, "GitHubRestTransport", make_transport)
    monkeypatch.setattr(gate, "env_token_source", lambda: token)
    monkeypatch.setattr(gate.gate, "_EnvTokenProvider", lambda: provider)
    monkeypatch.setattr(gate.gate, "PaginatedIssueCommentReader", make_reader)
    monkeypatch.setattr(gate, "prewrite_decision", prewrite)
    assert gate.main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "admitted": True, "reason": "prewrite-ckr6-admitted"
    }
    assert observed == ["http", "transport", "reader", "prewrite"]


def test_head_changes_inside_gate_before_receipt(monkeypatch):
    transport = FakeTransport()

    def move(**kwargs):
        transport.records[:] = [pull(head=OTHER)]
        return decision()

    monkeypatch.setattr(gate.gate, "run_gate", move)
    result = gate.prewrite_decision(event(), transport=transport, reader=FakeReader([]))
    assert result["reason"] == "prewrite-head-not-current"
    assert result["admitted"] is result["write_authorized"] is False


def test_selector_created_at_reaches_both_request_scope_checks(monkeypatch):
    """Both _request_scope checks receive the selector's exact created_at,
    and _request_scope validates it against the request time (below)."""
    selector = event()
    observed = []
    original_scope = gate._request_scope

    def recording_scope(transport, **kwargs):
        observed.append(kwargs["selector_at"])
        return original_scope(transport, **kwargs)

    monkeypatch.setattr(gate, "_request_scope", recording_scope)
    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(
        selector, transport=FakeTransport(), reader=FakeReader([]))
    assert result["admitted"] is True
    assert observed == [selector["comment"]["created_at"]] * 2
    assert observed == ["2026-12-09T16:00:00Z", "2026-12-09T16:00:00Z"]


@pytest.mark.parametrize("selector_at,reason", [
    ("2026-12-09T15:58:59Z", "prewrite-selector-stale"),   # before request
    ("2026-12-10T15:59:01Z", "prewrite-selector-stale"),   # > MAX_AGE after
    ("not-a-time", "prewrite-selector-invalid"),
    ("2026-12-09T16:00:00", "prewrite-selector-invalid"),  # no timezone
])
def test_selector_timestamp_is_bound_to_request(monkeypatch, selector_at, reason):
    """The selector time is validated, not merely passed: a backdated,
    stale or unparseable selector fails closed before admission."""
    selector = event()
    selector["comment"]["created_at"] = selector_at
    selector["comment"]["updated_at"] = selector_at

    class Transport(FakeTransport):
        def read_comment(self, comment_id):
            if comment_id == 701:
                return deepcopy(selector["comment"])
            return super().read_comment(comment_id)

    monkeypatch.setattr(gate.gate, "run_gate",
                        lambda **_: pytest.fail("CKR6 must not run"))
    result = gate.prewrite_decision(
        selector, transport=Transport(), reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["reason"] == reason


def test_selector_at_exact_max_age_boundary_admits(monkeypatch):
    selector = event()
    selector["comment"]["created_at"] = "2026-12-10T15:59:00Z"
    selector["comment"]["updated_at"] = "2026-12-10T15:59:00Z"

    class Transport(FakeTransport):
        def read_comment(self, comment_id):
            if comment_id == 701:
                return deepcopy(selector["comment"])
            return super().read_comment(comment_id)

    monkeypatch.setattr(gate.gate, "run_gate", lambda **_: decision())
    result = gate.prewrite_decision(
        selector, transport=Transport(), reader=FakeReader([]))
    assert result["admitted"] is True


# ---------------------------------------------------------------------------
# Lane C: exact PR/head binding, one field flipped at a time. Each case is
# otherwise canonical, so dropping that one conjunct admits and is killed.

@pytest.mark.parametrize("change,reason", [
    (lambda p: p.update(state="closed"), "prewrite-pr-unavailable"),
    (lambda p: p.update(state="merged"), "prewrite-pr-unavailable"),
    (lambda p: p.update(number=PR + 1), "prewrite-pr-unavailable"),
    (lambda p: p.update(draft=1), "prewrite-pr-unavailable"),
    (lambda p: p["head"].update(repo={"full_name": "fork/agent-os"}),
     "prewrite-cross-repository"),
    (lambda p: p["base"].update(repo={"full_name": "fork/agent-os"}),
     "prewrite-cross-repository"),
    (lambda p: p["head"].update(ref=""), "prewrite-head-not-current"),
    (lambda p: p["head"].update(ref="   "), "prewrite-head-not-current"),
    (lambda p: p["head"].update(ref=" agent/approved"),
     "prewrite-head-not-current"),
    (lambda p: p["head"].update(ref="agent/approved "),
     "prewrite-head-not-current"),
    (lambda p: p["head"].update(ref=None), "prewrite-head-not-current"),
    (lambda p: p["head"].update(sha=HEAD.upper()),
     "prewrite-head-not-current"),
    (lambda p: p.update(body=f"Part of #{PR}"),
     "prewrite-linked-issue-invalid"),   # linked issue == the PR itself
])
def test_single_field_pr_binding_refusal(monkeypatch, change, reason):
    altered = pull()
    change(altered)
    monkeypatch.setattr(gate.gate, "run_gate",
                        lambda **_: pytest.fail("CKR6 must not run"))
    result = gate.prewrite_decision(
        event(), transport=FakeTransport([altered]), reader=FakeReader([]))
    assert result["admitted"] is False
    assert result["reason"] == reason
    assert result["write_authorized"] is False


def _request_scope_decision(monkeypatch, *, task_reference=None,
                            issue_number=PR, thread=PR):
    """Canonical selector whose digest binds the altered request body."""
    reference = task_reference or f"PR #{PR} {HEAD}"
    body = COMMAND_PREFIX + (
        '{"issue_number":%d,"operation":"issue-start",'
        '"repository":"Blummer92/agent-os","task_reference":"%s"}'
        % (issue_number, reference))
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    selector = event(body=f"/agent-os begin-coding {HEAD} issue={ISSUE} "
                          f"request=700 task={digest}")
    transport = FakeTransport()

    def read_comment(comment_id):
        if comment_id == 701:
            return deepcopy(selector["comment"])
        record = deepcopy(selector["comment"])
        kind = "pull" if thread == PR else "issues"
        record.update(
            id=700, body=body,
            issue_url=f"https://api.github.com/repos/{REPO}/issues/{thread}",
            html_url=f"https://github.com/{REPO}/{kind}/{thread}"
                     "#issuecomment-700",
            created_at="2026-12-09T15:59:00Z",
            updated_at="2026-12-09T15:59:00Z")
        return record

    transport.read_comment = read_comment
    monkeypatch.setattr(gate.gate, "run_gate",
                        lambda **_: pytest.fail("CKR6 must not run"))
    return gate.prewrite_decision(selector, transport=transport,
                                  reader=FakeReader([]))


@pytest.mark.parametrize("reference", [
    f"PR #{PR} {HEAD} {OTHER}",          # two heads
    f"PR #{PR} PR #{PR + 1} {HEAD}",     # two target PRs
    f"PR #{PR + 1} {HEAD}",              # wrong target PR only
    f"{HEAD}",                           # head only, no PR
    f"PR #{PR}",                         # PR only, no head
])
def test_request_scope_reference_must_bind_exactly_one_pr_and_head(
        monkeypatch, reference):
    result = _request_scope_decision(monkeypatch, task_reference=reference)
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-task-mismatch"


def test_request_envelope_issue_must_equal_its_thread(monkeypatch):
    result = _request_scope_decision(monkeypatch, issue_number=ISSUE)
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-task-mismatch"


def test_request_on_a_third_thread_is_untrusted(monkeypatch):
    result = _request_scope_decision(monkeypatch, thread=9999)
    assert result["admitted"] is False
    assert result["reason"] == "prewrite-request-untrusted"



_REPAIR_ATTEMPT = "ci-1234-attempt-2"


@pytest.mark.parametrize("request_attempt,expected", [
    (_REPAIR_ATTEMPT, True), ("ci-1234-attempt-1", False),
])
def test_owner_repair_selects_only_the_matching_failed_repair_result(
        monkeypatch, request_attempt, expected):
    original = FakeTransport().read_comment(700)
    original["body"] = COMMAND_PREFIX + json.dumps({
        "issue_number": PR, "repository": REPO, "operation": "failed-repair",
        "task_reference": f"PR #{PR} {HEAD}", "attempt_id": request_attempt,
        "failed_hypothesis": "Validation passes",
        "result_summary": "Unit tests failed",
        "repair_context": "failed-pr-repair",
    })
    digest = hashlib.sha256(original["body"].encode()).hexdigest()
    selected = event(body=f"/agent-os begin-coding {HEAD} issue={ISSUE} "
                          f"request=700 task={digest} repair={_REPAIR_ATTEMPT}")

    class Transport(FakeTransport):
        def read_comment(self, number):
            return deepcopy(original if number == 700 else selected["comment"])

    observed = []
    def prove(*_args, **kwargs):
        observed.append(kwargs)
        return 900
    monkeypatch.setattr(gate, "verify_producer", prove)
    monkeypatch.setattr(gate.gate, "run_gate",
                        lambda **_: decision(operation="failed-repair"))
    monkeypatch.setattr(gate, "confirmed_hosted_failure",
                        lambda *_: SimpleNamespace(attempt_id=_REPAIR_ATTEMPT, head_sha=HEAD))
    outcome = gate.prewrite_decision(selected, transport=Transport(), reader=FakeReader([]))
    assert outcome["admitted"] is expected
    if expected:
        assert outcome["producer_result_comment_id"] == 900
        assert observed[0]["expected_operation"] == "failed-repair"
        assert observed[0]["expected_attempt_id"] == _REPAIR_ATTEMPT
    else:
        assert observed == []


@pytest.mark.parametrize("first_state", ["failure", "pending", "success"])
def test_hosted_dispatch_is_bound_to_current_exact_head_terminal_status(first_state):
    from agent_os_execution_service.ckr6_production.ci_failure_source import TrustedCIFailureSource
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata

    status = {
        "context": "agent-os/authoritative-aggregate", "state": "failure",
        "target_url": f"https://github.com/{REPO}/actions/runs/1234/attempts/2",
        "creator": {"login": "github-actions[bot]", "id": 41898282},
    }

    class Transport(FakeTransport):
        def read_pull(self, number):
            current = super().read_pull(number)
            current["base"]["sha"] = OTHER
            return current

        def read_json(self, path, params):
            assert path.endswith(f"/{HEAD}/statuses")
            return [dict(status, state=first_state), status]

        def read_workflow_run(self, number):
            assert number == "1234"
            return {
                "id": 1234, "run_attempt": 2, "event": "workflow_dispatch",
                "head_sha": OTHER, "head_branch": "main",
                "display_title": f"agent-os-hosted-validation:{PR}:{HEAD}",
                "path": ".github/workflows/agent-os-validation.yml",
                "status": "completed", "conclusion": "failure", "pull_requests": [],
            }

        def list_run_jobs(self, number, *, attempt):
            assert (number, attempt) == ("1234", 2)
            return [{"name": "Run frontend checks", "conclusion": "failure", "run_attempt": 2}]

    source = TrustedCIFailureSource(Transport())
    metadata = TrustedTaskMetadata(
        task_id="hosted-pr-4281", repository=REPO, linked_issue_numbers=(ISSUE,),
        task_reference="Confirmed hosted CI repair", pr_number=PR, head_sha=HEAD)
    failure = source.read_hosted_failure(metadata, PR, _REPAIR_ATTEMPT)
    if first_state == "failure":
        assert failure is not None
        assert (failure.attempt_id, failure.head_sha) == (_REPAIR_ATTEMPT, HEAD)
    else:
        assert failure is None
