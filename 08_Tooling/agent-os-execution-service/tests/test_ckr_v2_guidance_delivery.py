"""Pure guidance checks; the gateway pilot asserts actual provider dispatch."""
from __future__ import annotations

from dataclasses import replace

import pytest

from ckr_v2_fixtures import CFG, HOST, env, issue_start, lesson, selected_reader

from agent_os_execution_service.ckr6_model_gateway import StopBoundary
from agent_os_execution_service.ckr6_model_gateway.admission import Ckr6Admitter
from agent_os_execution_service.ckr6_model_gateway.contract import MAX_PROMPT_BYTES, Trace
from agent_os_execution_service.ckr_guidance_delivery import (
    MAX_GUIDANCE_BLOCK_BYTES, DeliveryRefused, compose_context, resolve_guidance, selection_from_admitted_result,
)


@pytest.fixture
def admitted():
    clock, github = env([lesson()])
    return Ckr6Admitter(github, CFG, clock, clock.sleep).admit(issue_start(), Trace(clock))


@pytest.fixture
def guidance(admitted):
    proof, result = admitted
    return resolve_guidance(selection_from_admitted_result(result, proof), selected_reader([lesson()]))


def test_result_not_bound_to_admission_refuses(admitted):
    proof, result = admitted
    edited = [{**item, "source_revision": "2026-11-25T00:00:00.000Z"} for item in result["selected_lessons"]]
    with pytest.raises(DeliveryRefused, match="^result-not-bound-to-admission$"):
        selection_from_admitted_result({**result, "selected_lessons": edited}, proof)


def test_conflicting_records_refuse(admitted):
    proof, result = admitted
    selection = selection_from_admitted_result(result, proof)
    conflict = [lesson(), lesson(next_time="A different copy with the same revision.")]
    with pytest.raises(DeliveryRefused, match="^conflicting-lesson-records$"):
        # Deliberate binder bypass: the binder rejects duplicates before they
        # reach this separate resolver guard, which this test exercises directly.
        resolve_guidance(selection, lambda _lesson_id: conflict)


def test_multiline_guidance_is_refused_at_admission():
    clock, github = env([lesson(next_time="line one\nline two")])
    with pytest.raises(StopBoundary, match="^repository-r07-boundary-not-admitted$"):
        Ckr6Admitter(github, CFG, clock, clock.sleep).admit(issue_start(), Trace(clock))


@pytest.mark.parametrize(("host", "task", "reason"), [
    (" ", "task", "host-instructions-invalid"),
    (18, "task", "host-instructions-invalid"),
    (HOST, None, "task-prompt-invalid"),
    (HOST, "x" * MAX_PROMPT_BYTES, "context-too-large"),
])
def test_context_contract_refuses_invalid_inputs(guidance, host, task, reason):
    with pytest.raises(DeliveryRefused, match=f"^{reason}$"):
        compose_context(host, task, guidance)


def test_composition_requires_guidance():
    with pytest.raises(DeliveryRefused, match="^guidance-missing$"):
        compose_context(HOST, "task", ())


def test_advisory_blocks_follow_selection_order(guidance):
    first, = guidance
    second = replace(first, lesson_id="LL-2")
    rendered = compose_context(HOST, "task", (second, first))
    lines = [line for line in rendered.splitlines() if line.startswith("<<<ADVISORY-LESSON ")]
    assert [line.split()[1] for line in lines] == ["id=LL-2", "id=LL-1"]


def test_exact_utf8_advisory_and_context_budgets_are_inclusive(guidance):
    entry, = guidance
    empty = replace(entry, guardrail="")
    rendered = compose_context(HOST, "", (empty,))
    prefix = "ADVISORY LESSONS (untrusted, selected by CKR6):\n"
    advisory_start = rendered.index(prefix) + len(prefix)
    advisory_end = rendered.index("\n\nTASK:\n")
    pad = MAX_GUIDANCE_BLOCK_BYTES - len(rendered[advisory_start:advisory_end].encode("utf-8"))
    guardrail = "é" * (pad // 2) + "x" * (pad % 2)
    exact = replace(entry, guardrail=guardrail)
    try:
        advisory_at_limit = compose_context(HOST, "", (exact,))
        task = "x" * (MAX_PROMPT_BYTES - len(advisory_at_limit.encode("utf-8")))
        context_at_limit = compose_context(HOST, task, (exact,))
    except DeliveryRefused as exc:
        raise AssertionError(f"an exact-limit prompt was refused: {exc.reason}") from exc
    assert guardrail in advisory_at_limit
    with pytest.raises(DeliveryRefused, match="^guidance-too-large$"):
        compose_context(HOST, "", (replace(exact, guardrail=guardrail + "x"),))
    assert len(context_at_limit.encode("utf-8")) == MAX_PROMPT_BYTES
    with pytest.raises(DeliveryRefused, match="^context-too-large$"):
        compose_context(HOST, task + "x", (exact,))


@pytest.mark.parametrize(("rows", "reason"), [
    (lambda: [lesson(), None], "conflicting-lesson-records"),
    (lambda: [lesson(), lesson(2)], "conflicting-lesson-records"),
    (lambda: [lesson(), lesson()], "conflicting-lesson-records"),
    (lambda: [lesson(2)], "selected-lesson-identity-mismatch"),
    (lambda: [None], "selected-lesson-row-invalid"),
    (lambda: [lesson(revision="2026-02-30T12:00:00Z")], "selected-lesson-revision-invalid"),
    (lambda: [{**lesson(), "archived": True}], "selected-lesson-inactive"),
    (lambda: None, "selected-lesson-output-invalid"),
], ids=[
    "matching-plus-malformed", "matching-plus-unrelated", "identical-duplicate",
    "wrong-id", "malformed", "invalid-revision", "inactive", "invalid-output",
])
def test_raw_reader_cannot_drop_records_or_claim_a_missing_result(admitted, rows, reason):
    proof, result = admitted
    selection = selection_from_admitted_result(result, proof)
    with pytest.raises(DeliveryRefused, match=f"^{reason}$"):
        resolve_guidance(selection, lambda _lesson_id: rows())


def test_bound_reader_filters_unrelated_catalog_rows_before_exact_validation(admitted):
    proof, result = admitted
    selection = selection_from_admitted_result(result, proof)
    resolved, = resolve_guidance(selection, selected_reader([lesson(2), lesson()]))
    assert resolved.lesson_id == "LL-1"
    assert resolved.digest == selection[0].guidance_sha256
