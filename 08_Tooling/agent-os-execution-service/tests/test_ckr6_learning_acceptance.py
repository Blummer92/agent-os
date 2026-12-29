"""Independent acceptance of published state and a later, separately bound launch."""
from __future__ import annotations

import copy
from datetime import datetime
import pytest

from agent_os_execution_service.ckr6_production.learning_acceptance import verify_published_lesson_reuse
from agent_os_execution_service.ckr_guidance_delivery import guidance_identity_sha256
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from ckr_v2_fixtures import lesson
from scripts.agent_os_notion_lessons_write.auto_publish import reviewed_entry_digest
from scripts.agent_os_notion_lessons_write.writer import _lesson_properties

REV = "2026-11-20T10:00:00.000Z"
LESSON = "LL-5"
EVENT = "ckr6-learning-v1:" + "a" * 64
SOURCE = "b" * 32
PUBLISHED = "2026-11-20T11:00:00+00:00"
FUTURE = "2026-11-21T10:00:00+00:00"
HEAD = "c" * 40

def witness():
    row = lesson(5, revision=REV)
    from scripts.agent_os_notion_lessons_write.admission import notion_id
    row["parent"] = {"type": "data_source_id", "data_source_id": notion_id(SOURCE)}
    props = {
        "Lesson Learned": "Restore patched clocks in scheduler fixture teardown",
        "What Happened": "A test leaked a patched clock.",
        "What To Do Next Time": "Restore the patched scheduler clock in teardown.",
        "Guardrail": "Never leak a patched clock across tests.",
        "Source Link": "https://github.com/Blummer92/agent-os/issues/4267",
    }
    draft = {"target_lesson_id": None, "properties": props}
    # Model a Notion readback, not just the writer's outgoing request.
    generated = _lesson_properties(props)
    for name, value in generated.items():
        kind = next(iter(value))
        value["type"] = kind
        if kind in ("title", "rich_text"):
            for segment in value[kind]:
                segment["plain_text"] = segment["text"]["content"]
        row["properties"][name] = value
    digest = guidance_digest(LESSON, REV, props["What To Do Next Time"], props["Guardrail"])
    selection = {"status": "sufficient", "selected_lesson_ids": [LESSON],
                 "selected_lessons": [{"lesson_id": LESSON, "source_revision": REV,
                                       "guidance_sha256": digest}]}
    receipt = {
        "lesson_id": LESSON, "revision": REV, "page_id": row["id"],
        "content_digest": reviewed_entry_digest(draft), "request_id": "reviewed-request",
        "source_id": SOURCE, "runtime_head": "d"*40,
        "publication_disposition": "observed-persisted",
    }
    observation = {**receipt, "event_key": EVENT, "observed_at": PUBLISHED}
    task = {
        "task_id": "later-task-123", "repository": "Blummer92/agent-os",
        "pr_number": 5000, "head_sha": HEAD, "issue_number": 4999,
        "approval_id": "approval-2", "workflow_id": "workflow-2",
        "claim_id": "claim-2", "started_at": FUTURE,
        "authorization_current": True, "claim_verified": True,
        "source_assignment_id": "original-task",
    }
    identity = guidance_identity_sha256([(LESSON, REV, digest)])
    output = {**{k: v for k, v in task.items() if k not in ("started_at", "source_assignment_id")},
              "guidance_delivery": {
                  "classification": "launch-bound-provider-receipt-unverified",
                  "guidance_identity_sha256": identity,
                  "launch_context_sha256": "e"*64}}
    decision = {**selection,
                **{k: v for k,v in task.items() if k not in
                   ("started_at", "source_assignment_id", "authorization_current", "claim_verified")},
                "decision_verified": True}
    return dict(receipt=receipt, observation=observation, draft=draft, rows=[row],
                selection=decision, output=output, task=task)

def verify(state, **ports):
    readers = dict(
        event_key=EVENT,
        read_private_publication_receipt=lambda _: copy.deepcopy(state["receipt"]),
        read_publication_observation=lambda _: copy.deepcopy(state["observation"]),
        read_reviewed_publication_entry=lambda _: copy.deepcopy(state["draft"]),
        read_canonical_lesson=lambda _: copy.deepcopy(state["rows"]),
        read_verified_future_ckr6=lambda: copy.deepcopy(state["selection"]),
        read_future_scheduler_output=lambda: copy.deepcopy(state["output"]),
        read_future_execution=lambda: copy.deepcopy(state["task"]),
    )
    readers.update(ports)
    return verify_published_lesson_reuse(**readers)

