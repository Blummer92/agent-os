"""Learning handoff diagnostics: journal failures keep their finite code.

Regression coverage for the journal-trace H3 finding: ``after_task`` used to
collapse every journal failure (conflict, corrupt entry, oversized payload,
unreadable entry) into the identical ``learning-handoff-unavailable`` string,
discarding the finite ``JournalUnavailable`` code. Operators and the audit
log could not tell a benign replay conflict from journal corruption.

Also covers two mutation survivors from the same investigation:
- M2: a disabled config must refuse learning-reader composition.
- M3a: ``after_task`` with zero linked issues must stage nothing.
"""
from __future__ import annotations

import json
import os
import stat

import pytest

from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_production.journal import (
    FileTaskRequestJournal,
    JournalUnavailable,
)
from agent_os_execution_service.ckr6_production.learning import (
    EngineeringLearningIntake,
    VerifiedEngineeringOutcome,
)

from ckr_v2_fixtures import write_config

REPO = "Blummer92/agent-os"
HEAD = "a" * 40


def metadata(issues=(4026,)):
    return TrustedTaskMetadata(
        task_id="task-1",
        repository=REPO,
        linked_issue_numbers=issues,
        task_reference="Fix flaky pytest fixture teardown in the scheduler tests",
    )


def outcome():
    ref = f"https://github.com/{REPO}/pull/4255/commits/{HEAD}"
    candidate = {
        "source_reference": ref, "signal": "substantive-review-finding",
        "failure_signature": "dispatch-checkpoint-availability",
        "ecosystem": "agent-os", "capability_kind": "dispatch-evidence",
        "lesson_summary": "Keep independent readback checks",
        "what_happened": "The later readback refused after the first reported success.",
        "severity": "medium", "owner_agent": "Coder",
        "evidence_refs": [ref], "reusable_rule_proven": True,
        "what_to_do_next_time": "Deduplicate mapping but retain the two checks.",
        "guardrail": "Exercise positive initial readback followed by a failed later check.",
        "root_cause_or_diagnosis": "The lease may change between observations.",
    }
    return VerifiedEngineeringOutcome("task-1", REPO, 4026, 4255, HEAD, "finding-1", candidate)


def intake_raising(error):
    def stage(key, payload):
        raise error

    return EngineeringLearningIntake(lambda _: outcome(), stage)


@pytest.mark.parametrize("code", [
    "learning-stage-conflict",
    "journal-entry-corrupt",
    "learning-stage-payload-oversized",
    "journal-entry-unreadable",
])
def test_journal_failure_keeps_its_finite_code(code):
    status = intake_raising(JournalUnavailable(code)).after_task(metadata())
    assert status == f"learning-handoff-unavailable:{code}"


def test_distinct_journal_failures_are_distinguishable():
    statuses = {
        intake_raising(JournalUnavailable(code)).after_task(metadata())
        for code in ("learning-stage-conflict", "journal-entry-corrupt")
    }
    assert len(statuses) == 2


@pytest.mark.parametrize("bad", [
    JournalUnavailable("Bad Code /etc/passwd"),
    JournalUnavailable("Bad-code"),
    JournalUnavailable("bad_code"),
    JournalUnavailable("1bad-code"),
    JournalUnavailable("x" * 65),
    JournalUnavailable(123),
    JournalUnavailable(),
])
def test_non_finite_journal_code_never_crosses_the_seam(bad):
    # Only a finite kebab-case code may be reported; anything else (provider
    # text, paths, non-strings) collapses to the generic finite status.
    assert intake_raising(bad).after_task(metadata()) == "learning-handoff-unavailable"


def test_generic_stage_failure_reports_finite_stage_code():
    # Medium 8: a non-journal stage failure is distinguishable from reader /
    # catalog / review failures, but its message never crosses the seam.
    for message in ("disk on fire", "disk-on-fire"):
        status = intake_raising(OSError(message)).after_task(metadata())
        assert status == "learning-handoff-unavailable:stage-failed"
        assert "disk" not in status


def test_longest_finite_journal_code_is_preserved():
    code = "a" + "b" * 63  # 64 chars: the finite-code ceiling
    status = intake_raising(JournalUnavailable(code)).after_task(metadata())
    assert status == f"learning-handoff-unavailable:{code}"


def _real_intake(tmp_path):
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir(mode=0o700)
    os.chmod(journal_dir, 0o700)
    journal = FileTaskRequestJournal(str(journal_dir), task_id="learning-staging")
    intake = EngineeringLearningIntake(lambda _: outcome(), journal.stage_learning_once)
    return intake, journal_dir


def test_real_journal_conflict_and_corruption_are_distinguishable(tmp_path):
    intake, journal_dir = _real_intake(tmp_path)
    assert intake.after_task(metadata()) == "learning-proposal-staged"
    # Identical replay is not a failure and writes nothing new.
    assert intake.after_task(metadata()) == "learning-event-already-staged"

    (entry,) = journal_dir.glob("learning-*.json")
    assert stat.S_IMODE(entry.stat().st_mode) == 0o600
    saved = json.loads(entry.read_text())

    # A different payload under the same event key is a conflict.
    conflicting = json.loads(json.dumps(saved))
    conflicting["payload"]["head_sha"] = "b" * 40
    entry.write_text(json.dumps(conflicting, sort_keys=True, separators=(",", ":")))
    os.chmod(entry, 0o600)
    assert intake.after_task(metadata()) == (
        "learning-handoff-unavailable:learning-stage-conflict"
    )

    # A torn/corrupt entry is a different, louder problem than a conflict.
    entry.write_bytes(b"{not json")
    os.chmod(entry, 0o600)
    assert intake.after_task(metadata()) == (
        "learning-handoff-unavailable:journal-entry-corrupt"
    )


@pytest.mark.parametrize("issues", [(), (4026, 4027)])
def test_after_task_without_exactly_one_linked_issue_stages_nothing(issues):
    calls = []
    intake = EngineeringLearningIntake(
        lambda _: calls.append("read") or outcome(),
        lambda key, payload: calls.append("stage") or True,
    )
    assert intake.after_task(metadata(issues)) == "learning-issue-binding-unavailable"
    assert calls == []


def test_disabled_config_refuses_learning_reader_composition(tmp_path):
    from agent_os_execution_service.ckr6_production.factory import (
        build_production_ckr6_service,
    )

    env = write_config(tmp_path, enabled=False, provider_base=None)
    service = build_production_ckr6_service(env)
    with pytest.raises(ValueError, match="^learning-host-composition-invalid$"):
        service.host(read_verified_learning_outcome=lambda _: None)
    journal_dir = tmp_path / "ckr6" / "journal"
    assert not journal_dir.exists() or not list(journal_dir.glob("learning-*.json"))
