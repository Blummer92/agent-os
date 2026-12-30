"""Materiality and relevance are distinct CKR6 decisions (#3690 audit, #4539).

Uses the live #4102/#4103/#4104/#4105 request shape. A complete lesson search
that finds nothing applicable is ``not-needed`` and lets work continue, also when
the caller said specialized knowledge was required (#4539). It stays recorded as
caller-asserted material. A search that failed, was partial, or could not satisfy
an explicitly required lesson or library still blocks.
"""
from __future__ import annotations

from functools import partial

import json

import pytest

from ckr_v2_fixtures import currentness_lesson_row

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_mutation_gate import evaluate_mutation_boundary
from agent_os_execution_service.issue_start_lesson_preflight import (
    activate_issue_start_lesson_preflight,
)

REVISION = "2026-11-15T00:41:00.000Z"
HEAD = "3fb851014c37806af3edabbf07ecedfa9ae1136c"
PR = 4105
OWNER_ID = 32861845
REQUEST_ID = 7120252842
REQUEST_AT = "2026-11-24T02:32:57Z"

LIVE_4105_REQUEST = {
    "repository": "Blummer92/agent-os",
    "issue_number": PR,
    "task_reference": (
        f"PR #{PR} exact head {HEAD}: governed Notion writer source-preserving "
        "evidence review and revision-bound lesson updates"
    ),
    "ecosystem_hints": ("agent-os",),
    "language_hints": ("python",),
    "capability_keywords": (
        "notion-lessons-writer", "lesson-source-provenance",
        "lesson-refinement", "regression-tests",
    ),
    "target_path_hints": ("scripts/agent_os_notion_lessons_write/writer.py",),
    "canonical_rule_refs": ("https://github.com/Blummer92/agent-os/issues/3417",),
}


_unrelated_row = partial(currentness_lesson_row, revision=REVISION, applies_to=("Python",))


def _reader(rows):
    def read(_query):
        return {"results": list(rows), "has_more": False, "next_cursor": None}
    return read


def _produce(materiality, rows=()):
    return activate_issue_start_lesson_preflight(
        **LIVE_4105_REQUEST,
        specialized_knowledge_required=materiality,
        execute_read=_reader(rows),
    )


# --- a verified search with no applicable lesson lets work continue (#4539) ---

@pytest.mark.parametrize("rows", [(), tuple(_unrelated_row(n) for n in range(10, 15))])
def test_caller_asserted_material_without_relevant_lesson_continues(rows):
    result = _produce(True, rows)
    assert result["materiality_source"] == "caller-asserted-material"
    assert result["lesson_retrieval_status"] == "not-needed"
    assert result["selection_reason_codes"] == ["no-applicable-lesson-after-complete-snapshot"]
    assert result["selected_lesson_ids"] == []
    assert result["substantial_hypothesis_admissible"] is True


# --- hard negatives: genuine failures still block ---

def _raise(_query):
    raise TimeoutError("unavailable")


def _partial(_query):
    return {"results": [], "has_more": True, "next_cursor": None}


@pytest.mark.parametrize("changes", [
    {"execute_read": _raise},
    {"execute_read": _partial},
    {"execute_read": None},
    {"execute_read": _reader(()), "known_knowledge_refs": ("LL-999",)},
    {"execute_read": _reader(()), "library_hints": ("Notion API",)},
    {"execute_read": _reader(({"id": "malformed"},))},
], ids=["read-fails", "partial-read", "no-reader", "required-lesson-missing",
        "required-library-uncovered", "unreadable-row"])
def test_a_search_that_did_not_complete_or_satisfy_still_blocks(changes):
    result = activate_issue_start_lesson_preflight(
        **LIVE_4105_REQUEST, specialized_knowledge_required=True, **changes,
    )
    assert result["lesson_retrieval_status"] != "not-needed"
    assert result["substantial_hypothesis_admissible"] is False


def test_generic_shared_keywords_do_not_make_an_unrelated_lesson_relevant():
    # Python/testing vocabulary overlaps the request but is not relevance.
    result = _produce(True, tuple(_unrelated_row(n) for n in range(10, 15)))
    assert result["selected_lesson_ids"] == []


# --- positive: the existing materiality contract classifies the same task ---

def test_omitted_materiality_uses_existing_issue_start_inference():
    result = _produce(None, tuple(_unrelated_row(n) for n in range(10, 15)))
    assert result["materiality_source"] == "independent-assessment-required"
    assert result["lesson_retrieval_status"] == "not-needed"
    assert result["substantial_hypothesis_admissible"] is True