def test_independently_bound_publication_and_future_launch_are_only_launch_bound():
    result = verify(witness())
    assert result.status == "verified-launch-bound"
    assert result.lesson_id == LESSON
    assert result.reason_code == "provider-receipt-and-application-unverified"

@pytest.mark.parametrize("mutate,code", [
    (lambda s: s.update(receipt=None), "publisher-receipt-unverified"),
    (lambda s: s["receipt"].update(content_digest="invalid"), "publisher-receipt-unverified"),
    (lambda s: s["receipt"].update(content_digest="f"*64), "publisher-provenance-unverified"),
    (lambda s: s["observation"].update(content_digest="f"*64), "publisher-provenance-unverified"),
    (lambda s: (s["receipt"].update(content_digest="f"*64),
                s["observation"].update(content_digest="f"*64)),
     "publication-content-digest-unverified"),
    (lambda s: s.update(rows=[]), "notion-current-lesson-unverified"),
    (lambda s: s["rows"][0].update(last_edited_time="2026-12-01T00:00:00.000Z"),
     "notion-current-lesson-unverified"),
    (lambda s: s["draft"]["properties"].update({"What Happened": "A different failure"}),
     "publication-content-digest-unverified"),
    (lambda s: s["rows"][0]["properties"]["What Happened"]["rich_text"][0].update(
        text={"content": "A changed actual page"}, plain_text="A changed actual page"),
     "publication-content-digest-unverified"),
    (lambda s: s["selection"].update(status="not-needed"), "future-ckr6-unverified"),
    (lambda s: s["selection"].update(selected_lessons=[]), "acceptance-readback-unavailable"),
    (lambda s: s["output"].update(guidance_delivery={}), "future-launch-unverified"),
    (lambda s: s["output"]["guidance_delivery"].update(guidance_identity_sha256="f"*64),
     "future-launch-unverified"),
    (lambda s: s["task"].update(task_id="different-task"), "future-task-identity-unverified"),
    (lambda s: s["task"].update(head_sha="f"*40), "future-task-identity-unverified"),
    (lambda s: s["task"].update(claim_id="another-claim"), "future-task-identity-unverified"),
    (lambda s: s["task"].update(approval_id="revoked"), "future-task-identity-unverified"),
    (lambda s: s["task"].update(started_at=PUBLISHED), "future-task-identity-unverified"),
    (lambda s: s["task"].update(started_at="2026-11-19T10:00:00+00:00"),
     "future-task-identity-unverified"),
    (lambda s: s["task"].update(authorization_current=False), "future-task-identity-unverified"),
    (lambda s: s["task"].update(claim_verified=False), "future-task-identity-unverified"),
    (lambda s: s["selection"].update(decision_verified=False), "future-task-identity-unverified"),
    (lambda s: s["task"].update(source_assignment_id="later-task-123"),
     "future-task-identity-unverified"),
])
def test_every_missing_or_replayed_proof_fails_closed(mutate, code):
    state=witness()
    mutate(state)
    result=verify(state)
    assert result.status == "blocked", result
    assert result.reason_code == code

def test_unavailable_notion_reader_never_infers_publication():
    state=witness()
    state["rows"]=None
    assert verify(state).status == "blocked"


def test_acceptance_source_subproofs_are_independently_valid():
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept
    state = witness()
    assert accept._publication_matches(EVENT, state["receipt"], state["observation"])
    assert accept._publication_content_matches(
        state["receipt"], state["rows"][0], state["draft"],
    )
    assert accept._future_execution_matches(
        state["task"], state["selection"], state["output"],
        accept._timestamp(PUBLISHED),
    )


# ------------------------------------------ the owner activated the page later
ACTIVE = "2026-11-20T12:00:00.000Z"
WITNESSED = "2026-11-20T12:05:00+00:00"


