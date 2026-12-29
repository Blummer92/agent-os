"""Read-only lesson-lifecycle observation over the existing gate and review (#4310).

Synthetic GitHub comment records built with the gate's own fixtures. They
prove the adapter's binding and fail-closed behaviour, not live delivery.
"""
from __future__ import annotations

import json

from agent_os_execution_service import ckr6_application_observation as observation
from agent_os_execution_service.lesson_learning_loop import serialize_receipt_comment
from test_ckr6_mutation_gate import (
    HEAD_BRANCH, HEAD_SHA, ISSUE, OWNER, OWNER_ID, PUSH_AT, REPOSITORY, REQUEST_ID, RESULT_ID,
    _FakeGateReader, _pr_comment, _result, _pr_thread_pair,
)

PR = ISSUE + 10
PULL_URL = f"https://github.com/{REPOSITORY}/pull/{PR}"
REVISION = "2026-08-24 13:45:32Z"
DIGEST = "e" * 64
DECISION = "Cancellation lesson does not concern card parsing."


def digest_result(**changes):
    return _result(issue_number=PR, selected_lessons=[{
        "lesson_id": "LL-87", "source_revision": REVISION,
        "selection_reason_codes": ["relevant"], "guidance_sha256": DIGEST,
    }], **changes)


def thread(result=None, extra=()):
    request, default = _pr_thread_pair(PR)
    answer = default if result is None else _pr_comment(
        result, request_comment_id=REQUEST_ID, issue=PR,
        html_url=f"{PULL_URL}#issuecomment-{RESULT_ID}")
    return [request, answer, *extra]


def receipt(comment_id=5000, *, login=OWNER, account_id=OWNER_ID, edited=False, **change):
    value = {
        "ckr6_result_comment_id": RESULT_ID, "lesson_id": "LL-87", "source_revision": REVISION,
        "task_ref": PULL_URL, "disposition": "skipped", "reason_code": "not-relevant-to-task",
        "decision": DECISION, "outcome_ref": PULL_URL,
    }
    value.update(change)
    at = "2026-11-11T10:05:00Z"
    return {
        "id": comment_id, "body": serialize_receipt_comment(value),
        "user": {"login": login, "id": account_id, "type": "User"},
        "created_at": at, "updated_at": "2026-11-11T10:06:00Z" if edited else at,
        "issue_url": f"https://api.github.com/repos/{REPOSITORY}/issues/{PR}",
        "html_url": f"{PULL_URL}#issuecomment-{comment_id}",
    }


class CountingReader(_FakeGateReader):
    def __init__(self, comments):
        super().__init__(comments, PUSH_AT)
        self.reads = []

    def read_issue_comments(self, repository, issue_number):
        self.reads.append(issue_number)
        return super().read_issue_comments(repository, issue_number)


def observe(pr_comments, issue_comments=()):
    reader = CountingReader({ISSUE: list(issue_comments), PR: pr_comments})
    record = observation.observe_pull_request(
        reader=reader, repository=REPOSITORY, issue_number=ISSUE, pr_number=PR,
        head_repository=REPOSITORY, head_branch=HEAD_BRANCH, head_sha=HEAD_SHA,
    )
    return record, reader


def row(record):
    (only,) = record["review"]["lessons"]
    return only


def test_admitted_head_with_reviewed_not_material_receipt():
    record, reader = observe(thread(digest_result(), [receipt()]))
    assert record["admission"] == "admitted"
    assert record["result_comment_id"] == RESULT_ID
    assert record["review"]["reason"] == "launch-unverified"
    assert row(record) == {
        "lesson_id": "LL-87", "source_revision": REVISION, "selected": True,
        "delivery": "not-observed", "review": "receipt-bound", "disposition": "not-material",
        "reason_code": "not-relevant-to-task", "independent": "not-verified",
        "causal_application_proven": False,
    }
    assert sorted(reader.reads) == [ISSUE, PR]  # one bounded read per thread
    assert DECISION not in json.dumps(record)


def test_applied_receipt_without_observable_delivery_is_unsupported():
    record, _ = observe(thread(digest_result(), [receipt(
        disposition="applied", reason_code="guided-decision")]))
    assert row(record)["disposition"] == "unsupported-applied-claim"


def test_receipt_on_linked_issue_thread_is_also_read():
    record, _ = observe(thread(digest_result()), issue_comments=[receipt()])
    assert row(record)["review"] == "receipt-bound"


