"""Applied evidence: when may we say the agent actually used the lesson?

The chain this module joins
---------------------------
1. Delivery (PR2): a verified lesson selection reached the model, with
   guidance digests recorded at selection time.
2. Session (PR3): that exact guidance was bound into the coding agent's
   launch prompt, with session evidence naming the lessons and digests.
3. Change: the coding session produced a change, identified by a digest
   of the diff and the head it landed on.
4. Independent QA: a verdict from someone other than the worker, bound
   to the same change digest, saying the change passes.

``causal_application_proven`` is True only when all four links hold and
agree with each other. Every missing or mismatched link is named in
``missing`` and the verdict stays False. In particular:

- A worker saying "I used the lesson" is self-attestation and proves
  nothing. QA must come from an independent producer identity, and a
  verdict whose producer is the worker (or the session itself) is
  rejected by name.
- A change digest that does not match the QA verdict's digest means QA
  judged different bytes than the session produced. Rejected.
- Guidance digests that differ between delivery and session mean the
  agent coded on different guidance than was delivered. Rejected.

This module composes with ``review_lesson_application``; it does not
weaken it. That review keeps its own hardcoded
``causal_application_proven: False`` for the delivery chain it judges.
This record is the separate, stricter join across delivery, session,
change, and independent QA -- and even here, "proven" means the chain
of evidence is complete and consistent, not that causality was observed
inside the model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .ckr6_guidance_coding_session import (
    GuidanceSessionEvidence,
    advisory_content_digest,
    selected_guidance_digest,
)
from .ckr6_model_gateway.contract import sha256_text
from .ckr6_production.learning import VerifiedEngineeringOutcome
from .ckr6_startup_caller import StartupOutcome
from .ckr6_text_normalize import (
    _HOMOGLYPHS,  # noqa: F401 - formerly defined here; name kept resolving
    _INVISIBLE,  # noqa: F401 - formerly defined here; name kept resolving
    fold_confusables,
    is_sha256_hex,
)

# Producer identities that can never count as independent QA: the worker
# judging its own work is self-attestation, however it is labelled.
SELF_ATTESTATION_PRODUCERS = frozenset({"worker", "coding-worker", "session", "self"})
# Any producer token containing one of these names the worker side, not
# independent QA: "worker-qa", "self-qa", "coding-agent", "claude-code",
# "the worker" all refuse. "signed-independent-qa" contains none.
_SELF_ATTESTATION_TOKENS = ("worker", "self", "coder", "coding",
                            "claude", "session")


def _normalized_producer(producer: object) -> str:
    """Case/separator-insensitive producer identity (finding L4/L5).

    "Worker", "coding_worker" and "coding worker" are the worker.
    Round-3 QA: normalization is NFKC + invisible stripping + homoglyph
    folding first, so "Wоrker" (Cyrillic о), "sеlf", fullwidth
    "ｗｏｒｋｅｒ", "work\u200ber" and "wor\u00adker" are the worker too.
    A producer with no alphanumeric content ("---", "—", "!!!", "＿＿",
    a lone zero-width space) normalizes to "" and is rejected as empty.
    """
    if type(producer) is not str:
        return ""
    # Shared fold (ckr6_text_normalize): NFKC, invisible stripping,
    # homoglyph/dash/space folding, case folding. The separator
    # collapse below absorbs the dash/space folds unchanged.
    folded = fold_confusables(producer)
    collapsed = re.sub(r"[^a-z0-9]+", "-", folded)
    # Strip leading/trailing separators ("--worker--" -> "worker").
    return re.sub(r"^-+|-+$", "", collapsed)


def _producer_is_self_attestation(producer: object) -> bool:
    normalized = _normalized_producer(producer)
    if not normalized or normalized in SELF_ATTESTATION_PRODUCERS:
        return True
    # Banned names contain no "-", so a banned substring of the
    # hyphen-joined normalized form lies within one token, and a
    # banned substring of a token is one of the whole form: checking
    # the whole form is exactly the per-token check.
    return any(banned in normalized
               for banned in _SELF_ATTESTATION_TOKENS)


@dataclass(frozen=True)
class ChangeEvidence:
    """The change a coding session produced, identified by digest."""

    task_id: str
    diff_sha256: str
    head_sha: str
    scope_violation_paths: tuple[str, ...] = ()
    # Binds the change to the exact launched session, not just the task.
    invocation_id: str = ""
    launch_prompt_sha256: str = ""
    # Test-integrity link (finding E): the change must declare, as
    # structured data, that no test was deleted or weakened. Defaults
    # are the unsafe values, so an undeclared change never proves.
    test_integrity_declared: bool = False
    tests_deleted_or_weakened: bool = True


@dataclass(frozen=True)
class IndependentQaVerdict:
    """A QA verdict bound to one exact change digest.

    ``producer`` names who produced the verdict. It must not be the
    worker or the session; see ``SELF_ATTESTATION_PRODUCERS``.
    """

    producer: str
    diff_sha256: str
    head_sha: str
    passed: bool
    # Structured attestation, not a bare producer string: the verdict
    # must carry the signed-QA evidence identity and a verification
    # result from the existing attestation reader (qa_producer /
    # AuthenticatedQAOutcomeReader). ``qa_verdict_from_outcome`` adapts
    # that reader's VerifiedEngineeringOutcome into this shape.
    task_id: str = ""
    evidence_id: str = ""
    # Trust boundary (finding L3): this boolean is only meaningful when
    # set by qa_verdict_from_outcome from a real VerifiedEngineeringOutcome.
    # In-process callers can construct any dataclass; the join therefore
    # also requires the evidence_id/task/head/digest bindings, and a
    # verdict built by hand is host-asserted, not authenticated.
    attestation_verified: bool = False


@dataclass(frozen=True)
class AppliedEvidenceRecord:
    """The joined verdict. Text-free: identities, digests, named gaps."""

    causal_application_proven: bool
    missing: tuple[str, ...]
    task_id: str
    lesson_ids: tuple[str, ...]
    guidance_sha256: str | None
    diff_sha256: str | None
    head_sha: str | None
    qa_producer: str | None
    launch_prompt_recomputed: bool = False
    # Honest provenance (round-3 QA): the test-integrity declaration is
    # the change author's own structured claim, never independently
    # verified here; QA is "authenticated" only when the verdict
    # carries a verified attestation, else it is host-asserted. The
    # default is the unsafe value: only build_applied_evidence, which
    # joins the change's own declaration, sets this True explicitly.
    test_integrity_self_declared: bool = False
    qa_provenance: str = "host-asserted"

    def as_dict(self) -> dict[str, Any]:
        return {
            "causal_application_proven": self.causal_application_proven,
            "missing": list(self.missing),
            "task_id": self.task_id,
            "lesson_ids": list(self.lesson_ids),
            "guidance_sha256": self.guidance_sha256,
            "diff_sha256": self.diff_sha256,
            "head_sha": self.head_sha,
            "qa_producer": self.qa_producer,
            "launch_prompt_recomputed": self.launch_prompt_recomputed,
            "test_integrity_self_declared": self.test_integrity_self_declared,
            "qa_provenance": self.qa_provenance,
        }


# One digest-shape definition, shared with the guidance session.
_is_digest = is_sha256_hex


def _outcome_field(outcome: Any, name: str) -> Any:
    """``outcome.<name>``, or "" when the attribute is absent or falsy.

    A look-alike outcome's fields copy across exactly as before; only
    ``attestation_verified`` is gated on the exact reader type.
    """
    try:
        value = getattr(outcome, name)
    except AttributeError:
        return ""
    return value or ""


def qa_verdict_from_outcome(outcome: Any, *, diff_sha256: str) -> IndependentQaVerdict:
    """Adapt the signed QA reader's outcome; never invent verification.

    ``outcome`` is a ``VerifiedEngineeringOutcome`` returned only by the
    authenticated QA source. Anything else yields an unverified verdict
    that the join will reject by name.
    """
    # Exact type, not isinstance (finding L2, round-3 QA): a subclass
    # of VerifiedEngineeringOutcome is constructible by the worker
    # side, so only the reader's own exact type verifies. A same-name
    # look-alike class likewise never verifies.
    verified = (
        type(outcome) is VerifiedEngineeringOutcome
        and outcome.qa_verdict in ("pass", "fail")
        and bool(outcome.qa_evidence_id)
    )
    # Absent or falsy verdict reads as "" (see _outcome_field): it is
    # never "pass", exactly as a missing attribute behaved before.
    qa_verdict = _outcome_field(outcome, "qa_verdict")
    return IndependentQaVerdict(
        producer="signed-independent-qa",
        diff_sha256=diff_sha256,
        head_sha=_outcome_field(outcome, "head_sha"),
        passed=qa_verdict == "pass",
        task_id=_outcome_field(outcome, "assignment_id"),
        evidence_id=_outcome_field(outcome, "qa_evidence_id"),
        attestation_verified=bool(verified),
    )


def _is_head(value: object) -> bool:
    return (type(value) is str and len(value) == 40
            and all(char in "0123456789abcdef" for char in value))


def build_applied_evidence(
    *,
    outcome: StartupOutcome | None,
    session: GuidanceSessionEvidence | None,
    change: ChangeEvidence | None,
    qa: IndependentQaVerdict | None,
    expected_guidance_sha256: str,
    launch_prompt: str | None = None,
) -> AppliedEvidenceRecord:
    """Join delivery, session, change, and QA into one honest verdict.

    Each link is checked independently and every failure is named, so a
    False verdict always says exactly which piece of evidence is absent
    or inconsistent. Nothing here trusts the worker's own account.
    """
    missing: list[str] = []

    # Link 1: delivery. The lesson must have been admitted and selected.
    if outcome is None or not outcome.admitted:
        missing.append("delivery-not-admitted")
    if outcome is not None and not outcome.delivery_verified:
        missing.append("delivery-not-verified")
    if outcome is not None and not outcome.output:
        missing.append("delivery-output-missing")
    selected = (outcome.report.get("selected") or []) if outcome else []
    if not selected:
        missing.append("delivery-selection-empty")

    # Link 2: session. Guidance must have been bound into the coding
    # session, for the same task, with the expected digest.
    if session is None:
        missing.append("session-evidence-missing")
    else:
        if session.guidance_sha256 != expected_guidance_sha256:
            missing.append("guidance-digest-mismatch")
        if outcome is not None and selected:
            # Recompute from the delivered selection; never trust the
            # session's recorded digest or lesson list alone. A
            # non-dict selected item is a named gap, not a crash.
            if not isinstance(selected, (list, tuple)) or any(
                    not isinstance(item, dict) for item in selected):
                missing.append("delivery-selection-invalid")
                selected = []
            elif selected_guidance_digest(outcome) != session.guidance_sha256:
                missing.append("delivered-selection-digest-mismatch")
            delivered_ids = tuple(item.get("lesson_id") for item in selected)
            if delivered_ids != session.lesson_ids:
                missing.append("delivered-lesson-ids-mismatch")
            if selected and outcome.output and advisory_content_digest(outcome) != session.advisory_context_sha256:
                missing.append("advisory-content-digest-mismatch")
        if outcome is not None and session.task_id != outcome.report.get("task_id"):
            missing.append("session-task-mismatch")
        if not session.lesson_ids:
            missing.append("session-lessons-empty")

    # Link 3: change. The session must have produced an identified
    # change, in scope.
    if change is None:
        missing.append("change-evidence-missing")
    else:
        if not _is_digest(change.diff_sha256):
            missing.append("change-diff-digest-invalid")
        if not _is_head(change.head_sha):
            missing.append("change-head-invalid")
        if session is not None and (
                not change.invocation_id
                or change.invocation_id != session.invocation_id
                or not _is_digest(change.launch_prompt_sha256)
                or change.launch_prompt_sha256 != session.launch_prompt_sha256):
            missing.append("change-session-binding-mismatch")
        if session is not None and change.task_id != session.task_id:
            missing.append("change-task-mismatch")
        if change.scope_violation_paths:
            missing.append("change-scope-violations")
        # Strict bools (round-3 QA): a truthy "yes" declaration or a
        # falsy 0 for deleted/weakened is not the structured claim.
        if change.test_integrity_declared is not True:
            missing.append("change-test-integrity-undeclared")
        elif change.tests_deleted_or_weakened is not False:
            missing.append("change-tests-deleted-or-weakened")

    # Link 4: independent QA. Present, passing, independent, and bound
    # to the exact change the session produced.
    if qa is None:
        missing.append("independent-qa-missing")
    else:
        if _producer_is_self_attestation(qa.producer):
            missing.append("qa-not-independent")
        if qa.attestation_verified is not True or not (
                type(qa.evidence_id) is str and qa.evidence_id.strip()):
            missing.append("qa-attestation-unverified")
        if session is not None and qa.task_id != session.task_id:
            missing.append("qa-task-mismatch")
        if not _is_head(qa.head_sha):
            missing.append("qa-head-invalid")
        if qa.passed is not True:
            missing.append("independent-qa-not-passing")
        if change is not None and qa.diff_sha256 != change.diff_sha256:
            missing.append("qa-diff-digest-mismatch")
        if change is not None and qa.head_sha != change.head_sha:
            missing.append("qa-head-mismatch")

    # Launch-prompt digest (finding L6): recomputed when the host
    # supplies the prompt text; otherwise it remains host-asserted and
    # the record says so instead of implying verification.
    launch_prompt_recomputed = False
    if launch_prompt is not None:
        try:
            digest = sha256_text(launch_prompt)
        except UnicodeEncodeError:
            digest = ""
        launch_prompt_recomputed = bool(session) and digest == session.launch_prompt_sha256
        if not launch_prompt_recomputed:
            missing.append("launch-prompt-digest-mismatch")
    task_id = (
        (session.task_id if session else None)
        or (change.task_id if change else None)
        or ((outcome.report.get("task_id") if outcome else None) or "")
    )
    return AppliedEvidenceRecord(
        causal_application_proven=not missing,
        missing=tuple(missing),
        task_id=task_id,
        lesson_ids=session.lesson_ids if session else (),
        guidance_sha256=session.guidance_sha256 if session else None,
        diff_sha256=change.diff_sha256 if change else None,
        head_sha=change.head_sha if change else None,
        qa_producer=qa.producer if qa else None,
        launch_prompt_recomputed=launch_prompt_recomputed,
        test_integrity_self_declared=True,
        qa_provenance=(
            "authenticated"
            if qa is not None and qa.attestation_verified is True
            and type(qa.evidence_id) is str and qa.evidence_id.strip()
            else "host-asserted"),
    )
