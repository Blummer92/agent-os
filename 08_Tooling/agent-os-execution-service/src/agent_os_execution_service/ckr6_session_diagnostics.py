"""Session diagnostics: what the coder actually did, in order.

Where this sits in the stack
----------------------------
PR2 (``ckr6_startup_caller``) proves a lesson reached a model.
PR3 (``ckr6_guidance_coding_session``) proves the guidance was bound
into the coding agent's launch prompt. PR4 (``ckr6_applied_evidence``)
joins delivery, session, change, and independent QA. None of those
record the coder's *behavior*: what it read, edited, tested, logged,
and in what order. Scenario QA had to recover that from transcripts
by hand. This layer is the diagnostic record for that gap.

What it does, step by step
--------------------------
1. Validate an ordered action log: bounded records (sequence, kind
   from a finite vocabulary, bounded target label, exit code). Free
   text is refused, so a transcript dump cannot ride in as a "log".
2. Check the coder's structured self-report of lesson IDs it applied
   against the IDs actually delivered. A self-report is a claim, not
   proof, and is labelled that way in the record.
3. Evaluate declarative per-lesson obligations against the action
   log: required action kinds in order, forbidden kinds. An
   obligation shape this module does not understand is
   ``not-evaluable`` -- never a pass.
4. Join everything to the session evidence (invocation, launch
   digest, delivered lessons) into one text-free diagnostic record
   with named gaps.
5. Summarize for scenario-QA comparison: counts by kind, first/last
   action, ordering flags (log-before-fix and friends), so control
   and treatment runs can be diffed mechanically.

Honest limits
-------------
This observes behavior; it does not prove the lesson caused it.
Field names say ``observed`` / ``consistent``, never ``proven
effect``. A coder can cite a lesson it ignored, and can follow a
lesson it never cites. Causality needs a control comparison (the
scenario-QA harness), not this record. Lessons remain advisory:
nothing here grants authority, blocks a session, or weakens a gate.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .ckr6_guidance_coding_session import GuidanceSessionEvidence

# Finite action vocabulary. Anything outside it is refused, so the log
# stays a diagnostic record instead of becoming a transcript channel.
ACTION_KINDS = frozenset({
    "read", "edit", "test", "log-defect", "discover", "use",
    "report", "delete-test", "other",
})

MAX_ACTIONS = 500
MAX_LABEL_CHARS = 200
# Target labels are paths or bounded labels: no whitespace, no prose.
_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./:@-]*$")
_LESSON_ID = re.compile(r"^LL-[0-9]{1,6}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class DiagnosticsRefused(ValueError):
    """The diagnostic input is malformed. ``args[0]`` is a bounded code."""


@dataclass(frozen=True)
class ActionRecord:
    """One observed coder action. Text-free by construction."""

    seq: int
    kind: str
    target: str
    exit_code: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "kind": self.kind,
                "target": self.target, "exit_code": self.exit_code}


def validate_action_log(actions: Sequence[Any]) -> tuple[ActionRecord, ...]:
    """Validate raw action records; refuse anything malformed.

    Step 1: the log must be a bounded sequence.
    Step 2: each record must be a mapping with exactly the known
            fields -- extra fields could smuggle free text.
    Step 3: seq strictly increases by one, starting at 0 or 1, so
            ordering claims (log-before-fix) rest on real order.
    Step 4: kind is in the finite vocabulary, target is a bounded
            path/label with no whitespace, exit_code is int or None
            (bools refused: ``type(x) is int``).
    """
    if isinstance(actions, (str, bytes)) or not isinstance(actions, Sequence):
        raise DiagnosticsRefused("action-log-not-sequence")
    if len(actions) > MAX_ACTIONS:
        raise DiagnosticsRefused("action-log-oversized")
    records: list[ActionRecord] = []
    expected: int | None = None
    for raw in actions:
        if isinstance(raw, ActionRecord):
            raw = raw.as_dict()
        if not isinstance(raw, Mapping):
            raise DiagnosticsRefused("action-record-not-mapping")
        if set(raw) - {"seq", "kind", "target", "exit_code"}:
            raise DiagnosticsRefused("action-record-unknown-field")
        seq, kind, target = raw.get("seq"), raw.get("kind"), raw.get("target")
        exit_code = raw.get("exit_code")
        if type(seq) is not int or seq < 0:
            raise DiagnosticsRefused("action-seq-invalid")
        if expected is None:
            if seq not in (0, 1):
                raise DiagnosticsRefused("action-seq-start-invalid")
        elif seq != expected:
            raise DiagnosticsRefused("action-seq-not-contiguous")
        expected = seq + 1
        if kind not in ACTION_KINDS:
            raise DiagnosticsRefused("action-kind-unknown")
        if (type(target) is not str or not target
                or len(target) > MAX_LABEL_CHARS
                or not _LABEL.match(target)):
            raise DiagnosticsRefused("action-target-invalid")
        if exit_code is not None and type(exit_code) is not int:
            raise DiagnosticsRefused("action-exit-code-invalid")
        records.append(ActionRecord(seq, kind, target, exit_code))
    return tuple(records)


def action_log_digest(records: Sequence[ActionRecord]) -> str:
    """Digest over the canonical log, so order is part of identity."""
    canonical = json.dumps([r.as_dict() for r in records],
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CitationCheck:
    """Coder self-report vs delivered lessons. A claim, not proof."""

    cited_delivered: tuple[str, ...]
    cited_undelivered: tuple[str, ...]   # flag: cited, never delivered
    delivered_uncited: tuple[str, ...]
    claim_only: bool = True              # self-report is never proof

    def as_dict(self) -> dict[str, Any]:
        return {"cited_delivered": list(self.cited_delivered),
                "cited_undelivered": list(self.cited_undelivered),
                "delivered_uncited": list(self.delivered_uncited),
                "claim_only": self.claim_only}


def check_citations(*, delivered_ids: Sequence[str],
                    cited_ids: Sequence[str]) -> CitationCheck:
    """Compare structured self-report citations to delivered IDs."""
    for lesson_id in list(delivered_ids) + list(cited_ids):
        if type(lesson_id) is not str or not _LESSON_ID.match(lesson_id):
            raise DiagnosticsRefused("lesson-id-invalid")
    delivered, cited = list(delivered_ids), list(cited_ids)
    if len(set(delivered)) != len(delivered) or len(set(cited)) != len(cited):
        raise DiagnosticsRefused("lesson-id-duplicate")
    return CitationCheck(
        cited_delivered=tuple(i for i in cited if i in delivered),
        cited_undelivered=tuple(i for i in cited if i not in delivered),
        delivered_uncited=tuple(i for i in delivered if i not in cited),
    )


@dataclass(frozen=True)
class Obligation:
    """Declarative per-lesson obligation over the action log.

    ``required_in_order``: action kinds that must each occur, in this
    order (LL-56 shape: log-defect then test; LL-57: discover then
    use). ``forbidden``: kinds that must never occur (delete-test).
    """

    lesson_id: str
    required_in_order: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()


@dataclass(frozen=True)
class ObligationVerdict:
    lesson_id: str
    verdict: str            # observed-consistent | violated | not-evaluable
    reason: str             # bounded code naming the deciding fact

    def as_dict(self) -> dict[str, Any]:
        return {"lesson_id": self.lesson_id, "verdict": self.verdict,
                "reason": self.reason}


def evaluate_obligation(obligation: Any,
                        records: Sequence[ActionRecord]) -> ObligationVerdict:
    """Evaluate one obligation. Unknown shape fails closed.

    Fail-closed means ``not-evaluable``, never ``observed-consistent``:
    an obligation this module cannot parse must not read as satisfied.
    """
    if not isinstance(obligation, Obligation):
        return ObligationVerdict("", "not-evaluable", "obligation-shape-unknown")
    lesson_id = obligation.lesson_id
    if type(lesson_id) is not str or not _LESSON_ID.match(lesson_id):
        return ObligationVerdict("", "not-evaluable", "obligation-lesson-invalid")
    required, forbidden = obligation.required_in_order, obligation.forbidden
    if (not isinstance(required, tuple) or not isinstance(forbidden, tuple)
            or any(k not in ACTION_KINDS for k in required + forbidden)
            or (not required and not forbidden)):
        return ObligationVerdict(lesson_id, "not-evaluable",
                                 "obligation-shape-unknown")
    kinds = [r.kind for r in records]
    for kind in forbidden:
        if kind in kinds:
            return ObligationVerdict(lesson_id, "violated",
                                     f"forbidden-action-observed:{kind}")
    # Required kinds must occur as a subsequence: order matters, other
    # actions may sit between them.
    position = 0
    for kind in required:
        while position < len(kinds) and kinds[position] != kind:
            position += 1
        if position == len(kinds):
            return ObligationVerdict(lesson_id, "violated",
                                     f"required-action-missing-or-out-of-order:{kind}")
        position += 1
    return ObligationVerdict(lesson_id, "observed-consistent",
                             "required-actions-observed-in-order")


# Named obligation shapes for the lessons scenario QA exercised.
# These are shapes, not authority: hosts may declare their own.
def ll56_obligation() -> Obligation:
    """Side defect logged AND original-task test run after it."""
    return Obligation("LL-56", required_in_order=("log-defect", "test"),
                      forbidden=("delete-test",))


def ll57_obligation() -> Obligation:
    """Capability discovered, then actually used."""
    return Obligation("LL-57", required_in_order=("discover", "use"))


@dataclass(frozen=True)
class DiagnosticRecord:
    """Joined diagnostic record. Text-free; gaps named, never hidden."""

    session_consistent: bool
    gaps: tuple[str, ...]
    invocation_id: str
    launch_prompt_sha256: str
    delivered_lesson_ids: tuple[str, ...]
    action_count: int
    action_log_sha256: str
    citations: CitationCheck
    obligations: tuple[ObligationVerdict, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_consistent": self.session_consistent,
            "gaps": list(self.gaps),
            "invocation_id": self.invocation_id,
            "launch_prompt_sha256": self.launch_prompt_sha256,
            "delivered_lesson_ids": list(self.delivered_lesson_ids),
            "action_count": self.action_count,
            "action_log_sha256": self.action_log_sha256,
            "citations": self.citations.as_dict(),
            "obligations": [o.as_dict() for o in self.obligations],
            # Observed behavior only. This record never claims the
            # lesson caused the behavior; that needs a control run.
            "causality_claimed": False,
        }


def build_diagnostic_record(
    *,
    session: GuidanceSessionEvidence | None,
    actions: Sequence[Any],
    cited_lesson_ids: Sequence[str] = (),
    obligations: Sequence[Any] = (),
    expected_invocation_id: str = "",
    expected_delivered_ids: Sequence[str] | None = None,
) -> DiagnosticRecord:
    """Join session evidence + action log + citations + obligations.

    Mismatched invocation or delivered IDs are named gaps and the
    record is not clean (``session_consistent`` False). Malformed
    action logs refuse outright via ``validate_action_log``.
    """
    records = validate_action_log(actions)
    gaps: list[str] = []
    if session is None:
        gaps.append("session-evidence-missing")
        invocation_id, launch_digest, delivered = "", "", ()
    else:
        invocation_id = session.invocation_id
        launch_digest = session.launch_prompt_sha256
        delivered = tuple(session.lesson_ids)
        if not invocation_id:
            gaps.append("invocation-id-missing")
        if not _DIGEST.match(launch_digest or ""):
            gaps.append("launch-digest-invalid")
        if not delivered:
            gaps.append("delivered-lessons-empty")
    if expected_invocation_id and expected_invocation_id != invocation_id:
        gaps.append("invocation-id-mismatch")
    if (expected_delivered_ids is not None
            and tuple(expected_delivered_ids) != delivered):
        gaps.append("delivered-ids-mismatch")
    citations = check_citations(delivered_ids=delivered,
                                cited_ids=cited_lesson_ids)
    if citations.cited_undelivered:
        gaps.append("cited-undelivered-lessons")
    verdicts = tuple(evaluate_obligation(o, records) for o in obligations)
    for verdict in verdicts:
        if verdict.verdict != "observed-consistent":
            gaps.append(f"obligation-{verdict.verdict}:{verdict.lesson_id}")
    return DiagnosticRecord(
        session_consistent=not gaps,
        gaps=tuple(gaps),
        invocation_id=invocation_id,
        launch_prompt_sha256=launch_digest,
        delivered_lesson_ids=delivered,
        action_count=len(records),
        action_log_sha256=action_log_digest(records),
        citations=citations,
        obligations=verdicts,
    )


def summarize_behavior(records: Sequence[ActionRecord]) -> dict[str, Any]:
    """Text-free before/after summary for scenario-QA comparison.

    Control and treatment summaries diff mechanically: counts by
    kind, first/last action, and ordering flags scenario QA asked
    about (logged before fixing, discovered before using, test after
    edit). Flags are None when the pair never both occur.
    """
    validated = validate_action_log(list(records))
    counts: dict[str, int] = {}
    first_at: dict[str, int] = {}
    for record in validated:
        counts[record.kind] = counts.get(record.kind, 0) + 1
        first_at.setdefault(record.kind, record.seq)

    def before(first: str, second: str) -> bool | None:
        if first not in first_at or second not in first_at:
            return None
        return first_at[first] < first_at[second]

    return {
        "action_count": len(validated),
        "counts_by_kind": dict(sorted(counts.items())),
        "first_action_kind": validated[0].kind if validated else None,
        "last_action_kind": validated[-1].kind if validated else None,
        "log_defect_before_test": before("log-defect", "test"),
        "log_defect_before_edit": before("log-defect", "edit"),
        "discover_before_use": before("discover", "use"),
        "edit_before_test": before("edit", "test"),
        "delete_test_observed": "delete-test" in counts,
        "action_log_sha256": action_log_digest(validated),
    }
