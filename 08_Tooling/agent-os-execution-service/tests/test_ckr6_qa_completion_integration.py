"""Protected QA reader to completed-task learning; no external writes."""
import pytest

from agent_os_execution_service.ckr6_production.autonomous_aggregate import AggregateReceipt
from agent_os_execution_service.ckr6_production.assignment_completion import AssignmentCompletion
from test_ckr6_assignment_completion import ASSIGNMENT, B, CLAIM, ISSUE, PR, REPO, ctx  # noqa: F401 (pytest fixture)
from test_ckr6_learning_lifecycle import existing_from, staged
from test_ckr6_qa_producer import JOB, RUN, WORKFLOW, attest, reader, store, world  # noqa: F401 (pytest fixture)
from test_ckr6_trusted_host import _learning_outcome, build, meta


@pytest.mark.parametrize("condition", ["valid", "missing", "moved-head", "wrong-job", "revoked", "not-reusable", "wrong-workflow", "wrong-attempt", "wrong-issue", "duplicate", "refine", "catalogue-incomplete"])
def test_canonical_qa_store_drives_post_work_intake(ctx, store, tmp_path, condition):
    state = world()
    task = CLAIM["assignment_id"]
    assert task != CLAIM["task_id"]
    ref = f"https://github.com/{REPO}/pull/{PR}/commits/{B}"
    candidate = {**_learning_outcome().candidate, "evidence_refs": [ref]}
    if condition == "not-reusable":
        candidate["reusable_rule_proven"] = False
    state["head"] = state["run"]["head_sha"] = state["job"]["head_sha"] = B
    identity = dict(assignment_id=task, repository=REPO, issue_number=ISSUE,
                    pr_number=PR, head_sha=B)
    state["authorized"] = identity.copy()
    state["linked_issue"] = ISSUE
    state["assessment"].update(identity, finding_candidate=candidate)
    if condition != "missing":
        result = attest(store, state, task_id=task, pr_number=PR, head_sha=B)
        assert result.state == "qa-attested"
    if condition == "moved-head":
        state["head"] = "9" * 40
        ctx.transport.head = state["head"]
    if condition == "wrong-job":
        state["job"]["name"] = "Other job"
    if condition == "revoked":
        state["authorized"] = None
    if condition == "wrong-workflow":
        state["run"]["workflow_id"] = WORKFLOW + 1
    if condition == "wrong-attempt":
        state["run"]["run_attempt"] += 1
    if condition == "wrong-issue":
        state["linked_issue"] = ISSUE + 1
    proof = AggregateReceipt(
        REPO, PR, B, str(RUN), "d" * 64, "not-needed", "approval", ISSUE, "e" * 64)
    service, sim, _ = build(tmp_path)
    # Use one authenticated reader for the protected completion and CKR5,
    # so neither can substitute a worker verdict or bypass re-verification.
    read_qa = reader(store, state)
    def catalogue():
        if condition == "catalogue-incomplete":
            return [], False
        if condition in ("duplicate", "refine"):
            outcome = read_qa(task)
            return [existing_from(outcome, **({"canonical_github_refs": [
                f"https://github.com/{REPO}/pull/1"]} if condition == "refine" else {}))], True
        return [], True

    host = service.host(
        read_verified_learning_outcome=read_qa,
        read_verified_learning_head=lambda *_: proof,
        read_existing_lessons=catalogue,
    )
    completion = AssignmentCompletion(
        scheduler_repository=object(), scheduler_claim=dict(CLAIM),
        task_metadata=meta(task_id=CLAIM["task_id"], issues=(ISSUE,)),
        trusted_coder_host=host, read_verified_qa=read_qa, transport=ctx.transport,
        audit_log=ctx.completion._audit,
    )
    result = completion.after_coding(ASSIGNMENT, proof)
    assert sim.posts == 0
    if condition not in ("valid", "not-reusable", "duplicate", "refine", "catalogue-incomplete"):
        assert result.state == "qa-pending"
        assert staged(service) == []
        return
    assert result.state == "awaiting-governed-merge"
    (record,) = staged(service)
    assert record["assignment_id"] == task and record["head_sha"] == B
    assert record["knowledge_gap"]["receipt_digest"] == proof.receipt_digest
    assert record["publication_authorized"] is False and record["activation_authorized"] is False
    if condition == "not-reusable":
        assert record["outcome"]["lesson_proposal"] is None
    elif condition == "valid":
        assert record["outcome"]["lesson_proposal"]["operation"] == "create"
    else:
        from agent_os_execution_service.ckr6_production.learning import (
            HOLD, LINK_EXISTING_LESSON, REVISE_EXISTING_LESSON,
        )
        assert record["decision"]["label"] == {
            "duplicate": LINK_EXISTING_LESSON, "refine": REVISE_EXISTING_LESSON,
            "catalogue-incomplete": HOLD,
        }[condition]
    restarted_host = service.host(
        read_verified_learning_outcome=reader(store, state),
        read_verified_learning_head=lambda *_: proof,
        read_existing_lessons=catalogue,
    )
    resumed = AssignmentCompletion(
        scheduler_repository=object(), scheduler_claim=dict(CLAIM),
        task_metadata=meta(task_id=CLAIM["task_id"], issues=(ISSUE,)),
        trusted_coder_host=restarted_host, read_verified_qa=reader(store, state),
        transport=ctx.transport, audit_log=ctx.completion._audit,
    )
    assert resumed.after_coding(ASSIGNMENT, proof).reason == "learning-event-already-staged"
    assert staged(service) == [record]


def test_second_authorized_head_preserves_first_and_reads_current(store, tmp_path):
    from agent_os_execution_service.ckr6_production.qa_producer import ProtectedQARecordStore
    state = world(verdict="fail")
    assert attest(store, state).state == "qa-attested"
    head = "f" * 40
    state["head"] = state["run"]["head_sha"] = state["job"]["head_sha"] = head
    state["authorized"]["head_sha"] = state["assessment"]["head_sha"] = head
    state["assessment"]["verdict"] = "pass"
    state["assessment"]["finding_candidate"]["evidence_refs"] = [
        f"https://github.com/{state['authorized']['repository']}/pull/{state['authorized']['pr_number']}/commits/{head}"]
    state["run"]["id"] = state["job"]["run_id"] = state["assessment"]["qa_run_id"] = RUN + 1
    state["job"]["id"] = state["assessment"]["qa_job_id"] = JOB + 1
    # Control: identical second-head data can be signed and independently
    # consumed when the earlier record is not present.
    fresh = ProtectedQARecordStore(tmp_path / "state" / "second-head-control.db")
    fresh.bootstrap()
    args = dict(head_sha=head, qa_run_id=RUN + 1, qa_job_id=JOB + 1)
    assert attest(fresh, state, **args).state == "qa-attested"
    assert reader(fresh, state)(state["authorized"]["assignment_id"]).qa_verdict == "pass"
    assert attest(store, state, **args).state == "qa-attested"
    assert attest(store, state, **args).state == "qa-already-attested"
    task = state["authorized"]["assignment_id"]
    assert store.get(task, "a" * 40)["payload"]["verdict"] == "fail"
    assert reader(store, state)(task).qa_verdict == "pass"
    state["authorized"]["head_sha"] = "a" * 40
    assert reader(store, state)(task) is None
