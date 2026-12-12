"""OFFLINE SIMULATION of the whole loop: no lesson -> task -> QA -> candidate -> (simulated) publication ->
later retrieval -> launch carries the guidance -> application check.

What is real here: the CKR5 intake and journal, the real CKR6 producer and gateway over an in-memory GitHub/Notion,
the real Scheduler dispatch and the real Claude invocation builder.
What is SIMULATED and must never be read as production evidence: the QA outcome (a fixture), the publication write
and the owner's activation (the Notion row is built by the test), and the provider (nothing is launched).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_card_evidence, ckr6_scheduler_dispatch as dispatch
from agent_os_execution_service.ckr6_lesson_fulfillment import (
    ApprovedCriterion, CriterionProof, LandingSubject, LookupEvidence,
    RequirementPlan, check_lesson_fulfillment,
)
from agent_os_execution_service.ckr_guidance_delivery import (
    LAUNCH_BOUND, PROVIDER_RECEIVED, SelectedLesson, advisory_context, resolve_guidance,
    verify_guidance_delivery, verify_launch_guidance,
)
from workflow_scheduler.models import TaskStatus

from ckr_v2_fixtures import guidance_gateway, issue_start, notion_row, selected_reader
from lesson_reader_support import selection_for
from test_ckr6_learning_lifecycle import staged
from test_ckr6_lesson_delivery_dispatch import (  # noqa: F401  (fixtures and helpers reused, not copied)
    A, B, PR, _protected_coding_fixture, _recorded_delivery, launcher_factory, ready, stage, world,
)
from test_ckr6_trusted_host import _complete_no_match_observation, _learning_outcome, build, meta

RELATED = dict(ecosystem_hints=("python",), capability_keywords=("testing",))
UNRELATED = dict(ecosystem_hints=("writing",), capability_keywords=("newsletter",))
TASK = "Add independent readback checks after dispatch lease changes in the scheduler tests"


def simulated_published_row(record, *, number=7):
    """SIMULATION: the row a reviewed publication plus *owner activation* would leave in Notion."""
    props = record["outcome"]["lesson_proposal"]["catalog_entry_draft"]["properties"]
    return notion_row(number, title=props["Lesson Learned"], area="Testing", learning_type="Testing lesson",
                      next_time=props["What To Do Next Time"], guardrail=props["Guardrail"],
                      status="Applied", surface=True, source_link=props["Source Link"])


def retrieve(rows, hints, ref=TASK):
    gateway, model, _ = guidance_gateway(rows, fetch=selected_reader(rows))
    outcome = gateway.invoke(issue_start(inv="t", prompt="Do the task.").with_(
        task_reference=ref, known_knowledge_refs=(), **hints))
    return outcome, model.prompts


def test_full_offline_lifecycle_from_no_lesson_to_later_launch_with_the_new_guidance(
        tmp_path, world, monkeypatch):
    # 1. Task 1 starts with no applicable lesson: real CKR6 retrieval over an empty catalogue is not sufficient.
    outcome, prompts = retrieve([], RELATED)
    assert outcome.admitted is False and prompts == [], "no match is a knowledge gap, not a lesson"

    # 2. SIMULATED independent QA outcome -> real CKR5 intake with a trusted, complete, empty catalogue.
    qa_dir = tmp_path / "qa"
    qa_dir.mkdir()
    service, sim, _ = build(qa_dir)
    woken = []
    host = service.host(read_verified_learning_outcome=lambda _: _learning_outcome(),
                        publish_learning_event=lambda key, read: woken.append(key) or "learning-publication-queued",
                        read_existing_lessons=lambda: ([], True))
    assert host.after_verified_qa(meta(), trusted_no_match=_complete_no_match_observation()) == \
        "learning-publication-queued"
    (record,) = staged(service)
    assert record["decision"]["label"] == "new-lesson-candidate"
    assert record["knowledge_gap"]["selection_basis"] == "no-relevant-signal"
    assert record["publication_authorized"] is False and record["activation_authorized"] is False
    assert len(woken) == 1 and sim.posts == 0

    # 3. SIMULATION ONLY: publication through the reviewed writer, then the owner activates the lesson.
    row = simulated_published_row(record)

    # 4. Later CKR6 retrieval is honest: an applicable task selects it, an unrelated task does not.
    related_outcome, related_prompts = retrieve([row], RELATED)
    assert related_outcome.admitted is True and len(related_prompts) == 1 and "id=LL-7" in related_prompts[0]
    unrelated_outcome, unrelated_prompts = retrieve([row], UNRELATED, ref="Rewrite the newsletter template")
    assert unrelated_outcome.admitted is False and unrelated_prompts == []

    # 5. The Scheduler launch for the later task carries exactly that guidance, verified before the provider starts.
    selection = selection_for([row])
    (tmp_path / "sched").mkdir()
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path / "sched", [row], selection=selection)
    launches, runs = [], []
    try:
        result = stage(world, repository, request, claim, guidance_reader=selected_reader([row]),
                       guided_launcher=launcher_factory(launches, run_calls=runs))
        assert result.status == "pass" and runs == [request.request_id]
        prompt = launches[0].argv[2]
        guidance = resolve_guidance([SelectedLesson(*s) for s in selection], selected_reader([row]))
        context = advisory_context(guidance)
        assert "Deduplicate mapping but retain the two checks." in prompt
        assert verify_launch_guidance(prompt, guidance, hashlib.sha256(context.encode()).hexdigest()) is None
        delivery = _recorded_delivery(repository.get_task(request.task_id))
        assert delivery["classification"] == LAUNCH_BOUND != PROVIDER_RECEIVED
        assert repository.get_task(request.task_id).status is TaskStatus.COMPLETED
    finally:
        repository.close()

    # 6. Application is NOT verified: without owner-approved criteria the lesson check fails closed.
    subject = LandingSubject("Blummer92/agent-os", (4026,), 4255, "b" * 40, "task-2")
    lookup = LookupEvidence(subject, 99, "c" * 64, tuple(SelectedLesson(*s) for s in selection))
    verdict = check_lesson_fulfillment(subject, read_complete_lookup=lambda _: lookup,
                                       read_approved_requirements=lambda _: None,
                                       verify_criterion=lambda *_: pytest.fail("no criteria to verify"))
    assert verdict.passed is False and verdict.proofs == ()


def test_the_default_policy_file_still_approves_no_lesson_criteria():
    policy = next(Path(__file__).resolve().parents[1].rglob("lesson_requirements.json"))
    assert json.loads(policy.read_text()) == {"version": 1, "lessons": {}}


def test_offline_source_to_provider_to_independent_proof_boundaries():
    """#4310: one fixture across all four seams; never accepted as live Coder evidence.

    The provider observation is independent of the gateway trace, but is an
    in-memory fixture, not a Claude CLI / ChatGPT Coder receipt. The synthetic
    criterion verifier is deliberately test-only, never a production signer.
    """
    page = notion_row(7, title=TASK,
                      next_time=f"{TASK}. Re-run the focused assertions.",
                      guardrail="Never omit the current-head readback.")
    # Use the stable Notion page-id URL; private guidance itself is never shown.
    page_id = page["id"].replace("-", "").lower()
    page["url"] = f"https://www.notion.so/Verify-a-patch-{page_id}"
    canonical = ckr6_card_evidence._original_notion_link([page])
    assert canonical == f"https://www.notion.so/{page_id}"
    assert ckr6_card_evidence._original_notion_link([{**page, "url": "https://example.com/notion"}]) is None
    assert ckr6_card_evidence._original_notion_link([{**page, "id": "f" * 32}]) is None

    outcome, provider_prompts = retrieve([page], RELATED)
    assert outcome.admitted is True and len(provider_prompts) == 1
    selected = tuple(SelectedLesson(*identity) for identity in selection_for([page]))
    guidance = resolve_guidance(selected, selected_reader([page]))
    claims = [event for event in outcome.trace if event.get("event") == "advisory-guidance-composed"]
    assert len(claims) == 1
    assert verify_guidance_delivery(claims[0], provider_prompts, guidance) is None
    assert verify_guidance_delivery(claims[0], [], guidance) == "context-not-delivered"
    assert verify_guidance_delivery(claims[0], provider_prompts * 2, guidance) == "context-delivered-more-than-once"
    assert "Never omit the current-head readback." in provider_prompts[0]

    # A valid public card can point to this source but not reveal its guidance.
    projection = {
        "pr": 4255, "issue": 4026, "head": "b" * 40, "base": "a" * 40,
        "request": 99, "sources": {"LL-7": [canonical]}, "anchors": [],
    }
    locations = "\n".join(ckr6_card_evidence.render_locations(
        "Blummer92/agent-os", projection, ["LL-7"]))
    assert f"[Lesson LL-7 · Notion]({canonical})" in locations
    assert "Re-run the focused assertions." not in locations
    assert "Code line" not in locations  # no reviewed definition match: do not guess

    subject = LandingSubject("Blummer92/agent-os", (4026,), 4255, "b" * 40, "task-2")
    lookup = LookupEvidence(subject, 99, "c" * 64, selected)
    criterion = ApprovedCriterion("current-head-tests", "d" * 64)
    plan = RequirementPlan(selected[0], (criterion,))
    # The registered production adapter has no authenticated producer record or
    # owner-approved plan. Missing either MUST keep the landing check red.
    missing_producer = check_lesson_fulfillment(
        subject, read_complete_lookup=lambda _: lookup,
        read_approved_requirements=lambda _: plan, verify_criterion=lambda *_: None)
    assert missing_producer.passed is False
    assert missing_producer.reason == "criterion-not-independently-verified"

    # An explicit synthetic trusted CI port exercises the positive semantics;
    # this is NOT production evidence of applying a lesson.
    proof = CriterionProof(lookup, selected[0], criterion, 101, 1, 102, 103, "e" * 64)
    verified = check_lesson_fulfillment(
        subject, read_complete_lookup=lambda _: lookup,
        read_approved_requirements=lambda _: plan, verify_criterion=lambda *_: proof)
    assert verified.passed is True
    assert verified.reason == "all-criteria-independently-verified"
    assert verified.proofs == (proof,)
    changed_head = LandingSubject(subject.repository, subject.linked_issue_numbers,
                                  subject.pr_number, "f" * 40, subject.task_id)
    stale = check_lesson_fulfillment(
        changed_head, read_complete_lookup=lambda _: lookup,
        read_approved_requirements=lambda _: plan,
        verify_criterion=lambda *_: pytest.fail("stale head reached proof lookup"))
    assert stale.passed is False and stale.reason == "lookup-not-current"

