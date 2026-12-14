"""v9 public-guidance cards preserve merged v8 case traces and v4/v5/v6/v7 receipts."""
from copy import deepcopy

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from test_ckr6_v6_selection_evidence import (
    LESSON, REVISION, payload as selection_payload, projection as selection_projection,
)


def _result_and_guidance():
    result = {**selection_payload(), "request_comment_id": 777}
    fields = {
        "what_to_do_next_time": "Reuse the existing validator before adding code.",
        "guardrail": "Do not bypass the existing validation boundary.",
    }
    result["selected_lessons"][0]["guidance_sha256"] = guidance_digest(
        LESSON, REVISION, **fields,
    )
    return result, fields


def test_v9_keeps_v8_matched_case_terms_and_exact_machine_receipt():
    result, fields = _result_and_guidance()
    source = selection_projection({"case": 1, "tokens": ["existing", "validator"]})
    original = evidence.seal_source_projection(source, result, "test-mac-key")
    old_card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in result.items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=original,
    )
    assert "agent-os-ckr6-card-data:v8" in old_card
    assert "**Matched task terms:** `existing`, `validator`" in old_card

    source["public_guidance"] = {LESSON: fields}
    approved = evidence.seal_source_projection(source, result, "test-mac-key")
    digest = result["selected_lessons"][0]["guidance_sha256"]
    assert evidence.public_guidance_is_approved(approved, result, frozenset({digest}))
    assert not evidence.public_guidance_is_approved(approved, result, frozenset())

    card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in result.items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=approved,
    )
    assert "agent-os-ckr6-card-data:v9" in card
    assert "**Matched case:** 1" in card
    assert "**Matched task terms:** `existing`, `validator`" in card
    assert "**What to check:** Reuse the existing validator" in card
    assert "**Guardrail:** Do not bypass the existing validation boundary" in card
    assert "Exact-head changed-file review targets" not in card
    assert bridge.parse_ckr6_result_comment(card) == bridge.parse_ckr6_result_comment(old_card) == result

    altered = deepcopy(approved)
    altered["public_guidance"][LESSON]["guardrail"] = "Do the opposite."
    assert not evidence.verify_source_projection(altered, result, "test-mac-key")
    with pytest.raises(ValueError):
        evidence.validate_projection(altered, result)


def test_v9_must_not_disguise_unapproved_guidance_as_older_version():
    result, fields = _result_and_guidance()
    source = selection_projection({"case": 1, "tokens": ["existing", "validator"]})
    source["public_guidance"] = {LESSON: fields}
    signed = evidence.seal_source_projection(source, result, "test-mac-key")
    card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in result.items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=signed,
    )
    for version in ("v7", "v8", "v6"):
        with pytest.raises(ValueError):
            bridge.parse_ckr6_result_comment(
                card.replace("agent-os-ckr6-card-data:v9", f"agent-os-ckr6-card-data:{version}", 1)
            )