def test_library_hint_makes_inferred_materiality_material_again():
    result = activate_issue_start_lesson_preflight(
        **LIVE_4105_REQUEST, library_hints=("Notion API",), execute_read=_reader(()),
    )
    assert result["materiality_source"] == "independent-assessment-required"
    assert result["substantial_hypothesis_admissible"] is False


# --- the gate consumes the producer decision once, without re-deciding ---

def _bridge_result(materiality, rows=()):
    raw = _produce(materiality, rows)
    return {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": PR,
        "status": raw["lesson_retrieval_status"],
        "reason_codes": raw["selection_reason_codes"],
        "selected_lesson_ids": raw["selected_lesson_ids"],
        "selected_lessons": raw["selected_lessons"],
        "materiality_source": raw["materiality_source"],
        "retrieval_required": True,
        "notion_read_performed": (
            raw["lesson_retrieval_status"] == "not-needed"
            and type(raw["retrieval_diagnostics"].get("read_count")) is int
            and raw["retrieval_diagnostics"]["read_count"] > 0
            and raw["retrieval_diagnostics"].get("incomplete_reason_code") is None
        ),
        "canonical_github_refs": raw["canonical_github_refs"],
        "rejected_candidate_provenance": raw["rejected_candidate_provenance"],
        "handoff_projection": raw["handoff_projection"],
        "substantial_hypothesis_admissible": raw["substantial_hypothesis_admissible"],
        "mutation_admissible": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }


def _thread(materiality, recorded=None):
    envelope = {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": PR,
        "task_reference": LIVE_4105_REQUEST["task_reference"],
    }
    if materiality is not None:
        envelope["specialized_knowledge_required"] = materiality
    request = {
        "id": REQUEST_ID,
        "body": bridge.COMMAND_PREFIX + json.dumps(envelope, separators=(",", ":")),
        "user": {"login": "Blummer92", "id": OWNER_ID, "type": "User"},
        "created_at": REQUEST_AT,
        "updated_at": REQUEST_AT,
        "issue_url": f"https://api.github.com/repos/Blummer92/agent-os/issues/{PR}",
        "html_url": f"https://github.com/Blummer92/agent-os/pull/{PR}#issuecomment-{REQUEST_ID}",
    }
    result_id = REQUEST_ID + 15
    result = {
        "id": result_id,
        "body": bridge.serialize_ckr6_result_comment(
            _bridge_result(materiality) | (recorded or {}), request_comment_id=REQUEST_ID),
        "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
        "created_at": "2026-11-24T02:33:51Z",
        "updated_at": "2026-11-24T02:33:51Z",
        "issue_url": f"https://api.github.com/repos/Blummer92/agent-os/issues/{PR}",
        "html_url": f"https://github.com/Blummer92/agent-os/pull/{PR}#issuecomment-{result_id}",
    }
    return [request, result]


def _gate(comments, head=HEAD, pr=PR):
    return evaluate_mutation_boundary(
        repository="Blummer92/agent-os", issue_number=pr, issue_comments=(),
        pr_number=pr, pr_comments=comments,
        head_proposed_at="2026-11-24T02:15:29Z", head_sha=head,
    )


def test_gate_admits_caller_material_work_when_no_lesson_applies():
    decision = _gate(_thread(True))
    assert (decision.admitted, decision.reason_code, decision.status) == (
        True, "admitted", "not-needed")


# The verdict recorded on #4105 before #4539. The gate reads a recorded verdict
# and does not decide it again, so that record still blocks.
RECORDED_4105 = {
    "status": "insufficient", "reason_codes": ["no-relevant-candidate"],
    "notion_read_performed": False, "substantial_hypothesis_admissible": False,
}


def test_gate_blocks_exactly_the_live_4105_insufficient_result():
    decision = _gate(_thread(True, recorded=RECORDED_4105))
    assert (decision.admitted, decision.reason_code, decision.status) == (
        False, "ckr6-boundary-blocked", "insufficient")
    assert decision.detail == "status=insufficient reason_codes=[no-relevant-candidate]"


def test_gate_admits_the_producer_not_needed_result_for_the_exact_head():
    decision = _gate(_thread(None))
    assert (decision.admitted, decision.reason_code, decision.status) == (
        True, "admitted", "not-needed")


def test_admission_does_not_transfer_to_a_new_head():
    decision = _gate(_thread(None), head="0" * 40)
    assert (decision.admitted, decision.reason_code) == (False, "ckr6-request-head-unbound")
