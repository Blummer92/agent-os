"""Hosted CI-only QA-v2 issuer/store qualification.

The world and key here are synthetic disposable fixtures. None of these
tests proves a deployed independent issuer or a runner-independent store.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
from types import SimpleNamespace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agent_os_execution_service.ckr6_production.protected_state import ProtectedStateBlocked
from agent_os_execution_service.ckr6_production.qa_attestation import AuthenticatedQAOutcomeReader
from agent_os_execution_service.ckr6_production.qa_producer import (
    ProtectedQARecordStore, attest_independent_qa, qa_outcome_reader,
)
from scripts.agent_os_notion_lessons_write.qa_v2_assignment_readback import (
    resolve_verified_qa_for_pr,
)

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
TASK = "owner-approved-qa-fixture"
PR = 4192
ISSUE = 4267
WORKFLOW = 314
JOB_NAME = "Independent QA"
RUN = 9001
ATTEMPT = 1
JOB = 8001
KEY = b"synthetic-test-only-qa-key-32-bytes!!"
REF = f"https://github.com/{REPO}/pull/{PR}/commits/{HEAD}"


def state():
    # Match CKR5's existing ordinary-pass producer envelope (the same
    # authoritative semantics as the independent QA workflow's assessment).
    # An ordinary pass proves no reusable rule and must never create a lesson.
    candidate = {
        "source_reference": REF,
        "evidence_refs": [REF],
        "signal": "ordinary-pass",
        "failure_signature": "independent-qa-pass",
        "ecosystem": "python",
        "capability_kind": "full-test-suite",
        "lesson_summary": "Synthetic independent QA pass",
        "what_happened": "The synthetic QA suite completed without a proven reusable rule.",
        "severity": "low",
        "owner_agent": "independent-qa-workflow",
        "reusable_rule_proven": False,
    }
    return {
        "head": HEAD,
        "run": {
            "id": RUN, "workflow_id": WORKFLOW,
            "run_attempt": ATTEMPT, "head_sha": HEAD,
            "status": "completed", "conclusion": "success",
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
        },
        "job": {
            "id": JOB, "run_id": RUN, "head_sha": HEAD,
            "name": JOB_NAME, "status": "completed", "conclusion": "success",
        },
        "authorized": {
            "assignment_id": TASK, "repository": REPO,
            "issue_number": ISSUE, "pr_number": PR, "head_sha": HEAD,
        },
        "issue": ISSUE,
        "assessment": {
            "assignment_id": TASK, "repository": REPO,
            "issue_number": ISSUE, "pr_number": PR, "head_sha": HEAD,
            "qa_run_id": RUN, "qa_job_id": JOB,
            "finding_candidate": candidate,
            "qualified": True, "verdict": "pass",
        },
    }


def ports(world):
    return {
        "read_run": lambda _: deepcopy(world["run"]),
        "read_job": lambda _: deepcopy(world["job"]),
        "read_current_head": lambda _: world["head"],
        "read_authorized_task": lambda _: deepcopy(world["authorized"]),
        "read_live_linked_issue": lambda _: world["issue"],
    }


def attest(store, world, *, pr=PR):
    return attest_independent_qa(
        store=store, task_id=TASK, repository=REPO,
        pr_number=pr, head_sha=HEAD, qa_run_id=RUN,
        qa_run_attempt=ATTEMPT, qa_job_id=JOB,
        trusted_workflow_id=WORKFLOW, trusted_job_name=JOB_NAME,
        read_assessment=lambda _: deepcopy(world["assessment"]),
        signing_key=KEY, **ports(world),
    )


def reader(store, world, *, key=KEY):
    def read_qualified_dispatch_run(*, run_id, pr_number, head_sha):
        if (run_id, pr_number, head_sha) != (
                world["run"]["id"], world["authorized"]["pr_number"],
                world["run"]["head_sha"]):
            return None
        return {**deepcopy(world["run"]), "event": "workflow_dispatch"}

    return qa_outcome_reader(
        store, qa_key=key, trusted_workflow_id=WORKFLOW,
        trusted_job_name=JOB_NAME, expected_repository=REPO,
        read_qualified_dispatch_run=read_qualified_dispatch_run,
        **ports(world),
    )


@pytest.fixture
def qualified(tmp_path):
    db_dir = tmp_path / "protected-qa"
    db_dir.mkdir(mode=0o700)
    store = ProtectedQARecordStore(db_dir / "qa.sqlite")
    store.bootstrap()
    world = state()
    result = attest(store, world)
    assert result.state == "qa-attested"
    return store, world


def _bridge(store, world, *, assignment=None, qa=None, pr=PR, head=HEAD):
    lookup = assignment if assignment is not None else lambda _pr, _head: TASK
    verified = qa if qa is not None else reader(store, world)
    return resolve_verified_qa_for_pr(
        pr, head, read_assignment_for_pr=lookup, qa_reader=verified,
    )


def test_positive_signed_qa_v2_reader_binds_exact_task_and_head(qualified):
    store, world = qualified
    result = _bridge(store, world)
    assert result is not None
    assert result.assignment_id == TASK
    assert result.repository == REPO
    assert result.issue_number == ISSUE
    assert result.pr_number == PR
    assert result.head_sha == HEAD
    assert result.qa_verdict == "pass"
    assert result.qa_evidence_id == f"qa-run:{RUN}.{ATTEMPT}:{JOB}"


def test_positive_read_only_probe_does_not_create_a_second_signed_record(qualified):
    store, world = qualified
    before = store.get(TASK, HEAD)
    assert _bridge(store, world) is not None
    assert _bridge(store, world) is not None
    assert store.get(TASK, HEAD) == before


def test_positive_reopen_same_store_preserves_authentic_outcome(qualified):
    store, world = qualified
    # Destroying and reconstructing both ports mirrors restart at the same
    # durable path, not separate isolated runners.
    reopened = ProtectedQARecordStore(store._file)
    assert reopened is not store
    assert _bridge(reopened, world) is not None
    assert reopened.get(TASK, HEAD) == store.get(TASK, HEAD)


def test_positive_second_python_process_can_verify_persisted_record(qualified):
    store, world = qualified
    script = """