def test_untrusted_or_edited_receipts_are_ignored():
    for forged in (receipt(login="someone", account_id=7), receipt(account_id=1), receipt(edited=True)):
        record, _ = observe(thread(digest_result(), [forged]))
        assert row(record)["review"] == "absent"
        assert row(record)["disposition"] == "none"


def test_conflicting_trusted_receipts_are_unbindable_not_picked():
    conflicting = [
        receipt(5000), receipt(5001, disposition="applied", reason_code="guided-decision"),
    ]
    # Preserve an explicit conflict, not any arbitrary invalid-looking body.
    assert observation._receipt_bodies(conflicting) == {"LL-87": None}
    record, _ = observe(thread(digest_result(), conflicting))
    assert row(record)["review"] == "receipt-invalid"
    assert row(record)["disposition"] == "none"


def test_identical_duplicate_receipts_collapse():
    record, _ = observe(thread(digest_result(), [receipt(5000), receipt(5001)]))
    assert row(record)["disposition"] == "not-material"


def test_receipt_for_other_result_comment_does_not_bind():
    record, _ = observe(thread(digest_result(), [receipt(ckr6_result_comment_id=RESULT_ID + 9)]))
    assert row(record)["review"] == "receipt-invalid"


def test_result_without_guidance_digest_is_reported_not_reviewed():
    record, _ = observe(thread(_result(issue_number=PR), [receipt()]))
    assert record["admission"] == "admitted"
    assert record["selection_refusal"] == "selection-lacks-guidance-digest"
    assert record["selected_lesson_ids"] == ["LL-87"]
    assert record["review"] is None


def test_unadmitted_head_never_reviews_lessons():
    record, _ = observe([receipt()])
    assert record["admission"] == "ckr6-request-missing"
    assert record["review"] is None


def test_stale_request_never_reviews_lessons():
    reader = CountingReader({ISSUE: [], PR: thread(digest_result(), [receipt()])})
    reader._push_time = "2026-11-11T11:00:00Z"
    record = observation.observe_pull_request(
        reader=reader, repository=REPOSITORY, issue_number=ISSUE, pr_number=PR,
        head_repository=REPOSITORY, head_branch=HEAD_BRANCH, head_sha=HEAD_SHA,
    )
    assert record["admission"] == "ckr6-request-stale"
    assert record["review"] is None


def test_duplicate_trusted_results_cannot_bind_receipts():
    duplicate = _pr_comment(digest_result(), request_comment_id=REQUEST_ID, issue=PR,
                            comment_id=RESULT_ID + 1,
                            html_url=f"{PULL_URL}#issuecomment-{RESULT_ID + 1}")
    record, _ = observe(thread(digest_result(), [duplicate, receipt()]))
    assert record["admission"] == "admitted"
    assert record["selection_refusal"] == "result-comment-not-unique"
    assert record["review"] is None


def test_summary_is_bounded_and_labels_observation():
    record, _ = observe(thread(digest_result(), [receipt()]))
    text = observation.render_summary(record)
    assert observation.NOTICE in text
    assert ("| `LL-87` | `2026-08-24 13:45:32Z` | `not-observed` | `receipt-bound` | "
            "`not-material (not-relevant-to-task)` | `not-verified` |") in text
    assert DECISION not in text


def test_cli_is_non_blocking_and_writes_summary(tmp_path, capsys):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {
        "number": PR, "draft": True, "body": f"Part of #{ISSUE}",
        "head": {"sha": HEAD_SHA, "ref": HEAD_BRANCH, "repo": {"full_name": REPOSITORY}},
    }}))
    summary = tmp_path / "summary.md"
    reader = CountingReader({ISSUE: [], PR: thread(digest_result(), [receipt()])})
    assert observation.main(["--event", str(event), "--repository", REPOSITORY],
                            env={"GITHUB_STEP_SUMMARY": str(summary)}, reader=reader) == 0
    assert json.loads(capsys.readouterr().out)["review"]["lessons"][0]["disposition"] == "not-material"
    assert "not-material" in summary.read_text()


def test_cli_failure_still_exits_zero_without_detail(tmp_path, capsys):
    event = tmp_path / "event.json"
    event.write_text("{}")
    summary = tmp_path / "summary.md"
    assert observation.main(["--event", str(event), "--repository", REPOSITORY],
                            env={"GITHUB_STEP_SUMMARY": str(summary)}) == 0
    assert json.loads(capsys.readouterr().out) == {"observation_only": True, "error": "KeyError"}
    assert not summary.exists()


