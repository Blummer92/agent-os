"""Host-owned independent lesson review. The reviewer here is always a fake; nothing is called."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from agent_os_execution_service.ckr6_production import lesson_review as review
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_production.learning import (
    HOLD, NEW_LESSON_CANDIDATE, NO_LESSON_WARRANTED, VerifiedEngineeringOutcome,
)
from test_ckr6_learning_lifecycle import staged
from test_ckr6_trusted_host import build, meta, publishable, staged_records

REPO, PR, ISSUE, HEAD, BASE = "Blummer92/agent-os", 4255, 4026, "a" * 40, "b" * 40
HEAD_REF = f"https://github.com/{REPO}/pull/{PR}/commits/{HEAD}"
TEST = "tests/test_calc.py::TestAdd::test_adds"
KEY = "ckr6-learning-v1:" + "d" * 64
AREAS = ["Agent OS", "Testing"]

STATEMENT = {
    "reusable": True, "test": TEST,
    "lesson_summary": "Check both operands when a sum looks right for zero",
    "what_happened": "The addition helper returned its first operand, and only zero was tested.",
    "root_cause": "The single test used the identity value, which hides a dropped operand.",
    "what_to_do_next_time": "Test arithmetic helpers with two different values that are not zero.",
    "guardrail": "Never accept an identity value as the only input of an arithmetic test.",
    "area": "Testing",
    "supporting_cases": ["arithmetic helper returns wrong totals for nonzero operands",
                         "never applies to user interface text changes"],
    "positive_tasks": [
        {"task": "A total is wrong unless one operand is zero",
         "keywords": ["arithmetic helper returns wrong totals for nonzero operands"]},
        {"task": "Repair a sum helper that ignores an operand",
         "keywords": ["arithmetic helper wrong totals with nonzero operands"]}],
    "hard_negative_tasks": [
        {"task": "Rename a settings label", "keywords": ["user interface wording"]},
        {"task": "Reformat a changelog", "keywords": ["markdown list cleanup"]}],
}
PATCH = ("@@ -1,2 +1,2 @@ class TestAdd:\n def test_old(self):\n     assert add(0, 0) == 0\n"
         "+    def test_adds(self):\n+        assert add(2, 3) == 5\n-    def test_removed(self):\n")


@pytest.fixture(autouse=True)
def independent_collector(monkeypatch):
    """These tests cover the route as it works once a trusted collector exists. It ships switched off."""
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", True)


def outcome(*tests, verdict="pass", refs=None):
    refs = [review.regression_ref(HEAD_REF, test) for test in (tests or (TEST,))] if refs is None else refs
    return VerifiedEngineeringOutcome("task-1", REPO, ISSUE, PR, HEAD, "independent-qa:1.1:2", {
        "source_reference": HEAD_REF, "evidence_refs": [HEAD_REF, *refs], "signal": "ordinary-pass",
        "failure_signature": "independent-qa-pass", "ecosystem": "python", "capability_kind": "full-test-suite",
        "severity": "low", "owner_agent": "independent-qa-workflow",
        "lesson_summary": "Independent QA verdict: pass.", "what_happened": "The full test suite ran.",
        "reusable_rule_proven": False}, qa_verdict=verdict, qa_evidence_id="qa-run:1.1:2")


class Change:
    """The two exact GitHub reads the review uses."""

    def __init__(self, *files):
        self.files = list(files) or [
            {"filename": "calc.py", "status": "modified", "patch": "-    return a\n+    return a + b\n"},
            {"filename": "tests/test_calc.py", "status": "modified", "patch": PATCH}]
        self.reads = []

    def read_pull(self, number):
        return {"number": number, "base": {"sha": BASE}, "body": "The worker says: a lesson!"}

    def read_base_comparison(self, base, head):
        self.reads.append((base, head))
        return {"status": "ahead", "files": self.files}


class Fake:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers) or [STATEMENT], []

    def __call__(self, _outcome, prompt):
        self.prompts.append(prompt)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer if type(answer) is str else json.dumps(answer)


def reviewing(fake, *, change=None, claim=lambda _: "claimed", metered=True):
    reviewer = review.LessonReviewer("automatic:fake-model", fake, tuple(AREAS), metered)
    return review.RuleReview(lambda: reviewer, change or Change(), claim)


# ------------------------------------------------------------------ one review
def test_an_accepted_review_names_a_test_that_qa_proved(tmp_path):
    fake, change = Fake(), Change()
    record = reviewing(fake, change=change)(outcome(), KEY)
    assert record["state"] == "accepted" and record["reviewer"] == "automatic:fake-model"
    assert record["regression_ref"] == review.regression_ref(HEAD_REF, TEST)
    assert record["statement"] == {k: v for k, v in STATEMENT.items() if k not in ("reusable", "test")}
    assert change.reads == [(BASE, HEAD)] and len(fake.prompts) == 1


def test_the_reviewer_sees_the_change_and_the_proven_tests_but_no_worker_prose():
    fake = Fake()
    reviewing(fake)(outcome(), KEY)
    (prompt,) = fake.prompts
    assert "return a + b" in prompt and TEST in prompt and all(area in prompt for area in AREAS)
    assert "a lesson!" not in prompt and "Independent QA verdict" not in prompt
    assert "test_old" not in json.loads(prompt[prompt.rindex("\n{\n"):])["proven_tests"]


@pytest.mark.parametrize("subject", [outcome(refs=[]), outcome(verdict="fail"), outcome(verdict=None),
                                     outcome(refs=[f"https://github.com/{REPO}/pull/1/commits/{HEAD}#regression-{'0' * 64}"])])
def test_without_regression_evidence_nobody_is_asked(subject):
    fake = Fake()
    assert reviewing(fake)(subject, KEY) is None and fake.prompts == []


@pytest.mark.parametrize("change", [
    Change({"filename": "calc.py", "status": "modified", "patch": "+x\n"}),  # the proven test is not in the change
    Change({"filename": "tests/test_calc.py", "status": "modified", "patch": PATCH},
           {"filename": "big.bin", "status": "added"}),  # GitHub showed no patch for one file
    Change({"filename": "tests/test_calc.py", "status": "modified", "patch": PATCH + "+x\n" * 100_000}),
    Change(*[{"filename": "tests/test_calc.py", "status": "modified", "patch": PATCH}] * 300),
    Change({"filename": "tests/test_calc.py", "status": "modified",
            "patch": "@@ class TestAdd:\n-    def test_adds(self):\n"}),
])
def test_insufficient_evidence_is_held_without_asking(change):
    fake = Fake()
    assert reviewing(fake, change=change)(outcome(), KEY) == {
        "state": "held", "reason": "review-evidence-insufficient", "base_sha": BASE}
    assert fake.prompts == []


def test_a_reviewer_may_find_no_reusable_rule():
    record = reviewing(Fake({"reusable": False}))(outcome(), KEY)
    assert record["state"] == "declined" and "statement" not in record


def changed(**fields):
    return {**STATEMENT, **fields}


@pytest.mark.parametrize("answer", [
    "not json", "[]", "null", '{"reusable": false, "reusable": true}',
    '{"reusable": true, "reusable": false}', {"reusable": True},
    {"reusable": False, "note": "x"}, {"reusable": 0},
    changed(extra="x"), changed(reusable="yes"),
    changed(test="tests/test_calc.py::test_old"),  # in the change, but never proven
    changed(test=review.regression_ref(HEAD_REF, TEST)),
    changed(area="Somewhere else"), changed(guardrail=""), changed(guardrail=" padded "),
    changed(guardrail="x" * 513), changed(what_happened="x" * 321), changed(root_cause="x" * 171),
    changed(guardrail="line\nbreak"), changed(guardrail="see https://example.com now"),
    changed(what_happened="It used ghp_" + "a" * 30), changed(what_happened=7),
    changed(supporting_cases=[]), changed(supporting_cases=["a; b"]), changed(supporting_cases="text"),
    changed(positive_tasks=STATEMENT["positive_tasks"][:1]), changed(hard_negative_tasks=[]),
    changed(positive_tasks=[{"task": "x", "keywords": []}] * 2),
    changed(positive_tasks=[{"task": "x", "keywords": ["y"], "id": "LL-1"}] * 2),
    changed(positive_tasks=[{**task, "id": "LL-1"} for task in STATEMENT["positive_tasks"]]),
    changed(hard_negative_tasks=STATEMENT["positive_tasks"]),  # a negative may not repeat a positive
])
def test_an_unusable_answer_is_never_a_review(answer):
    with pytest.raises(review.ReviewUnavailable, match="^review-answer-invalid$"):
        reviewing(Fake(answer))(outcome(), KEY)


def test_failures_name_only_a_finite_reason():
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-unavailable$") as caught:
        reviewing(Fake(RuntimeError("private provider text")))(outcome(), KEY)
    assert "private" not in str(caught.value) and caught.value.__cause__ is None
    broken = Change()
    broken.read_pull = lambda _: 1 / 0
    with pytest.raises(review.ReviewUnavailable, match="^review-evidence-unavailable$"):
        reviewing(Fake(), change=broken)(outcome(), KEY)


# ------------------------------------------------------------------ limits
def test_calls_are_counted_before_they_happen_spaced_and_limited(tmp_path):
    now = [datetime(2026, 12, 28, tzinfo=timezone.utc)]
    journal = FileTaskRequestJournal(str(tmp_path / "journal"), task_id="learning-staging", clock=lambda: now[0])
    fake = Fake(RuntimeError("down"))
    ask = reviewing(fake, claim=journal.claim_rule_review)
    for call in range(1, 6):
        with pytest.raises(review.ReviewUnavailable, match="^reviewer-unavailable$"):
            ask(outcome(), KEY)
        assert len(fake.prompts) == call
        if call == 5:
            break
        with pytest.raises(review.ReviewUnavailable, match="^review-retry-later$"):
            ask(outcome(), KEY)
        now[0] += timedelta(hours=1)
    assert ask(outcome(), KEY) == {"state": "held", "reason": "review-attempts-exhausted"}
    assert len(fake.prompts) == 5
    # Another event has its own count, and discovery never sees these entries.
    assert journal.claim_rule_review("ckr6-learning-v1:" + "e" * 64) == "claimed"
    assert journal.staged_learning_page() == ((), False)


def test_a_count_that_belongs_to_another_event_refuses_the_call(tmp_path):
    journal = FileTaskRequestJournal(str(tmp_path / "journal"), task_id="learning-staging")
    assert journal.claim_rule_review(KEY) == "claimed"
    (entry,) = (tmp_path / "journal").glob("rule-review-*.json")
    entry.write_text(entry.read_text().replace("d" * 64, "e" * 64))
    with pytest.raises(Exception, match="^journal-entry-corrupt$"):
        journal.claim_rule_review(KEY)


def test_a_damaged_count_refuses_the_call(tmp_path):
    journal = FileTaskRequestJournal(str(tmp_path / "journal"), task_id="learning-staging")
    assert journal.claim_rule_review(KEY) == "claimed"
    (entry,) = (tmp_path / "journal").glob("rule-review-*.json")
    entry.write_text("{}")
    with pytest.raises(Exception, match="^journal-entry-corrupt$"):
        journal.claim_rule_review(KEY)
    fake = Fake()
    with pytest.raises(review.ReviewUnavailable, match="^review-evidence-unavailable$"):
        reviewing(fake, claim=journal.claim_rule_review)(outcome(), KEY)
    assert fake.prompts == []


# ------------------------------------------------------------------ host configuration
PROVIDER = {"base_url": "https://reviewer.example", "wire": "anthropic-messages", "model": "review-model-2"}


@pytest.fixture
def owner(tmp_path):
    folder = tmp_path / "owner"
    folder.mkdir(mode=0o700)
    (folder / "credential").write_text("review-credential\n")
    (folder / "credential").chmod(0o600)

    def install(**fields):
        value = {"schema": review.SCHEMA, "areas": AREAS, "provider": PROVIDER,
                 "credential_file": str(folder / "credential"), **fields}
        path = folder / "reviewer.json"
        path.write_text(json.dumps({k: v for k, v in value.items() if v is not None}))
        path.chmod(0o600)
        return {review.REVIEWER_ENV: str(path), "ANTHROPIC_MODEL": "worker-model-1", "ANTHROPIC_API_KEY": "worker-key"}

    install.folder = folder
    return install


def test_automatic_review_is_the_default_and_uses_its_own_model_and_credential(owner):
    built = []

    class Backend:
        def complete(self, prompt):
            return prompt.upper()

    reviewer = review.load_reviewer(owner(), backend=lambda *a: built.append(a) or Backend())
    assert reviewer.identity == "automatic:review-model-2" and reviewer.metered is True
    assert reviewer.answer(outcome(), "hello") == "HELLO"
    ((settings, credential),) = built
    assert (settings.model, settings.base_url, credential) == (
        "review-model-2", "https://reviewer.example", "review-credential")


def test_the_default_backend_is_the_existing_provider_client(owner):
    from agent_os_execution_service.ckr6_model_gateway.provider import HttpProviderBackend

    reviewer = review.load_reviewer(owner())
    assert type(reviewer.answer.__closure__[0].cell_contents) is HttpProviderBackend


@pytest.mark.parametrize("env", [{"ANTHROPIC_API_KEY": "review-credential"},
                                 {"CLAUDE_CODE_OAUTH_TOKEN": "review-credential"},
                                 {"CLAUDE_CODE_OAUTH_TOKEN": "review-credential\n"},
                                 {"ANTHROPIC_API_KEY": " review-credential "},
                                 {"ANTHROPIC_MODEL": "review-model-2"}, {"ANTHROPIC_MODEL": ""}])
def test_a_reviewer_that_is_not_independent_of_the_worker_is_refused(owner, env):
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-not-independent$"):
        review.load_reviewer({**owner(), **env})


OPUS = "claude-opus-5-6"


@pytest.mark.parametrize("worker, reviewer", [
    (OPUS, OPUS), (OPUS, "Claude-Opus-5-6"), (OPUS, f" {OPUS}"), (OPUS, f"{OPUS}\t"),
    (OPUS, "opus"), ("opus", OPUS), ("opus", "sonnet"), ("default", "claude-sonnet-5-6"), (OPUS, "best"),
    (OPUS, f"{OPUS}[1m]"), (OPUS, f"us.anthropic.{OPUS}"), (OPUS, f"us.anthropic.{OPUS}-v1:0"),
    (OPUS, f"anthropic/{OPUS}"), (OPUS, f"{OPUS}@20261001"), (OPUS, f"{OPUS}-20261001"), (OPUS, "opus-5.6"),
    (OPUS, "claude-opus-latest"), (OPUS, "claude-sonnet-5-latest"), (OPUS, "claude_opus_5_6"),
    (f"us.anthropic.{OPUS}-v1:0", f"vertex/{OPUS}@20261001"),  # both dressed up differently
    (f"us.anthropic.{OPUS}", f"eu.anthropic.{OPUS}"), (f"{OPUS}-20261001", f"{OPUS}-20270101"),
    (OPUS, f"{OPUS}-fast"), (f"{OPUS}-fast", OPUS),  # one name inside the other
    (OPUS, "claude-\u043epus-5-6"),  # a Cyrillic letter that looks the same
])
def test_another_name_for_the_workers_model_is_not_another_model(owner, worker, reviewer):
    env = {**owner(provider={**PROVIDER, "model": reviewer}), "ANTHROPIC_MODEL": worker}
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-not-independent$"):
        review.load_reviewer(env, backend=lambda *_: None)  # the real client refuses some of these even earlier


@pytest.mark.parametrize("worker, reviewer", [
    (OPUS, "claude-sonnet-5-6"), (OPUS, "claude-opus-5-5"), (f"us.anthropic.{OPUS}-v1:0", "claude-haiku-5-5"),
    (f"{OPUS}[1m]", "gpt-4.1"), (OPUS, "Claude-Sonnet-5-6"), (f"{OPUS}\n", " claude-sonnet-5-6"),
    (f"anthropic/{OPUS}", "anthropic/claude-sonnet-5-6"),
])
def test_a_really_different_full_model_name_is_accepted(owner, worker, reviewer):
    env = {**owner(provider={**PROVIDER, "model": reviewer}), "ANTHROPIC_MODEL": worker}
    assert review.load_reviewer(env, backend=lambda *_: None).identity == f"automatic:{reviewer}"


@pytest.mark.parametrize("fields", [
    {"schema": "other"}, {"mode": "auto"}, {"extra": 1}, {"areas": []}, {"areas": None}, {"areas": ["a", "a"]},
    {"provider": None}, {"provider": {**PROVIDER, "base_url": "http://reviewer.example"}},
    {"provider": {**PROVIDER, "model": None}}, {"provider": {**PROVIDER, "wire": "agent-os-v1", "model": None}},
    {"credential_file": None}, {"credential_file": "relative"}, {"credential_file": "/nonexistent/credential"},
    {"mode": "manual"}, {"mode": "none"},  # these modes must not carry a provider
])
def test_an_invalid_configuration_never_falls_back(owner, fields):
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-configuration-invalid$"):
        review.load_reviewer(owner(**fields))


def test_an_unset_missing_or_writable_configuration_is_refused(owner):
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-not-configured$"):
        review.load_reviewer({})
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-configuration-invalid$"):
        review.load_reviewer({review.REVIEWER_ENV: ""})
    env = owner()
    (owner.folder / "reviewer.json").chmod(0o666)
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-configuration-invalid$"):
        review.load_reviewer(env)
    env = owner()
    (owner.folder / "credential").chmod(0o644)
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-configuration-invalid$"):
        review.load_reviewer(env)


def test_the_owner_can_review_by_hand(owner):
    reviews = owner.folder / "reviews"
    reviews.mkdir(mode=0o700)
    env = owner(mode="manual", provider=None, credential_file=None, reviews_dir=str(reviews))
    reviewer = review.load_reviewer(env)
    assert reviewer.identity == "manual" and reviewer.metered is False
    ask = review.RuleReview(lambda: reviewer, Change(), lambda _: 1 / 0)
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-unavailable$"):
        ask(outcome(), KEY)
    (reviews / f"pr-{PR}-{HEAD}.json").write_text(json.dumps(STATEMENT))
    assert ask(outcome(), KEY)["state"] == "accepted"
    (reviews / f"pr-{PR}-{HEAD}.json").chmod(0o666)
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-unavailable$"):
        ask(outcome(), KEY)


def test_the_owner_can_switch_lesson_review_off(owner):
    assert review.load_reviewer(owner(mode="none", provider=None, credential_file=None, areas=None)) is None
    assert review.RuleReview(lambda: None, Change(), lambda _: 1 / 0)(outcome(), KEY) is None


# ------------------------------------------------------------------ the governed learning intake
def learn(tmp_path, fake, *, subject=None, change=None, existing=lambda: ([], True), service=None):
    if service is None:
        service, _, _ = build(tmp_path)
    service.transport = change or Change()
    subject = subject or outcome()
    reviewer = review.LessonReviewer("automatic:fake-model", fake, tuple(AREAS), True)
    host = service.host(read_verified_learning_outcome=lambda _: subject, read_existing_lessons=existing,
                        load_lesson_reviewer=lambda: reviewer)
    return service, host.after_verified_qa(meta())


def test_a_reviewed_fix_becomes_one_publishable_candidate(tmp_path):
    service, status = learn(tmp_path, Fake())
    (record,) = staged(service)
    assert status == "learning-proposal-staged" and len(publishable(service)) == 1
    assert record["decision"]["label"] == NEW_LESSON_CANDIDATE
    assert record["rule_review"]["state"] == "accepted"
    draft = record["outcome"]["lesson_proposal"]["catalog_entry_draft"]["properties"]
    assert draft["Guardrail"] == STATEMENT["guardrail"] and draft["Learning Type"] == "QA feedback"
    assert record["publication_authorized"] is False and record["activation_authorized"] is False


def test_a_replay_reuses_the_stored_review_and_asks_nobody(tmp_path):
    fake = Fake(STATEMENT, changed(guardrail="A different sentence that would conflict on replay."))
    service, _ = learn(tmp_path, fake)
    before = staged(service)
    assert learn(tmp_path, fake, service=service)[1] == "learning-event-already-staged"
    assert len(fake.prompts) == 1 and staged(service) == before


def test_a_declined_review_is_recorded_once_as_no_lesson(tmp_path):
    fake = Fake({"reusable": False})
    service, status = learn(tmp_path, fake)
    (record,) = staged(service)
    assert status == "learning-outcome-recorded" and record["decision"]["label"] == NO_LESSON_WARRANTED
    assert learn(tmp_path, fake, service=service)[1] == "learning-event-already-staged" and len(fake.prompts) == 1


def test_insufficient_evidence_is_held_not_called_worthless(tmp_path):
    service, status = learn(tmp_path, Fake(), change=Change({"filename": "a", "status": "modified", "patch": "+x"}))
    (record,) = staged(service)
    assert status == "learning-outcome-recorded" and record["decision"]["label"] == HOLD
    assert record["outcome"]["reason_codes"] == ["review-evidence-insufficient"] and publishable(service) == []


def test_an_unavailable_reviewer_stages_nothing_and_can_recover(tmp_path):
    from agent_os_execution_service.ckr6_production.assignment_completion import _STAGED_LEARNING

    def missing():
        raise review.ReviewUnavailable("reviewer-configuration-invalid")

    service, _, _ = build(tmp_path)
    service.transport = Change()
    host = service.host(read_verified_learning_outcome=lambda _: outcome(),
                        read_existing_lessons=lambda: ([], True), load_lesson_reviewer=missing)
    status = host.after_verified_qa(meta())
    assert status == "learning-review-unavailable:reviewer-configuration-invalid" and status not in _STAGED_LEARNING
    assert staged(service) == []
    assert learn(tmp_path, Fake(), service=service)[1] == "learning-proposal-staged"


def test_without_a_configured_reviewer_the_outcome_is_held_once_and_never_publishable(tmp_path):
    service, _, _ = build(tmp_path)
    service.transport = Change()
    host = service.host(read_verified_learning_outcome=lambda _: outcome(), read_existing_lessons=lambda: ([], True),
                        load_lesson_reviewer=lambda: review.load_reviewer({}))
    assert host.after_verified_qa(meta()) == "learning-outcome-recorded"
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    (record,) = staged(service)
    assert record["decision"]["label"] == HOLD and publishable(service) == []
    assert record["outcome"]["reason_codes"] == ["reviewer-not-configured"] and service.transport.reads == []


def test_a_duplicate_of_a_known_lesson_is_not_published(tmp_path):
    existing = {"lesson_id": "LL-7", "source_revision": "2026-12-01T00:00:00.000Z",
                "title": STATEMENT["lesson_summary"], "what_to_do_next_time": STATEMENT["what_to_do_next_time"],
                "guardrail": STATEMENT["guardrail"], "canonical_github_refs": [f"https://github.com/{REPO}/pull/{PR}"]}
    service, _ = learn(tmp_path, Fake(), existing=lambda: ([existing], True))
    assert publishable(service) == []


def test_evidence_that_changes_during_the_review_stages_nothing(tmp_path):
    service, _, _ = build(tmp_path)
    service.transport, current = Change(), [outcome()]

    def answer(_outcome, _prompt):
        current[0] = replace(current[0], event_id="independent-qa:9.1:9")
        return json.dumps(STATEMENT)

    reviewer = review.LessonReviewer("automatic:fake-model", answer, tuple(AREAS), True)
    host = service.host(read_verified_learning_outcome=lambda _: current[0],
                        read_existing_lessons=lambda: ([], True), load_lesson_reviewer=lambda: reviewer)
    assert host.after_verified_qa(meta()) == "learning-evidence-changed" and staged(service) == []


def test_a_stored_review_for_other_evidence_is_refused(tmp_path):
    record = reviewing(Fake())(outcome(), KEY)
    with pytest.raises(ValueError):
        review.reviewed_candidate(outcome("tests/test_calc.py::test_other"), record)
    assert review.reviewed_candidate(outcome(), record)["reusable_rule_proven"] is True
    with pytest.raises(ValueError, match="^rule-review-invalid$"):
        review.reviewed_candidate(outcome(), {**record, "state": "declined"})


def test_only_a_host_with_a_qa_reader_may_install_a_reviewer(tmp_path):
    service, _, _ = build(tmp_path)
    with pytest.raises(ValueError, match="learning-reviewer-composition-invalid"):
        service.host(load_lesson_reviewer=lambda: None)


def test_the_staged_review_carries_no_test_name_or_prompt(tmp_path):
    service, _ = learn(tmp_path, Fake())
    text = json.dumps(list(staged_records(service).values()))
    assert "test_adds" not in text and "return a + b" not in text


# PR #4515 mutation evidence: direct contract tests for independently owned
# reviewer configuration. Diagnostic strings inside caught ValueError are not
# an external contract; exact accepted-candidate fields and trust checks are.
def test_mutation_duplicate_owner_json_key_is_rejected(owner):
    env = owner()
    path = owner.folder / "reviewer.json"
    raw = path.read_text()
    path.write_text('{"schema": ' + json.dumps(review.SCHEMA) + ',' + raw[1:])
    with pytest.raises(review.ReviewUnavailable, match="^reviewer-configuration-invalid$"):
        review.load_reviewer(env, backend=lambda *_: None)


@pytest.mark.parametrize("number,allowed", [(1, True), (50, True), (51, False)])
def test_mutation_area_count_includes_both_bounds(owner, number, allowed):
    env = owner(areas=[f"Area-{i}" for i in range(number)])
    if allowed:
        reviewer = review.load_reviewer(env, backend=lambda *_: None)
        assert len(reviewer.areas) == number
    else:
        with pytest.raises(review.ReviewUnavailable, match="^reviewer-configuration-invalid$"):
            review.load_reviewer(env, backend=lambda *_: None)


@pytest.mark.parametrize("length,allowed", [(100, True), (101, False)])
def test_mutation_area_text_has_an_exact_maximum(owner, length, allowed):
    env = owner(areas=["x" * length])
    if allowed:
        reviewer = review.load_reviewer(env, backend=lambda *_: None)
        assert reviewer.areas == ("x" * length,)
    else:
        with pytest.raises(review.ReviewUnavailable, match="^reviewer-configuration-invalid$"):
            review.load_reviewer(env, backend=lambda *_: None)


def test_mutation_accepted_reviewer_metadata_is_exactly_preserved():
    ref = review.regression_ref(HEAD_REF, TEST)
    statement = {key: value for key, value in STATEMENT.items()
                 if key not in ("reusable", "test")}
    candidate = review.reviewed_candidate(outcome(), {
        "state": "accepted", "regression_ref": ref, "statement": statement,
    })
    assert candidate["signal"] == "substantive-review-finding"
    assert candidate["capability_kind"] == "reviewed-regression"
    assert candidate["failure_signature"] == ref.rsplit("#", 1)[1]
    assert candidate["severity"] == "medium"
    assert candidate["owner_agent"] == "independent-lesson-review"
    assert candidate["permanent_regression_ref"] == ref
    assert candidate["reusable_rule_proven"] is True
    assert candidate["root_cause_or_diagnosis"] == statement["root_cause"]