import json, sys
from agent_os_execution_service.ckr6_production.qa_producer import (
    ProtectedQARecordStore, qa_outcome_reader)
db, world_data = sys.argv[1], json.loads(sys.argv[2])
store = ProtectedQARecordStore(db)
outcome = qa_outcome_reader(
    store,
    qa_key=b"synthetic-test-only-qa-key-32-bytes!!",
    trusted_workflow_id=314,
    trusted_job_name="Independent QA",
    expected_repository="Blummer92/agent-os",
    read_run=lambda _: world_data["run"],
    read_job=lambda _: world_data["job"],
    read_current_head=lambda _: world_data["head"],
    read_authorized_task=lambda _: world_data["authorized"],
    read_live_linked_issue=lambda _: world_data["issue"],
    read_qualified_dispatch_run=lambda *, run_id, pr_number, head_sha: (
        {**world_data["run"], "event": "workflow_dispatch"}
        if (run_id, pr_number, head_sha) == (9001, 4192, "a" * 40) else None),
)("owner-approved-qa-fixture")
assert outcome is not None and outcome.qa_verdict == "pass"
print("independent-process-qa-v2-authenticated")
"""
    # The root aggregate uses source-path injection in its pytest process,
    # not an editable install. A child Python process needs the package's
    # checkout path explicitly; preserving the existing PYTHONPATH also keeps
    # the subprocess environment faithful to the invoking CI runner.
    package_src = Path(__file__).resolve().parents[1] / "08_Tooling/agent-os-execution-service/src"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(package_src), env.get("PYTHONPATH", "")) if part
    )
    run = subprocess.run(
        [sys.executable, "-c", script, str(store._file), json.dumps(world)],
        capture_output=True, text=True, timeout=25, check=False, env=env,
    )
    assert run.returncode == 0, run.stderr[-3000:]
    assert run.stdout.strip() == "independent-process-qa-v2-authenticated"


def test_positive_identical_replay_is_insert_once(qualified):
    store, world = qualified
    assert attest(store, world).state == "qa-already-attested"
    assert _bridge(store, world) is not None


def test_negative_missing_protected_reader_always_refuses(qualified):
    store, world = qualified
    assert resolve_verified_qa_for_pr(PR, HEAD) is None
    assert resolve_verified_qa_for_pr(
        PR, HEAD, read_assignment_for_pr=lambda *_: TASK,
    ) is None
    assert resolve_verified_qa_for_pr(
        PR, HEAD, qa_reader=reader(store, world),
    ) is None


@pytest.mark.parametrize("task", [None, "", "bad task", "other-assign", 13])
def test_negative_untrusted_assignment_lookup_refused(qualified, task):
    store, world = qualified
    assert _bridge(store, world, assignment=lambda *_: task) is None


@pytest.mark.parametrize(("pr", "head"), [
    (0, HEAD), (True, HEAD), (10_000_000, HEAD),
    (PR, "b" * 40), (PR, "G" * 40), (PR, 99),
])
def test_negative_malformed_or_wrong_head_rejected(qualified, pr, head):
    store, world = qualified
    assert _bridge(store, world, pr=pr, head=head) is None


@pytest.mark.parametrize(("key", "value"), [
    ("head", "b" * 40),
    ("issue", 9000),
])
def test_negative_live_currentness_or_issue_mismatch(qualified, key, value):
    store, world = qualified
    world[key] = value
    assert _bridge(store, world) is None


def test_negative_revoked_owner_grant_refused_after_signing(qualified):
    store, world = qualified
    world["authorized"]["issue_number"] = ISSUE + 1
    assert _bridge(store, world) is None


@pytest.mark.parametrize(("segment", "key", "value"), [
    ("run", "conclusion", "failure"),
    ("run", "run_attempt", 2),
    ("run", "workflow_id", 1),
    ("job", "conclusion", "cancelled"),
    ("job", "name", "Implementation Worker"),
    ("job", "head_sha", "b" * 40),
])
def test_negative_changed_qa_run_or_job_refused(qualified, segment, key, value):
    store, world = qualified
    world[segment][key] = value
    assert _bridge(store, world) is None


def test_negative_wrong_signing_secret_cannot_authenticate(qualified):
    store, world = qualified
    assert _bridge(store, world, qa=reader(store, world, key=b"Y" * 32)) is None


def test_negative_tampered_signed_payload_refused_even_with_valid_storage_shape(tmp_path):
    db_dir = tmp_path / "tampered"
    db_dir.mkdir(mode=0o700)
    store = ProtectedQARecordStore(db_dir / "qa.sqlite")
    store.bootstrap()
    world = state()
    # A syntactically well-formed but unverifiable MAC is not independent QA.
    from agent_os_execution_service.ckr6_production.qa_attestation import sign_independent_qa_result
    signed = sign_independent_qa_result(
        task_id=TASK, repository=REPO, issue_number=ISSUE, pr_number=PR,
        head_sha=HEAD, event_id="independent-qa:9001.1:8001",
        candidate=deepcopy(world["assessment"]["finding_candidate"]),
        qa_run_id=RUN, qa_run_attempt=ATTEMPT, qa_job_id=JOB,
        trusted_workflow_id=WORKFLOW, trusted_job_name=JOB_NAME,
        read_independent_assessment=lambda _: deepcopy(world["assessment"]),
        signing_key=KEY, **ports(world),
    )
    signed["mac"] = "0" * 64
    assert store.put(signed) is True
    assert _bridge(store, world) is None


def test_negative_conflicting_replay_fails_without_replacing_original(qualified):
    store, world = qualified
    before = store.get(TASK, HEAD)
    world["assessment"]["verdict"] = "fail"
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-record-conflict"):
        attest(store, world)
    assert store.get(TASK, HEAD) == before


def test_negative_issuer_lookup_drift_is_refused(qualified):
    store, world = qualified
    lookups = iter((TASK, "another-task"))
    assert _bridge(store, world, assignment=lambda *_: next(lookups)) is None


def test_negative_reader_disappearance_is_refused(qualified):
    store, world = qualified
    missing = ProtectedQARecordStore(store._file.parent / "missing.sqlite")
    assert _bridge(missing, world) is None


def test_negative_separate_runner_local_stores_cannot_prove_global_insert_once(tmp_path):
    world = state()
    accepted = []
    for side in ("runner-a", "runner-b"):
        directory = tmp_path / side
        directory.mkdir(mode=0o700)
        store = ProtectedQARecordStore(directory / "qa.sqlite")
        store.bootstrap()
        accepted.append(attest(store, world).state)
    assert accepted == ["qa-attested", "qa-attested"]
    # This is the required counterexample, not a successful durable-state
    # qualification across independent GitHub-hosted runs.


# Regression controls from PR #4422's first hosted 57-mutant campaign:
# These deliberately observe whether a protected port was invoked, not only
# whether the eventual result was None. A forged reader must never be reached
# on malformed admission inputs.


def _custom_pr_fixture(tmp_path, pr):
    home = tmp_path / f"qa-pr-{pr}"
    home.mkdir(mode=0o700)
    protected = ProtectedQARecordStore(home / "qa.sqlite")
    protected.bootstrap()
    world = state()
    world["authorized"]["pr_number"] = pr
    world["assessment"]["pr_number"] = pr
    world["assessment"]["finding_candidate"]["evidence_refs"] = [
        f"https://github.com/{REPO}/pull/{pr}/commits/{HEAD}",
    ]
    assert attest(protected, world, pr=pr).state == "qa-attested"
    return protected, world


@pytest.mark.parametrize("pr", [1, 9_999_999])
def test_positive_legal_pr_boundary_and_both_exact_assignment_lookups(tmp_path, pr):
    protected, world = _custom_pr_fixture(tmp_path, pr)
    calls = []

    def lookup(number, sha):
        calls.append((number, sha))
        assert number == pr and sha == HEAD
        return TASK

    outcome = resolve_verified_qa_for_pr(
        pr, HEAD, read_assignment_for_pr=lookup,
        qa_reader=reader(protected, world),
    )
    assert outcome is not None
    assert outcome.pr_number == pr and outcome.assignment_id == TASK
    assert calls == [(pr, HEAD), (pr, HEAD)]


@pytest.mark.parametrize(("number", "head"), [
    (0, HEAD), (True, HEAD), (10_000_000, HEAD),
    (PR, "G" * 40), (PR, 13), ("4192", HEAD),
])
def test_negative_invalid_pr_or_sha_cannot_reach_assignment_lookup(
    qualified, number, head,
):
    protected, world = qualified
    calls = []

    def lookup(_number, _head):
        calls.append((_number, _head))
        return TASK

    assert resolve_verified_qa_for_pr(
        number, head, read_assignment_for_pr=lookup,
        qa_reader=reader(protected, world),
    ) is None
    assert calls == []


def test_negative_non_authentic_reader_cannot_reach_assignment_lookup(qualified):
    protected, world = qualified
    legitimate = reader(protected, world)(TASK)
    assert legitimate is not None
    calls = []

    def lookup(_number, _head):
        calls.append((_number, _head))
        return TASK

    # Callable returns the correct type and content, but is not the
    # canonical protected reader itself. Constructor injection is refused.
    fake_reader = lambda task: legitimate
    assert resolve_verified_qa_for_pr(
        PR, HEAD, read_assignment_for_pr=lookup, qa_reader=fake_reader,
    ) is None
    assert calls == []


def test_negative_malformed_assignment_is_never_passed_to_signed_reader(
    qualified, monkeypatch,
):
    protected, world = qualified
    reached = []

    def monitored(self, assignment):
        reached.append(assignment)
        return None

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", monitored)
    assert resolve_verified_qa_for_pr(
        PR, HEAD, read_assignment_for_pr=lambda *_: "invalid task id",
        qa_reader=reader(protected, world),
    ) is None
    assert reached == []


@pytest.mark.parametrize(("changed", "value"), [
    ("assignment_id", "other-authorized-task"),
    ("repository", "other-owner/agent-os"),
])
def test_negative_independently_verified_identity_must_match_adapter_binding(
    qualified, monkeypatch, changed, value,
):
    protected, world = qualified
    outcome = reader(protected, world)(TASK)
    assert outcome is not None

    def return_mismatched(self, task):
        assert task == TASK
        return replace(outcome, **{changed: value})

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", return_mismatched)
    assert _bridge(protected, world) is None


def test_negative_reader_must_return_exact_canonical_outcome_type(
    qualified, monkeypatch,
):
    protected, world = qualified
    outcome = reader(protected, world)(TASK)
    assert outcome is not None
    substitute = SimpleNamespace(**asdict(outcome))
    assert substitute.repository == REPO and substitute.head_sha == HEAD

    monkeypatch.setattr(
        AuthenticatedQAOutcomeReader, "__call__", lambda self, task: substitute,
    )
    assert _bridge(protected, world) is None


def test_negative_second_qa_read_rejects_untyped_equal_comparator(
    qualified, monkeypatch,
):
    protected, world = qualified
    outcome = reader(protected, world)(TASK)
    assert outcome is not None

    class UnverifiedButEqual:
        def __eq__(self, other):
            return True

    observations = iter((outcome, UnverifiedButEqual()))

    def changing(self, task):
        assert task == TASK
        return next(observations)

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", changing)
    assert _bridge(protected, world) is None



# Situational QA (ChatGPT): temporal and object-alias adversarial scenarios.
# These use only disposable signed fixtures and never contact a live issuer.
# A test named "negative" expects a fail-closed refusal, not a live attack.


def test_negative_situational_cached_qa_outcome_mutates_between_reads(
    qualified, monkeypatch,
):
    """A second observation returning the same mutable object must not hide drift."""
    protected, world = qualified
    saved = reader(protected, world)(TASK)
    assert saved is not None
    before = deepcopy(saved.candidate)
    call_count = 0

    def cached(self, assignment):
        nonlocal call_count
        assert assignment == TASK
        call_count += 1
        if call_count == 2:
            saved.candidate["reusable_rule_proven"] = True
        return saved

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", cached)
    assert _bridge(protected, world) is None
    assert saved.candidate != before
    assert call_count == 2


def test_positive_situational_returned_evidence_detaches_reader_cache(
    qualified, monkeypatch,
):
    """A downstream consumer cannot mutate the protected reader's observation."""
    protected, world = qualified
    cached = reader(protected, world)(TASK)
    assert cached is not None
    original_candidate = deepcopy(cached.candidate)
    monkeypatch.setattr(
        AuthenticatedQAOutcomeReader, "__call__", lambda self, task: cached,
    )
    received = _bridge(protected, world)
    assert received is not None
    assert received == cached
    # Mutate the originally returned reader object after adapter completion.
    cached.candidate["new-lesson-override"] = "unverified"
    assert received.candidate == original_candidate