def activated():
    """The same lesson, published dormant at REV and then activated by hand."""
    from agent_os_execution_service.lesson_activation_barrier import lesson_content_sha256

    state = witness()
    page, props = state["rows"][0], state["draft"]["properties"]
    page["last_edited_time"] = ACTIVE
    page["properties"]["Status"]["select"]["name"] = "New"
    page["properties"]["Surface Before Work?"]["checkbox"] = True
    digest = guidance_digest(LESSON, ACTIVE, props["What To Do Next Time"], props["Guardrail"])
    state["selection"]["selected_lessons"][0].update(source_revision=ACTIVE, guidance_sha256=digest)
    state["output"]["guidance_delivery"]["guidance_identity_sha256"] = guidance_identity_sha256(
        [(LESSON, ACTIVE, digest)])
    state["activation"] = {
        "event_key": EVENT, "source_id": SOURCE, "page_id": page["id"], "lesson_id": LESSON,
        "content_digest": state["receipt"]["content_digest"], "dormant_revision": REV,
        "active_revision": ACTIVE, "content_sha256": lesson_content_sha256(page), "observed_at": WITNESSED}
    return state


def verify_activated(state):
    return verify(state, read_activation_witness=lambda _: copy.deepcopy(state["activation"]))


def test_a_witnessed_activation_links_the_publication_to_its_later_use():
    result = verify_activated(activated())
    assert (result.status, result.lesson_id) == ("verified-launch-bound", LESSON), result


def test_an_activated_page_without_its_witness_is_not_the_published_lesson():
    assert verify(activated()).reason_code == "notion-current-lesson-unverified"


@pytest.mark.parametrize("change", [
    {"event_key": "ckr6-learning-v1:" + "b" * 64}, {"source_id": "f" * 32}, {"page_id": "f" * 32},
    {"lesson_id": "LL-6"}, {"content_digest": "f" * 64}, {"dormant_revision": "2026-11-20T09:00:00.000Z"},
    {"active_revision": "2026-11-20T13:00:00.000Z"}, {"content_sha256": "f" * 64}, {"observed_at": "soon"},
], ids=lambda change: next(iter(change)))
def test_a_witness_for_anything_else_is_refused(change):
    state = activated()
    state["activation"].update(change)
    assert verify_activated(state).reason_code == "activation-witness-unverified"


@pytest.mark.parametrize("value", [None, {}, "active"])
def test_a_missing_or_malformed_witness_is_refused(value):
    state = activated()
    state["activation"] = value
    assert verify_activated(state).reason_code == "activation-witness-unverified"


def test_a_page_switched_off_again_is_refused():
    state = activated()
    state["rows"][0]["properties"]["Surface Before Work?"]["checkbox"] = False
    assert verify_activated(state).reason_code == "activation-witness-unverified"


def test_a_task_that_started_before_the_witness_is_not_later_use():
    state = activated()
    state["task"]["started_at"] = "2026-11-20T12:04:00+00:00"  # after publication, before the witness
    assert verify_activated(state).reason_code == "future-task-identity-unverified"


def test_a_selection_of_the_dormant_revision_is_refused():
    state = activated()
    state["selection"]["selected_lessons"][0]["source_revision"] = REV
    assert verify_activated(state).reason_code == "future-lesson-not-selected"


def test_a_witness_withdrawn_during_the_check_is_refused():
    state = activated()
    answers = iter([state["activation"], None])
    result = verify(state, read_activation_witness=lambda _: next(answers))
    assert result.reason_code == "acceptance-evidence-changed"


def test_a_witness_of_a_page_that_is_off_is_refused():
    from agent_os_execution_service.lesson_activation_barrier import lesson_content_sha256

    state = activated()
    page = state["rows"][0]
    page["properties"]["Surface Before Work?"]["checkbox"] = False
    state["activation"]["content_sha256"] = lesson_content_sha256(page)
    assert verify_activated(state).reason_code == "activation-witness-unverified"


def test_the_dormant_revision_is_not_its_own_activation():
    from agent_os_execution_service.lesson_activation_barrier import lesson_content_sha256

    state = activated()
    page = state["rows"][0]
    page["last_edited_time"] = REV
    state["activation"].update(active_revision=REV, content_sha256=lesson_content_sha256(page))
    assert verify_activated(state).reason_code == "activation-witness-unverified"


# Mutation follow-up: PR #4515 independently replayed single-check guard mutants.
# Direct predicates isolate each proof; whole-flow tests alone may reject an
# invalid packet at a later check and miss a broken earlier guard.
@pytest.mark.parametrize("field,bad", [
    ("event_key", "ckr6-learning-v1:" + "f" * 64),
    ("page_id", "unrelated-page"),
    ("lesson_id", "LL-6"),
    ("request_id", "another-request"),
    ("runtime_head", "f" * 40),
    ("content_digest", "f" * 64),
    ("source_id", "f" * 32),
    ("publication_disposition", "reviewed-only"),
    ("observed_at", "not-a-timestamp"),
])
def test_mutation_single_field_publication_observation(field, bad):
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept

    state = witness()
    state["observation"][field] = bad
    assert accept._publication_matches(EVENT, state["receipt"], state["observation"]) is False


