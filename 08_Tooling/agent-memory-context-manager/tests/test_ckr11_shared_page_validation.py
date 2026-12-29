"""Contract regression for the shared bounded CKR11 read-page validator.

Both readers must reject malformed/oversized provider pages without admitting
partial evidence. Legacy caps at 25; canonical snapshot caps each page at 100.
"""
import pytest

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_activation_bridge import (
    LessonActivationError, orchestrate_lesson_activation,
)
from agent_memory_context_manager.lesson_retrieval_orchestrator import orchestrate_lesson_retrieval


def _request(**kwargs):
    values = dict(
        task_reference="issue:#2141", ecosystem_hints=("python",),
        capability_keywords=("testing",), specialized_knowledge_required=True,
    )
    values.update(kwargs)
    return CodingKnowledgeRequest(**values)


def test_snapshot_accepts_26_results_while_legacy_25_cap_refuses():
    def read(_query):
        return {"results": [{} for _ in range(26)], "has_more": False}

    snapshot = orchestrate_lesson_retrieval(_request(), execute_read=read)
    assert snapshot.retrieval_diagnostics["observed_rows"] == 26
    assert "incomplete_reason_code" not in snapshot.retrieval_diagnostics

    with pytest.raises(LessonActivationError, match="paginated retrieval exceeded row bound"):
        orchestrate_lesson_activation(_request(), execute_read=read)


def test_known_reference_retains_25_row_cap_even_with_snapshot_reader():
    def read(_query):
        return {"results": [{} for _ in range(26)], "has_more": False}

    result = orchestrate_lesson_retrieval(
        _request(known_knowledge_refs=("LL-42",)), execute_read=read,
    )
    assert result.retrieval_diagnostics["incomplete_reason_code"] == "row-bound-exceeded"
    assert result.retrieval_diagnostics["observed_rows"] == 0


@pytest.mark.parametrize("raw", [
    None,
    {"results": None, "has_more": False},
    {"results": [{}, "malformed"], "has_more": False},
])
def test_canonical_snapshot_rejects_malformed_page_without_partial_evidence(raw):
    result = orchestrate_lesson_retrieval(_request(), execute_read=lambda _: raw)
    assert result.retrieval_diagnostics["incomplete_reason_code"] in {
        "malformed-page", "unknown-incomplete",
    }
    assert result.retrieval_diagnostics["observed_rows"] == 0