@pytest.mark.parametrize(("changed_section", "field", "untrusted_value"), [
    ("job", "conclusion", "cancelled"),
    ("job", "head_sha", "b" * 40),
    ("run", "workflow_id", WORKFLOW + 1),
    ("authorized", "issue_number", ISSUE + 1),
])
def test_negative_situational_live_provenance_revoked_between_readers(
    qualified, monkeypatch, changed_section, field, untrusted_value,
):
    """A previously valid signed record is no longer accepted after readback drift."""
    protected, world = qualified
    real_reader = AuthenticatedQAOutcomeReader.__call__
    calls = 0

    def flip_after_first(self, assignment):
        nonlocal calls
        calls += 1
        value = real_reader(self, assignment)
        if calls == 1:
            assert value is not None
            world[changed_section][field] = untrusted_value
        return value

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", flip_after_first)
    assert _bridge(protected, world) is None
    assert calls == 2


def test_negative_situational_head_changes_after_first_signed_read(
    qualified, monkeypatch,
):
    """Live PR head changes between authenticated observations."""
    protected, world = qualified
    original_reader = AuthenticatedQAOutcomeReader.__call__
    calls = 0

    def move_head(self, assignment):
        nonlocal calls
        calls += 1
        observed = original_reader(self, assignment)
        if calls == 1:
            assert observed is not None
            world["head"] = "b" * 40
        return observed

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", move_head)
    assert _bridge(protected, world) is None
    assert calls == 2