@pytest.mark.parametrize("field,bad", [
    ("request_id", ""),
    ("request_id", 77),
    ("source_id", ""),
    ("source_id", 77),
    ("publication_disposition", "some-other-claim"),
])
def test_mutation_individual_receipt_field_must_remain_valid(field, bad):
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept

    state = witness()
    state["receipt"][field] = bad
    state["observation"][field] = bad
    assert accept._publication_matches(EVENT, state["receipt"], state["observation"]) is False


@pytest.mark.parametrize("field,bad", [
    ("task_id", ""),
    ("repository", 9),
    ("head_sha", "not-an-exact-sha"),
    ("approval_id", ""),
    ("workflow_id", ""),
    ("claim_id", ""),
    ("pr_number", 0),
    ("pr_number", True),
    ("issue_number", 0),
    ("issue_number", True),
    ("authorization_current", False),
    ("claim_verified", False),
])
def test_mutation_individual_future_execution_guards(field, bad):
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept

    state = witness()
    state["task"][field] = bad
    for name in ("selection", "output"):
        if field in state[name]:
            state[name][field] = bad
    assert accept._future_execution_matches(
        state["task"], state["selection"], state["output"],
        accept._timestamp(PUBLISHED),
    ) is False


@pytest.mark.parametrize("field", [
    "task_id", "repository", "pr_number", "head_sha", "issue_number",
    "approval_id", "workflow_id", "claim_id", "started_at",
])
def test_mutation_missing_required_future_field_is_refused(field):
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept

    state = witness()
    state["task"].pop(field)
    assert accept._future_execution_matches(
        state["task"], state["selection"], state["output"],
        accept._timestamp(PUBLISHED),
    ) is False


@pytest.mark.parametrize("field", ["pr_number", "issue_number"])
def test_mutation_first_positive_issue_and_pr_numbers_are_accepted(field):
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept

    state = witness()
    for name in ("task", "selection", "output"):
        state[name][field] = 1
    assert accept._future_execution_matches(
        state["task"], state["selection"], state["output"],
        accept._timestamp(PUBLISHED),
    ) is True


@pytest.mark.parametrize("field", [
    "request_id", "page_id", "lesson_id", "runtime_head",
    "revision", "content_digest",
])
def test_mutation_invalid_single_publication_receipt_is_refused(field):
    state = witness()
    state["receipt"][field] = ""
    assert verify(state).reason_code == "publisher-receipt-unverified" or (
        # A structurally valid but contradicted string must still fail closed.
        verify(state).status == "blocked"
    )


@pytest.mark.parametrize("field,expected", [
    ("receipt", EVENT),
    ("observation", EVENT),
    ("rows", LESSON),
    ("draft", "reviewed-request"),
])
def test_mutation_readers_receive_bound_evidence_identifiers(field, expected):
    from agent_os_execution_service.ckr6_production.learning_acceptance import (
        verify_published_lesson_reuse as run,
    )

    state = witness()
    def exact(value):
        def read(key):
            if key != expected:
                raise ValueError("unbound-read")
            return copy.deepcopy(state[value])
        return read
    reads = {
        "receipt": exact("receipt") if field == "receipt" else lambda _: copy.deepcopy(state["receipt"]),
        "observation": exact("observation") if field == "observation" else lambda _: copy.deepcopy(state["observation"]),
        "rows": exact("rows") if field == "rows" else lambda _: copy.deepcopy(state["rows"]),
        "draft": exact("draft") if field == "draft" else lambda _: copy.deepcopy(state["draft"]),
    }
    result = run(
        event_key=EVENT,
        read_private_publication_receipt=reads["receipt"],
        read_publication_observation=reads["observation"],
        read_reviewed_publication_entry=reads["draft"],
        read_canonical_lesson=reads["rows"],
        read_verified_future_ckr6=lambda: copy.deepcopy(state["selection"]),
        read_future_scheduler_output=lambda: copy.deepcopy(state["output"]),
        read_future_execution=lambda: copy.deepcopy(state["task"]),
    )
    assert result.status == "verified-launch-bound", result


