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
from agent_os_execution_service.ckr6_production.config import Ckr6Mode
from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
from agent_os_execution_service.ckr6_production.host import TrustedCoderHost, TrustedTaskMetadata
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


@pytest.fixture
def active_host(path):
    state = path.state
    mode = SimpleNamespace(value=Ckr6Mode.OFF)
    service = SimpleNamespace(
        transport=state.transport, clock=lambda: NOW,
        mode=SimpleNamespace(current=lambda: mode.value),
        config=SimpleNamespace(enabled=False),
        observer=SimpleNamespace(task_start=lambda **kwargs: None),
    )
    host = TrustedCoderHost(service)
    host.start_task(TrustedTaskMetadata("task:1", REPO, (ISSUE,), "Fix exact-head handling"))
    mode.value = Ckr6Mode.OBSERVE
    return host


def test_one_intake_registration_covers_a_and_b_but_a_cannot_stand_for_b(path, active_host, tmp_path):
    state = path.state
    protected_record = tmp_path / "protected-active.json"

    def publish(repo, pr, record):
        assert (repo, pr) == (REPO, PR)
        with protected_record.open("xb") as handle:
            handle.write(record)

    first = active_host.register_pr_task_approval(
        "task:1", pr_number=PR, head_sha=path.a,
        read_intake_approval=lambda _: path.approval, publish_active=publish, key=KEY,
    )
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


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (lambda _: None, "missing"),
        (lambda original: replace(original, task_id="another:task"), "intake-mismatch"),
    ],
)
def test_registered_session_is_not_itself_approval(path, active_host, source, reason):
    with pytest.raises(TaskApprovalBlocked, match=f"^ckr6-task-approval-{reason}$"):
        active_host.register_pr_task_approval(
            "task:1", pr_number=PR, head_sha=path.a,
            read_intake_approval=lambda _: source(path.approval), key=KEY,
            publish_active=lambda *_: pytest.fail("No record may be published"),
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