def test_negative_situational_store_disappears_after_first_signed_read(
    qualified, monkeypatch,
):
    """A valid first observation cannot substitute for a second missing record."""
    protected, world = qualified
    actual_reader = AuthenticatedQAOutcomeReader.__call__
    count = 0

    def disappearing(self, assignment):
        nonlocal count
        count += 1
        if count == 2:
            return None
        return actual_reader(self, assignment)

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", disappearing)
    assert _bridge(protected, world) is None
    assert count == 2


def test_negative_situational_valid_signature_with_failed_qa_verdict(tmp_path):
    """A signed negative QA verdict is still not a positive learning admission."""
    directory = tmp_path / "failed-qa"
    directory.mkdir(mode=0o700)
    protected = ProtectedQARecordStore(directory / "qa.sqlite")
    protected.bootstrap()
    world = state()
    world["assessment"]["verdict"] = "fail"
    assert attest(protected, world).state == "qa-attested"
    signed_failure = reader(protected, world)(TASK)
    assert signed_failure is not None and signed_failure.qa_verdict == "fail"
    assert _bridge(protected, world) is None


def test_positive_situational_replayed_same_signed_reader_snapshot(
    qualified, monkeypatch,
):
    """Stable cached outcome is permitted, but must never be shared by reference."""
    protected, world = qualified
    cached = reader(protected, world)(TASK)
    assert cached is not None
    calls = []

    def stable(self, assignment):
        calls.append(assignment)
        return cached

    monkeypatch.setattr(AuthenticatedQAOutcomeReader, "__call__", stable)
    observed = _bridge(protected, world)
    assert observed == cached
    assert calls == [TASK, TASK]
    assert observed is not cached