@pytest.mark.parametrize("field,bad,reason", [
    ("source_event_key", EVENT, "future-task-identity-unverified"),
    ("repository", "another/repository", "future-task-identity-unverified"),
])
def test_mutation_future_source_and_repository_guards(field, bad, reason):
    state = witness()
    state["task"][field] = bad
    if field == "repository":
        state["selection"]["repository"] = bad
        state["output"]["repository"] = bad
    assert verify(state).reason_code == reason


@pytest.mark.parametrize("field,bad", [
    ("classification", "completed-by-provider"),
    ("launch_context_sha256", ""),
    ("launch_context_sha256", 123),
])
def test_mutation_invalid_launch_receipt_is_refused_before_claim(field, bad):
    state = witness()
    state["output"]["guidance_delivery"][field] = bad
    assert verify(state).reason_code == "future-launch-unverified"


@pytest.mark.parametrize("field", ["receipt", "observation", "task"])
def test_mutation_each_independent_read_must_match_on_recheck(field):
    from agent_os_execution_service.ckr6_production.learning_acceptance import (
        verify_published_lesson_reuse as run,
    )

    state = witness()
    counts = {"receipt": 0, "observation": 0, "task": 0}
    def read(name):
        def again(*_):
            counts[name] += 1
            data = copy.deepcopy(state[name])
            if name == field and counts[name] == 2:
                data["identity-moved"] = True
            return data
        return again
    result = run(
        event_key=EVENT,
        read_private_publication_receipt=read("receipt"),
        read_publication_observation=read("observation"),
        read_reviewed_publication_entry=lambda _: copy.deepcopy(state["draft"]),
        read_canonical_lesson=lambda _: copy.deepcopy(state["rows"]),
        read_verified_future_ckr6=lambda: copy.deepcopy(state["selection"]),
        read_future_scheduler_output=lambda: copy.deepcopy(state["output"]),
        read_future_execution=read("task"),
    )
    assert result.reason_code == "acceptance-evidence-changed", result


@pytest.mark.parametrize("bad", [False, 0, [], "invalid"])
def test_mutation_bad_optional_activation_reader_is_not_silently_ignored(bad):
    from agent_os_execution_service.ckr6_production.learning_acceptance import (
        verify_published_lesson_reuse as run,
    )

    state = witness()
    result = run(
        event_key=EVENT,
        read_private_publication_receipt=lambda _: copy.deepcopy(state["receipt"]),
        read_publication_observation=lambda _: copy.deepcopy(state["observation"]),
        read_reviewed_publication_entry=lambda _: copy.deepcopy(state["draft"]),
        read_canonical_lesson=lambda _: copy.deepcopy(state["rows"]),
        read_verified_future_ckr6=lambda: copy.deepcopy(state["selection"]),
        read_future_scheduler_output=lambda: copy.deepcopy(state["output"]),
        read_future_execution=lambda: copy.deepcopy(state["task"]),
        read_activation_witness=bad,
    )
    assert result.reason_code == "acceptance-ports-unbound"


@pytest.mark.parametrize("field,bad", [
    ("lesson_id", 0),
    ("page_id", ""),
    ("revision", 0),
    ("content_digest", 0),
    ("content_digest", "not-hex"),
    ("runtime_head", 0),
    ("runtime_head", "bad-sha"),
])
def test_mutation_broken_publication_receipt_is_rejected_at_first_boundary(field, bad):
    state = witness()
    state["receipt"][field] = bad
    assert verify(state).reason_code == "publisher-receipt-unverified"


@pytest.mark.parametrize("bad", [None, [], "future-task", 17])
def test_mutation_non_mapping_future_task_is_refused_directly(bad):
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept

    state = witness()
    assert accept._future_execution_matches(
        bad, state["selection"], state["output"], accept._timestamp(PUBLISHED),
    ) is False


@pytest.mark.parametrize("bad", ["not-a-learning-event", "", 27])
def test_mutation_invalid_event_refuses_before_any_provider_read(bad):
    from agent_os_execution_service.ckr6_production.learning_acceptance import (
        verify_published_lesson_reuse as run,
    )

    def no_read(*_):
        raise AssertionError("invalid event must not call any reader")

    result = run(
        event_key=bad,
        read_private_publication_receipt=no_read,
        read_publication_observation=no_read,
        read_reviewed_publication_entry=no_read,
        read_canonical_lesson=no_read,
        read_verified_future_ckr6=no_read,
        read_future_scheduler_output=no_read,
        read_future_execution=no_read,
    )
    assert result.reason_code == "acceptance-ports-unbound"



