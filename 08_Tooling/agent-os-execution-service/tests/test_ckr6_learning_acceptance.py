"""Fail-closed independent publication and reuse evidence, not live acceptance."""
from __future__ import annotations
import copy
import pytest
from agent_os_execution_service.ckr6_production.learning_acceptance import verify_published_lesson_reuse
from agent_os_execution_service.ckr_guidance_delivery import guidance_identity_sha256
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from ckr_v2_fixtures import lesson

REV="2026-11-20T10:00:00.000Z"
SHA="a"*64
LESSON="LL-5"


def witness():
    row=lesson(5, revision=REV)
    digest=guidance_digest(LESSON, REV, "Restore the patched scheduler clock in teardown.",
                           "Never leak a patched clock across tests.")
    selection={"status":"sufficient","selected_lesson_ids":[LESSON],
               "selected_lessons":[{"lesson_id":LESSON,"source_revision":REV,"guidance_sha256":digest}]}
    identity=guidance_identity_sha256([(LESSON, REV, digest)])
    receipt={"lesson_id":LESSON,"revision":REV,"page_id":row["id"],"content_digest":SHA}
    output={"guidance_delivery":{"classification":"launch-bound-provider-receipt-unverified",
              "guidance_identity_sha256":identity,"launch_context_sha256":SHA}}
    return {"receipt":receipt,"rows":[row],"selection":selection,"output":output}


def verify(state):
    return verify_published_lesson_reuse(
        event_key="ckr6-learning-v1:verified",
        read_private_publication_receipt=lambda _: copy.deepcopy(state["receipt"]),
        read_canonical_lesson=lambda _: copy.deepcopy(state["rows"]),
        read_verified_future_ckr6=lambda: copy.deepcopy(state["selection"]),
        read_future_scheduler_output=lambda: copy.deepcopy(state["output"]),
    )


def test_independent_publisher_notion_retrieval_and_scheduler_witness_is_launch_bound_only():
    result=verify(witness())
    assert result.status=="verified-launch-bound"
    assert result.lesson_id==LESSON
    assert result.reason_code=="provider-receipt-and-application-unverified"


@pytest.mark.parametrize("change,expected",[
    (lambda s:s.update(receipt=None),"publisher-receipt-unverified"),
    (lambda s:s["receipt"].update(content_digest="invalid"),"publisher-receipt-unverified"),
    (lambda s:s.update(rows=[]),"notion-current-lesson-unverified"),
    (lambda s:s["rows"][0].update(last_edited_time="2026-12-01T00:00:00.000Z"),"notion-current-lesson-unverified"),
    (lambda s:s["selection"].update(selected_lesson_ids=["LL-9"]),"acceptance-readback-unavailable"),
    (lambda s:s["selection"].update(selected_lessons=[]),"acceptance-readback-unavailable"),
    (lambda s:s["selection"].update(status="not-needed"),"future-ckr6-unverified"),
    (lambda s:s["output"].update(guidance_delivery={}),"future-launch-unverified"),
    (lambda s:s["output"]["guidance_delivery"].update(guidance_identity_sha256="b"*64),"future-launch-unverified"),
])
def test_missing_stale_or_tampered_acceptance_evidence_fails_closed(change,expected):
    state=witness()
    change(state)
    result=verify(state)
    assert result.status=="blocked" and result.reason_code==expected


def test_unavailable_independent_ports_never_infer_publication():
    state=witness()
    result=verify_published_lesson_reuse(
        event_key="ckr6-learning-v1:verified",
        read_private_publication_receipt=lambda _:state["receipt"],
        read_canonical_lesson=lambda _: (_ for _ in ()).throw(OSError("Notion unreachable")),
        read_verified_future_ckr6=lambda:state["selection"],
        read_future_scheduler_output=lambda:state["output"],
    )
    assert result.status=="blocked"
    assert result.reason_code=="acceptance-readback-unavailable"