# P1/P2 integration qualification — source-level only. These scenarios
# deliberately use existing production classes and synthetic external ports.
# They do NOT establish a deployed issuer, durable transport, or publication.


def test_negative_pull_request_target_default_branch_sha_cannot_issue_qa_v2(
    tmp_path,
):
    """GitHub's pull_request_target run/job SHA is the base, not the PR head.

    Existing QA-v2 signer requires both QA run and job to bind the exact
    evaluated PR head. The current #4391 workflow cannot satisfy this as-is.
    """
    import pytest

    from agent_os_execution_service.ckr6_production.protected_state import (
        ProtectedStateBlocked,
    )

    directory = tmp_path / "qa-target-sha"
    directory.mkdir(mode=0o700)
    protected = ProtectedQARecordStore(directory / "qa.sqlite")
    protected.bootstrap()
    world = state()
    default_branch_sha = "b" * 40
    assert default_branch_sha != HEAD
    world["run"]["head_sha"] = default_branch_sha
    world["job"]["head_sha"] = default_branch_sha
    with pytest.raises((ValueError, ProtectedStateBlocked)):
        attest(protected, world)
    assert protected.get(TASK, HEAD) is None
    assert _bridge(protected, world) is None


def test_positive_signed_qa_v2_handoff_into_existing_ckr5_intake_without_write(
    qualified,
):
    """Real signer/reader -> new adapter -> existing CKR5 intake -> staged event.

    Simulates trusted ports only. A normal successful QA verdict is NOT
    sufficient to qualify a reusable lesson or authorize Notion publication.
    """
    from copy import deepcopy
    from agent_os_execution_service.ckr6_production.learning import (
        EngineeringLearningIntake, NEW_LESSON_CANDIDATE,
    )
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata

    protected, world = qualified
    staged = {}
    decisions = []

    def read_verified(task):
        assert task == TASK
        return _bridge(protected, world)

    def stage_once(key, record):
        assert key.startswith("ckr6-learning-v1:")
        assert record["publication_authorized"] is False
        assert record["activation_authorized"] is False
        decisions.append(deepcopy(record["decision"]))
        if key in staged:
            if staged[key] != record:
                raise RuntimeError("conflicting QA replay")
            return False
        staged[key] = deepcopy(record)
        return True

    metadata = TrustedTaskMetadata(
        task_id=TASK, repository=REPO, linked_issue_numbers=(ISSUE,),
        task_reference=f"https://github.com/{REPO}/issues/{ISSUE}",
    )
    intake = EngineeringLearningIntake(
        read_verified=read_verified,
        stage_once=stage_once,
        read_existing_lessons=lambda: ([], True),
    )
    assert intake.after_task(metadata) == "learning-outcome-recorded"
    assert len(staged) == 1 and len(decisions) == 1
    (record,) = staged.values()
    assert record["decision"]["label"] != NEW_LESSON_CANDIDATE
    assert record["outcome"]["lesson_proposal"] is None
    assert intake.after_task(metadata) == "learning-event-already-staged"
    assert len(staged) == 1
    assert protected.get(TASK, HEAD) is not None