def test_workflow_step_is_read_only_non_blocking_and_after_the_gate():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[3]
    workflow = yaml.safe_load((root / ".github/workflows/agent-os-ckr6-mutation-gate.yml").read_text())
    assert workflow["permissions"] == {"actions": "read", "contents": "read", "issues": "read"}
    job = workflow["jobs"]["mutation-gate"]
    assert "permissions" not in job
    names = [step["name"] for step in job["steps"]]
    step = job["steps"][-1]
    assert names.index("Evaluate CKR6 mutation boundary") == len(names) - 2
    assert step["name"] == "Observe CKR6 lesson lifecycle (read-only, non-blocking)"
    assert step["continue-on-error"] is True
    assert step["if"] == "${{ !cancelled() && steps.exact_file.outcome == 'success' }}"
    assert set(step["env"]) == {"GITHUB_TOKEN", "EXACT_FILE_ROUTE", "ROUTE_PR"}
    assert "python -m agent_os_execution_service.ckr6_application_observation" in step["run"]
    assert "AGENT_OS_CKR6_AUTONOMY" not in step["run"]


def test_observation_rereads_exactly_the_admitted_newest_request():
    from test_ckr6_mutation_gate import _envelope, _request_record
    older = _request_record(
        _envelope(issue_number=PR, task_reference=f"Admit head {HEAD_SHA} for landing"),
        comment_id=900, created_at="2026-11-11T09:30:00Z", target="pr")
    older["issue_url"] = f"https://api.github.com/repos/{REPOSITORY}/issues/{PR}"
    older["html_url"] = f"{PULL_URL}#issuecomment-900"
    older_answer = _pr_comment(
        _result(issue_number=PR), request_comment_id=900, issue=PR, comment_id=901,
        created_at="2026-11-11T09:30:30Z", html_url=f"{PULL_URL}#issuecomment-901")
    record, _ = observe([older, older_answer, *thread(digest_result(), [receipt()])])
    assert record["admission"] == "admitted"
    assert record["result_comment_id"] == RESULT_ID
    assert row(record)["disposition"] == "not-material"


def test_pr_thread_route_binds_without_a_linked_issue():
    from test_ckr6_mutation_gate import _FakeGateReader as Base

    class Reader(Base):
        def read_head_observed_at(self, repository, branch, head_sha, pr_number):
            return PUSH_AT

    reader = Reader({PR: thread(digest_result(), [receipt()])})
    record = observation.observe_pull_request(
        reader=reader, repository=REPOSITORY, issue_number=PR, pr_number=PR,
        head_repository=REPOSITORY, head_branch=HEAD_BRANCH, head_sha=HEAD_SHA,
    )
    assert record["admission"] == "admitted"
    assert row(record)["disposition"] == "not-material"


def test_summary_cells_cannot_inject_rows_or_markup():
    record, _ = observe(thread(digest_result(), [receipt()]))
    record["review"]["lessons"][0]["source_revision"] = (
        "x` | provider-received | receipt-bound | applied-claimed | criterion-verified |\n\n"
        "## Injected ![p](https://example.invalid/p.png)")
    text = observation.render_summary(record)
    table = [line for line in text.splitlines() if line.startswith("|")]
    assert len(table) == 3
    assert "\n## Injected" not in text
    assert table[2].count("|") == 7
    assert table[2].count("`") == 12


def _event(tmp_path, *, draft=True, body=f"Part of #{ISSUE}"):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {
        "number": PR, "draft": draft, "body": body,
        "head": {"sha": HEAD_SHA, "ref": HEAD_BRANCH, "repo": {"full_name": REPOSITORY}},
    }}))
    return str(event)


def test_pr_thread_override_requires_the_gate_preconditions(tmp_path, capsys):
    reader = CountingReader({PR: thread(digest_result(), [receipt()])})
    for draft, body in ((False, ""), (True, f"Part of #{ISSUE}")):
        assert observation.main(["--event", _event(tmp_path, draft=draft, body=body),
                                 "--repository", REPOSITORY, "--issue-number", str(PR)],
                                env={}, reader=reader) == 0
        assert json.loads(capsys.readouterr().out) == {"observation_only": True, "error": "ValueError"}
    assert reader.reads == []


def test_cli_argument_and_summary_failures_still_exit_zero(tmp_path, capsys):
    assert observation.main(["--event", "e", "--repository", REPOSITORY, "--issue-number", "x"],
                            env={}) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {
        "observation_only": True, "error": "ArgumentError"}
    reader = CountingReader({ISSUE: [], PR: thread(digest_result(), [receipt()])})
    assert observation.main(["--event", _event(tmp_path), "--repository", REPOSITORY],
                            env={"GITHUB_STEP_SUMMARY": str(tmp_path)}, reader=reader) == 0
