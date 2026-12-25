"""One protected intake decision, real Git commits A/B, simulated GitHub HTTP."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_github_bridge import GITHUB_REPOSITORY as REPO
from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService
from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
from agent_os_execution_service.ckr6_production.http import HttpResponse
from agent_os_execution_service.ckr6_production.task_approval import (
    ScopedTaskApproval,
    TaskApprovalBlocked,
    bind_current_task_head,
    seal_intake_approval,
)
from scripts.agent_os_execution_checkpoint.identity import canonical_json_bytes

ISSUE, PR = 4254, 4290
BODY = "## Acceptance criteria\n- [ ] Preserve both requirements.\n- [ ] Preserve exact head.\n"
KEY = bytes(range(32))
NOW = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)


@pytest.fixture
def path(tmp_path):
    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), "-c", "user.name=Fixture",
             "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgSign=false", *args],
            text=True,
        ).strip()

    git("init", "-q", "-b", "main")

    def commit(name, contents):
        (tmp_path / name).write_text(contents)
        git("add", "--", name)
        git("commit", "-qm", contents)
        return git("rev-parse", "HEAD")

    base = commit("code.py", "base")
    a = commit("code.py", "head A")
    b = commit("doc.md", "head B")
    out_of_scope = commit("unapproved.txt", "outside")
    git("checkout", "--detach", base)
    unrelated = commit("code.py", "different descendant of the same base")
    approval = ScopedTaskApproval(
        decision_id="owner-decision:1", task_id="task:1", repository=REPO,
        issue_number=ISSUE, issue_digest=hashlib.sha256(BODY.encode()).hexdigest(),
        pr_number=PR, head_ref="ckr6/fixture", base_ref="main", base_sha=base, first_head_sha=a,
        allowed_paths=("code.py", "doc.md"), approved_at="2026-12-07T14:00:00Z",
        expires_at="2026-12-07T16:00:00Z",
    )

    def pull(head):
        return {
            "id": 123, "number": PR, "state": "open", "body": f"Part of #{ISSUE}",
            "head": {"ref": "ckr6/fixture", "sha": head, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": base, "repo": {"full_name": REPO}},
            "changed_files": len(git("diff", "--name-only", base, head).splitlines()),
        }

    def compare(head):
        return {
            "status": "ahead",
            "base_commit": {"sha": base},
            "merge_base_commit": {"sha": git("merge-base", base, head)},
            "files": [
                {"filename": name, "status": "modified" if name == "code.py" else "added"}
                for name in git("diff", "--name-only", base, head).splitlines()
            ],
        }

    state = SimpleNamespace(
        head=a, pr=pull(a), compare=compare(a), issue={"number": ISSUE, "body": BODY, "state": "open"},
        record=seal_intake_approval(approval, key=KEY), reads=[], on_compare=lambda: None,
    )

    class HTTP:
        def request(self, method, url, *, headers, body=None):
            assert method == "GET" and body is None
            assert headers["Authorization"] == "Bearer fixture-token"
            prefix = f"https://api.github.com/repos/{REPO}/"
            assert url.startswith(prefix)
            route = url[len(prefix):]
            state.reads.append(route)
            if route == f"pulls/{PR}":
                result = state.pr
            elif route == f"issues/{ISSUE}":
                result = state.issue
            else:
                if route == f"compare/{a}...{state.head}?per_page=1&page=1":
                    merge_base = git("merge-base", a, state.head)
                    result = {
                        "status": "ahead" if merge_base == a else "diverged",
                        "base_commit": {"sha": a}, "merge_base_commit": {"sha": merge_base},
                    }
                else:
                    assert route == f"compare/{base}...{state.head}?per_page=1&page=1"
                    result = state.compare
                    state.on_compare()
            return HttpResponse(200, {}, json.dumps(result).encode())

    state.transport = GitHubRestTransport(HTTP(), repository=REPO, token_source=lambda: "fixture-token")

    def move(head):
        state.head = head
        state.pr = pull(head)
        state.compare = compare(head)

    def verify(*, head=None, record_reader=None, key=KEY, clock=lambda: NOW):
        return bind_current_task_head(
            state.transport,
            read_active=record_reader or (lambda _repo, _pr: state.record),
            key=key, repository=REPO, pr_number=PR, event_head=head or state.head, clock=clock,
        )

    return SimpleNamespace(
        state=state, move=move, verify=verify, approval=approval, a=a, b=b,
        out_of_scope=out_of_scope, unrelated=unrelated, base=base, key=KEY,
    )


def test_one_intake_registration_covers_a_and_b_but_a_cannot_stand_for_b(path, tmp_path):
    state = path.state
    protected_record = tmp_path / "protected-active.json"

    def publish(repo, pr, record):
        assert (repo, pr) == (REPO, PR)
        with protected_record.open("xb") as handle:
            handle.write(record)

    service = Ckr6AutonomyService(
        transport=state.transport, status_transport=object(), dispatcher=None,
        store=SimpleNamespace(publish_active=publish),
        intake=SimpleNamespace(read_intake_approval=lambda proposal: proposal),
        approval_key=KEY, receipt_key=KEY, clock=lambda: NOW, status_writer_login="status[bot]",
    )
    first = service.register(path.approval)
    path.move(path.b)

    def read_protected(repo, pr):
        assert (repo, pr) == (REPO, PR)
        return protected_record.read_bytes()

    second = path.verify(record_reader=read_protected)
    assert first.task_approval_id == second.task_approval_id
    assert first.head_sha == path.a and second.head_sha == path.b
    assert first.changed_paths == ("code.py",)
    assert second.changed_paths == ("code.py", "doc.md")
    assert tuple(c.text for c in second.criteria) == ("Preserve both requirements.", "Preserve exact head.")
    with pytest.raises(TaskApprovalBlocked, match="^ckr6-task-approval-head-stale$"):
        path.verify(head=path.a, record_reader=read_protected)
    assert state.transport.calls["post"] == 0


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        (lambda p: setattr(p.state, "record", None), "missing"),
        (lambda p: p.state.pr["head"].update(ref="unrelated"), "pr-mismatch"),
        (lambda p: p.state.pr["head"]["repo"].update(full_name="other/agent-os"), "pr-mismatch"),
        (lambda p: p.state.pr["base"].update(sha=p.a), "base-changed"),
        (lambda p: p.state.pr.update(body="Part of #4197"), "issue-link-mismatch"),
        (lambda p: p.state.issue.update(body=BODY + "- [ ] Changed.\n"), "issue-changed"),
        (lambda p: p.state.issue.update(number=4197), "issue-unavailable"),
        (lambda p: p.state.compare.update(status="diverged"), "lineage-mismatch"),
        (lambda p: p.state.compare.update(merge_base_commit={"sha": p.a}), "lineage-mismatch"),
        (lambda p: p.state.compare.update(files=[]), "change-evidence-invalid"),
        (lambda p: p.move(p.out_of_scope), "scope-exceeded"),
        (lambda p: p.move(p.unrelated), "lineage-mismatch"),
    ],
)
def test_changed_inputs_fail_closed(path, edit, reason):
    assert path.verify().head_sha == path.a
    edit(path)
    with pytest.raises(TaskApprovalBlocked, match=f"^ckr6-task-approval-{reason}$"):
        path.verify()


def test_record_forgery_and_wrong_key_refused_before_github_reads(path):
    assert path.verify().head_sha == path.a
    path.state.reads.clear()
    with pytest.raises(TaskApprovalBlocked, match="^ckr6-task-approval-unauthenticated$"):
        path.verify(key=b"!" * 32)
    record = json.loads(path.state.record)
    record["approval"]["allowed_paths"].append("unapproved.txt")
    path.state.record = canonical_json_bytes(record)
    with pytest.raises(TaskApprovalBlocked, match="^ckr6-task-approval-unauthenticated$"):
        path.verify()
    assert path.state.reads == []


def test_declared_grant_without_complete_canonical_criteria_is_not_eligible(path):
    body = BODY + "This requirement is not a checkbox.\n"
    path.state.issue["body"] = body
    path.state.record = seal_intake_approval(
        replace(path.approval, issue_digest=hashlib.sha256(body.encode()).hexdigest()), key=KEY,
    )
    with pytest.raises(TaskApprovalBlocked, match="^ckr6-task-approval-criteria-unavailable$"):
        path.verify()


def test_rename_checks_both_paths(path):
    path.state.compare["files"][0].update(status="renamed", previous_filename="outside.py")
    with pytest.raises(TaskApprovalBlocked, match="^ckr6-task-approval-scope-exceeded$"):
        path.verify()


@pytest.mark.parametrize("change", ["head", "issue", "revoke", "expire"])
def test_reread_blocks_changes_during_compare(path, change):
    assert path.verify().head_sha == path.a
    now = [NOW]

    def race():
        if change == "head":
            path.move(path.b)
        elif change == "issue":
            path.state.issue["body"] = BODY + "Edited."
        elif change == "revoke":
            path.state.record = None
        else:
            now[0] = NOW.replace(hour=16)

    path.state.on_compare = race
    reason = {"head": "head-stale", "issue": "issue-changed", "revoke": "record-changed", "expire": "expired"}
    with pytest.raises(TaskApprovalBlocked, match=f"^ckr6-task-approval-{reason[change]}$"):
        path.verify(clock=lambda: now[0])


def test_other_pr_cannot_reuse_record_even_from_protected_reader(path):
    with pytest.raises(TaskApprovalBlocked, match="^ckr6-task-approval-target-mismatch$"):
        bind_current_task_head(
            path.state.transport, read_active=lambda *_: path.state.record, key=KEY, repository=REPO,
            pr_number=PR + 1, event_head=path.a, clock=lambda: NOW,
        )
    assert path.state.reads == []


def test_unavailable_protected_source_does_not_use_cached_approval(path):
    assert path.verify().head_sha == path.a
    path.state.reads.clear()

    def unavailable(*_):
        raise OSError("private-store-details")

    with pytest.raises(TaskApprovalBlocked, match="^ckr6-task-approval-source-unavailable$"):
        path.verify(record_reader=unavailable)
    assert path.state.reads == []


# --- Sealed-record reads: every refusal has one exact reason ---------------

def _sealed_fixture():
    from agent_os_execution_service.ckr6_production import task_approval as ta
    approval = ScopedTaskApproval(
        decision_id="owner-decision:1", task_id="task:1", repository=REPO,
        issue_number=ISSUE, issue_digest="c" * 64, pr_number=PR,
        head_ref="ckr6/fixture", base_ref="main", base_sha="a" * 40,
        first_head_sha="b" * 40, allowed_paths=("a",),
        approved_at="2026-12-07T14:00:00Z", expires_at="2026-12-07T16:00:00Z",
    )
    payload = ta.approval_payload(approval)
    return ta, approval, payload


def _sealed(ta, payload, **wrapper):
    mac = ta._tag(canonical_json_bytes(payload), KEY)
    return canonical_json_bytes({"approval": payload, "mac": mac, **wrapper})


def _open_refusal(ta, record):
    with pytest.raises(TaskApprovalBlocked) as refused:
        ta._open_record(record, KEY)
    return refused.value.args


def test_sealed_record_round_trips_at_exactly_the_size_bound(monkeypatch):
    ta, approval, payload = _sealed_fixture()
    record = _sealed(ta, payload)
    assert ta._open_record(record, KEY) == approval
    monkeypatch.setattr(ta, "_MAX_RECORD", len(record))
    assert ta._open_record(record, KEY) == approval
    monkeypatch.setattr(ta, "_MAX_RECORD", len(record) - 1)
    assert _open_refusal(ta, record) == ("ckr6-task-approval-invalid",)


def test_sealed_record_refusals_have_exact_reasons():
    ta, _approval, payload = _sealed_fixture()
    record = _sealed(ta, payload)
    invalid = ("ckr6-task-approval-invalid",)
    assert _open_refusal(ta, None) == ("ckr6-task-approval-missing",)
    # Same bytes in another container, empty, oversize and unparseable.
    assert _open_refusal(ta, bytearray(record)) == invalid
    assert _open_refusal(ta, record.decode()) == invalid
    assert _open_refusal(ta, b"") == invalid
    assert _open_refusal(ta, b"{" * (ta._MAX_RECORD + 1)) == invalid
    assert _open_refusal(ta, b"{not json") == invalid
    # A wrapper that is not exactly {approval, mac} in canonical form.
    assert _open_refusal(ta, b"[]") == invalid
    assert _open_refusal(ta, _sealed(ta, payload, extra=1)) == invalid
    spaced = json.dumps(json.loads(record), indent=1).encode()
    assert spaced != record and _open_refusal(ta, spaced) == invalid
    wrapped = json.loads(record)
    assert _open_refusal(ta, canonical_json_bytes({**wrapped, "mac": "A" * 64})) == invalid
    # A correctly MACed payload that is not exactly an approval's shape.
    assert _open_refusal(ta, _sealed(ta, {**payload, "allowed_paths": "a"})) == invalid
    missing = {k: v for k, v in payload.items() if k != "allowed_paths"}
    assert _open_refusal(ta, _sealed(ta, missing)) == invalid
    assert _open_refusal(ta, _sealed(ta, {**payload, "extra": 1})) == invalid
    # Right shape, wrong key.
    forged = canonical_json_bytes({**wrapped, "mac": "0" * 64})
    assert _open_refusal(ta, forged) == ("ckr6-task-approval-unauthenticated",)


def test_approval_payload_shape_is_exact():
    ta, approval, payload = _sealed_fixture()
    assert ta.approval_from_payload(payload) == approval
    missing = {k: v for k, v in payload.items() if k != "allowed_paths"}
    for bad in (5, None, [], missing, {**payload, "allowed_paths": "a"},
                {**payload, "allowed_paths": ("a",)}, {**payload, "extra": 1}):
        with pytest.raises(TaskApprovalBlocked) as refused:
            ta.approval_from_payload(bad)
        assert refused.value.args == ("ckr6-task-approval-invalid",)