def test_negative_protected_qa_unavailable_cannot_enter_ckr5_staging(
    qualified,
):
    """Missing issuer or broken assignment lookup cannot create a lesson."""
    from agent_os_execution_service.ckr6_production.learning import (
        EngineeringLearningIntake,
    )
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata

    protected, world = qualified
    writes = []
    metadata = TrustedTaskMetadata(
        task_id=TASK, repository=REPO, linked_issue_numbers=(ISSUE,),
        task_reference=f"https://github.com/{REPO}/issues/{ISSUE}",
    )
    intake = EngineeringLearningIntake(
        read_verified=lambda task: resolve_verified_qa_for_pr(
            PR, HEAD,
            read_assignment_for_pr=lambda *_: "wrong-owner-task",
            qa_reader=reader(protected, world),
        ),
        stage_once=lambda *args: writes.append(args) or True,
        read_existing_lessons=lambda: ([], True),
    )
    assert intake.after_task(metadata) == "learning-evidence-unavailable"
    assert writes == []


def test_negative_synthetic_successful_qa_with_untrusted_catalog_cannot_claim_novel(
    qualified,
):
    """An unsigned producer assertion cannot replace a complete catalog read."""
    from agent_os_execution_service.ckr6_production.learning import (
        EngineeringLearningIntake, NEW_LESSON_CANDIDATE,
    )
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata

    protected, world = qualified
    rows = []
    intake = EngineeringLearningIntake(
        read_verified=lambda _: _bridge(protected, world),
        stage_once=lambda key, value: rows.append((key, value)) or True,
        read_existing_lessons=lambda: ([], False),
    )
    meta = TrustedTaskMetadata(
        task_id=TASK, repository=REPO, linked_issue_numbers=(ISSUE,),
        task_reference=f"https://github.com/{REPO}/issues/{ISSUE}",
    )
    assert intake.after_task(meta) in {"learning-outcome-recorded", "learning-proposal-staged"}
    assert len(rows) == 1
    decision = rows[0][1]["decision"]["label"]
    assert decision != NEW_LESSON_CANDIDATE
    assert rows[0][1]["publication_authorized"] is False