@pytest.mark.parametrize("change,expected", [
    (lambda s: s["rows"].append(copy.deepcopy(s["rows"][0])),
     "notion-current-lesson-unverified"),
    (lambda s: s["output"].update(guidance_delivery=0),
     "future-launch-unverified"),
    (lambda s: s["output"]["guidance_delivery"].update(launch_context_sha256=None),
     "future-launch-unverified"),
    (lambda s: s["output"]["guidance_delivery"].update(launch_context_sha256="not-sha"),
     "future-launch-unverified"),
])
def test_mutation_duplicate_notion_row_fails_closed(change, expected):
    """One corrupted contract at a time; downstream error must not hide bypass."""
    state = witness()
    change(state)
    result = verify(state)
    assert result.status == "blocked"
    assert result.reason_code == expected


def test_mutation_activation_reader_gets_exact_event_on_each_read():
    """The acceptance pass reads a witness twice and never with a null key."""
    state = activated()
    calls = []
    def read(key):
        calls.append(key)
        if key != EVENT:
            raise AssertionError("unbound activation lookup")
        return copy.deepcopy(state["activation"])

    result = verify(state, read_activation_witness=read)
    assert result.status == "verified-launch-bound", result
    assert calls == [EVENT, EVENT]


@pytest.mark.parametrize("field", ["event_key", "source_id", "page_id", "lesson_id"])
def test_mutation_single_activation_identity_mismatch_never_passes(field):
    state = activated()
    state["activation"][field] = "mismatched-identity"
    result = verify_activated(state)
    assert result.reason_code == "activation-witness-unverified", result


def test_mutation_publication_reconciliation_disposition_is_valid():
    from agent_os_execution_service.ckr6_production import learning_acceptance as accept

    state = witness()
    state["receipt"]["publication_disposition"] = "reconciled-existing"
    state["observation"]["publication_disposition"] = "reconciled-existing"
    assert accept._publication_matches(EVENT, state["receipt"], state["observation"]) is True
    state["receipt"]["publication_disposition"] = "unverified"
    state["observation"]["publication_disposition"] = "unverified"
    assert accept._publication_matches(EVENT, state["receipt"], state["observation"]) is False


# F-07/F-10b repair regressions (PR #4514 QA): classification, witness
# ordering, and repeat-read coverage of every bound proof.
def test_a_backdated_activation_witness_is_refused():
    state = activated()
    # After the dormant revision, before the activation it claims to witness:
    # it must not open the future-task window early.
    state["activation"]["observed_at"] = "2026-11-20T11:00:00+00:00"
    assert verify_activated(state).reason_code == "activation-witness-unverified"


@pytest.mark.parametrize("field,port", [
    ("rows", "read_canonical_lesson"),
    ("draft", "read_reviewed_publication_entry"),
    ("selection", "read_verified_future_ckr6"),
    ("output", "read_future_scheduler_output"),
])
def test_revocation_during_verification_is_refused(field, port):
    state = activated()
    changed = copy.deepcopy(state[field])
    if field == "rows":
        changed = []  # the canonical lesson was withdrawn mid-check
    elif field == "draft":
        changed["properties"]["Guardrail"] = "A different guardrail."
    elif field == "selection":
        changed["selected_lessons"] = []
    else:
        changed["guidance_delivery"] = {}
    answers = iter([copy.deepcopy(state[field]), changed])
    result = verify(
        state,
        read_activation_witness=lambda _: copy.deepcopy(state["activation"]),
        **{port: lambda *_: next(answers)},
    )
    assert result.reason_code == "acceptance-evidence-changed", result


@pytest.mark.parametrize("change", [
    lambda s: s["rows"][0].update(archived=True),
    lambda s: s.update(rows={"not": "a list"}),
    lambda s: s["rows"][0].update(object="database"),
], ids=["inactive", "non-list", "not-a-page"])
def test_invalid_canonical_rows_are_unverified_not_unavailable(change):
    state = witness()
    change(state)
    result = verify(state)
    assert result.status == "blocked"
    assert result.reason_code == "notion-current-lesson-unverified"


def test_a_transient_canonical_read_failure_stays_unavailable():
    from agent_os_execution_service.lesson_reader_composition import LessonReadUnavailableError

    def unavailable(_):
        raise LessonReadUnavailableError("notion-timeout")

    result = verify(witness(), read_canonical_lesson=unavailable)
    assert result.status == "blocked"
    assert result.reason_code == "acceptance-readback-unavailable"
