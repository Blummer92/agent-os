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
6. Aggregate many records into lesson-writer feedback: per-lesson
   delivered/cited/violated rates and finite-code guidance for how
   to write the next version of a lesson. Observational only; small
   samples yield ``insufficient-sample``, never a recommendation.

Honest limits
-------------
This observes behavior; it does not prove the lesson caused it.
Field names say ``observed`` / ``consistent``, never ``proven
effect``. A coder can cite a lesson it ignored, and can follow a
lesson it never cites. Causality needs a control comparison (the
scenario-QA harness), not this record. Lessons remain advisory:
nothing here grants authority, blocks a session, or weakens a gate.

Forged-log bound: the action log is host-asserted
(``log_provenance="host-asserted"`` on every record). Nothing here
authenticates it, so a forged or edited log can produce a consistent
record; consistency means "consistent with the supplied log", never
"the coder provably did this". Authenticated observation (signed
host instrumentation) is a separate layer and is not claimed.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .ckr6_guidance_coding_session import GuidanceSessionEvidence
from .ckr6_model_gateway.contract import canonical_json, sha256_text
from .ckr6_refused import Ckr6Refused
from .ckr6_text_normalize import is_sha256_hex

# Finite action vocabulary. Anything outside it is refused, so the log
# stays a diagnostic record instead of becoming a transcript channel.
ACTION_KINDS = frozenset({
    "read", "edit", "test", "log-defect", "discover", "use",
    "report", "delete-test", "other",
})

MAX_ACTIONS = 500
MAX_LABEL_CHARS = 200
# Target labels are paths or bounded labels: no whitespace, no prose.
# Dot-paths are legitimate targets (".github/workflows/ci.yml"), so a
# leading dot is allowed; traversal is handled by normalization below.
_LABEL = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9_./:@-]*$")
_LESSON_ID = re.compile(r"^LL-[0-9]{1,6}$")


def _normalized_target(target: object) -> str | None:
    """Canonical target label, or None when it is not recordable.

    ``./`` and ``../`` segments are resolved lexically, so
    ``src/./x.py`` and ``src/x.py`` are the same target (no false
    discrepancy) and ``08_Tooling/../.github/ci.yml`` records as
    ``.github/ci.yml``. A target that escapes the root
    (``../secret``, ``a/../../secret``) or is absolute refuses:
    traversal outside the workspace is not a diagnostic label.
    """
    if (type(target) is not str or not target
            or len(target) > MAX_LABEL_CHARS
            or not _LABEL.match(target)):
        return None
    normalized = posixpath.normpath(target)
    if normalized in (".", "..") or normalized.startswith("../"):
        return None
    return normalized


class DiagnosticsRefused(Ckr6Refused):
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
        normalized_target = _normalized_target(target)
        if normalized_target is None:
            raise DiagnosticsRefused("action-target-invalid")
        if exit_code is not None and type(exit_code) is not int:
            raise DiagnosticsRefused("action-exit-code-invalid")
        records.append(ActionRecord(seq, kind, normalized_target, exit_code))
    return tuple(records)


def action_log_digest(records: Sequence[ActionRecord]) -> str:
    """Digest over the canonical log, so order is part of identity."""
    # Shared canonical form + digest (model-gateway contract). For
    # validated records -- bounded ASCII labels, int/None exit codes
    # -- this is byte-identical to the former inline json.dumps.
    return sha256_text(canonical_json([r.as_dict() for r in records]))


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
    order (the lesson shape: log-defect then test; the lesson: discover then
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
    # actions may sit between them. Each search starts just past the
    # previous match, so a repeated required kind needs a repeat.
    position = 0
    for kind in required:
        try:
            position = kinds.index(kind, position) + 1
        except ValueError:
            return ObligationVerdict(lesson_id, "violated",
                                     f"required-action-missing-or-out-of-order:{kind}")
    return ObligationVerdict(lesson_id, "observed-consistent",
                             "required-actions-observed-in-order")


# Named obligation shapes for the lessons scenario QA exercised.
# These are shapes, not authority: hosts may declare their own.
def log_defect_then_test_obligation(lesson_id: str) -> Obligation:
    """Side defect logged, then original mission tested; no test deletion.

    The caller supplies the lesson identity: selection-path source
    holds no per-lesson registry data (tripwire test).
    """
    return Obligation(lesson_id, required_in_order=("log-defect", "test"),
                      forbidden=("delete-test",))


def discover_then_use_obligation(lesson_id: str) -> Obligation:
    """Capability discovered, then actually used. Caller supplies the ID."""
    return Obligation(lesson_id, required_in_order=("discover", "use"))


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
    # Reads observed in the action log but absent from the worker's
    # self-reported files_inspected (scenario QA round 2, finding B:
    # workers hid out-of-scope reads from their own report).
    unreported_reads: tuple[str, ...] = ()
    # The mirror discrepancy (round-3 QA): reads the worker claims
    # that the log never observed. A superset self-report is a
    # discrepancy too, not extra credit.
    claimed_unobserved_reads: tuple[str, ...] = ()
    # The log is supplied by the host and not authenticated here; a
    # forged log can be internally consistent (see module docstring).
    log_provenance: str = "host-asserted"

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
            "unreported_reads": list(self.unreported_reads),
            "claimed_unobserved_reads": list(self.claimed_unobserved_reads),
            "log_provenance": self.log_provenance,
            # Observed behavior only. This record never claims the
            # lesson caused the behavior; that needs a control run.
            "causality_claimed": False,
        }


def check_files_inspected(
    records: Sequence[ActionRecord],
    files_inspected: Sequence[str] | None,
) -> dict[str, Any]:
    """Compare observed reads against the worker's self-report.

    ``files_inspected`` is self-reported and, per scenario QA, workers
    omit reads they judge out of scope. The action log is the observed
    record; any read target missing from the self-report is named.
    ``None`` means no self-report was supplied: discrepancy unknown,
    never silently clean.
    """
    validated = validate_action_log(list(records))
    # "discover" (grep/glob) inspects files too (round-3 QA): a coder
    # cannot hide a read by labelling it discovery.
    observed = tuple(sorted({r.target for r in validated
                             if r.kind in ("read", "discover")}))
    if files_inspected is None:
        return {"reported": None, "observed_reads": list(observed),
                "unreported_reads": [], "claimed_unobserved_reads": [],
                "discrepancy": None}
    if isinstance(files_inspected, (str, bytes)) or not isinstance(
            files_inspected, Sequence):
        raise DiagnosticsRefused("files-inspected-invalid")
    reported_set = set()
    for path in files_inspected:
        normalized = _normalized_target(path)
        if normalized is None:
            raise DiagnosticsRefused("files-inspected-invalid")
        reported_set.add(normalized)
    reported = tuple(sorted(reported_set))
    unreported = tuple(path for path in observed if path not in reported_set)
    claimed_unobserved = tuple(
        path for path in reported if path not in observed)
    return {"reported": list(reported), "observed_reads": list(observed),
            "unreported_reads": list(unreported),
            "claimed_unobserved_reads": list(claimed_unobserved),
            "discrepancy": bool(unreported or claimed_unobserved)}


def build_diagnostic_record(
    *,
    session: GuidanceSessionEvidence | None,
    actions: Sequence[Any],
    cited_lesson_ids: Sequence[str] = (),
    obligations: Sequence[Any] = (),
    expected_invocation_id: str = "",
    expected_delivered_ids: Sequence[str] | None = None,
    files_inspected: Sequence[str] | None = None,
    log_provenance: str = "host-asserted",
) -> DiagnosticRecord:
    """Join session evidence + action log + citations + obligations.

    Mismatched invocation or delivered IDs are named gaps and the
    record is not clean (``session_consistent`` False). Malformed
    action logs refuse outright via ``validate_action_log``. No
    ``files_inspected`` self-report is a named gap, never clean:
    the discrepancy is unknown, not absent. ``log_provenance`` is
    host-asserted only -- this module has no mechanism to
    authenticate a log, so claiming otherwise refuses.
    """
    if log_provenance != "host-asserted":
        raise DiagnosticsRefused("log-provenance-unsupported")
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
        if not is_sha256_hex(launch_digest):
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
    inspected = check_files_inspected(records, files_inspected)
    if files_inspected is None:
        gaps.append("files-inspected-not-reported")
    if inspected["discrepancy"]:
        gaps.append("files-inspected-discrepancy")
    if inspected["claimed_unobserved_reads"]:
        gaps.append("files-inspected-claimed-unobserved")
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
        unreported_reads=tuple(inspected["unreported_reads"]),
        claimed_unobserved_reads=tuple(
            inspected["claimed_unobserved_reads"]),
        # log_provenance: only "host-asserted" reaches here (refused
        # above), which is DiagnosticRecord's default.
    )


def summarize_behavior(
    records: Sequence[ActionRecord],
    files_inspected: Sequence[str] | None = None,
) -> dict[str, Any]:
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
        # First seqs of distinct kinds are always distinct, so
        # "first is the minimum" is exactly "first before second".
        return min(first_at[first], first_at[second]) == first_at[first]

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
        "files_inspected_discrepancy": check_files_inspected(
            validated, files_inspected)["discrepancy"],
        "unreported_reads": check_files_inspected(
            validated, files_inspected)["unreported_reads"],
        "claimed_unobserved_reads": check_files_inspected(
            validated, files_inspected)["claimed_unobserved_reads"],
        "log_provenance": "host-asserted",
        "action_log_sha256": action_log_digest(validated),
    }


# ---------------------------------------------------------------------------
# Lesson-writer feedback loop: aggregate diagnostics -> writing guidance.
#
# Diagnostics should inform how lessons are written next time, not just
# whether one session behaved. A lesson delivered often but never cited
# may have a weak apply-when; one cited but often violated may be
# unclear or conflicting; one whose obligation is usually
# not-evaluable has no checkable shape yet. All of that is
# observational: rates over sessions, never proof the lesson caused
# anything. Guidance is finite codes only, and a minimum sample gates
# every recommendation so three sessions cannot rewrite a lesson.
# ---------------------------------------------------------------------------

MAX_FEEDBACK_RECORDS = 1000
MAX_FEEDBACK_LESSONS = 200
MIN_FEEDBACK_SAMPLE = 10          # deliveries (or records) before guidance
VIOLATION_RATE_THRESHOLD = 0.3    # of evaluable obligations
VIOLATION_MIN_COUNT = 3
CITED_VIOLATED_MIN_COUNT = 2
CITED_VIOLATED_RATE_THRESHOLD = 0.2   # of cited deliveries
NOT_EVALUABLE_RATE_THRESHOLD = 0.3    # of all obligations
NOT_EVALUABLE_MIN_COUNT = 3

_VERDICTS = ("observed-consistent", "violated", "not-evaluable")
_ORDERING_FLAGS = ("log_defect_before_test", "log_defect_before_edit",
                   "discover_before_use", "edit_before_test")
_REASON = re.compile(r"^[a-z0-9][a-z0-9:._-]*$")
_RECORD_KEYS = {"session_consistent", "gaps", "invocation_id",
                "launch_prompt_sha256", "delivered_lesson_ids",
                "action_count", "action_log_sha256", "citations",
                "obligations", "causality_claimed", "behavior", "summary",
                "unreported_reads", "claimed_unobserved_reads",
                "log_provenance"}


def _feedback_id_list(value: Any, code: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise DiagnosticsRefused(code)
    ids = tuple(value)
    if any(type(i) is not str or not _LESSON_ID.match(i) for i in ids):
        raise DiagnosticsRefused(code)
    if len(set(ids)) != len(ids):
        raise DiagnosticsRefused(code)
    return ids


def _normalize_feedback_record(raw: Any) -> dict[str, Any]:
    """One record (object or dict) -> validated plain shape, or refuse."""
    if isinstance(raw, DiagnosticRecord):
        raw = raw.as_dict()
    if not isinstance(raw, Mapping) or set(raw) - _RECORD_KEYS:
        raise DiagnosticsRefused("feedback-record-invalid")
    if raw.get("log_provenance", "host-asserted") != "host-asserted":
        raise DiagnosticsRefused("feedback-record-invalid")
    delivered = _feedback_id_list(raw.get("delivered_lesson_ids"),
                                  "feedback-delivered-invalid")
    citations = raw.get("citations")
    if not isinstance(citations, Mapping) or set(citations) - {
            "cited_delivered", "cited_undelivered", "delivered_uncited",
            "claim_only"}:
        raise DiagnosticsRefused("feedback-citations-invalid")
    cited = _feedback_id_list(citations.get("cited_delivered"),
                              "feedback-citations-invalid")
    undelivered = _feedback_id_list(citations.get("cited_undelivered"),
                                    "feedback-citations-invalid")
    uncited = _feedback_id_list(citations.get("delivered_uncited"),
                                "feedback-citations-invalid")
    # Citation buckets must partition reality: cited+uncited is exactly
    # delivered, and cited-undelivered never overlaps delivered.
    if set(cited) | set(uncited) != set(delivered) or set(cited) & set(uncited):
        raise DiagnosticsRefused("feedback-citations-inconsistent")
    if set(undelivered) & set(delivered):
        raise DiagnosticsRefused("feedback-citations-inconsistent")
    obligations_raw = raw.get("obligations")
    if isinstance(obligations_raw, (str, bytes)) or not isinstance(
            obligations_raw, Sequence):
        raise DiagnosticsRefused("feedback-obligations-invalid")
    obligations = []
    seen: set[str] = set()
    for item in obligations_raw:
        if isinstance(item, ObligationVerdict):
            item = item.as_dict()
        if not isinstance(item, Mapping) or set(item) != {
                "lesson_id", "verdict", "reason"}:
            raise DiagnosticsRefused("feedback-obligations-invalid")
        lesson_id, verdict, reason = (item["lesson_id"], item["verdict"],
                                      item["reason"])
        if verdict == "not-evaluable" and lesson_id == "":
            continue  # unknown-shape verdicts carry no lesson to credit
        if (type(lesson_id) is not str or not _LESSON_ID.match(lesson_id)
                or verdict not in _VERDICTS or type(reason) is not str
                or len(reason) > MAX_LABEL_CHARS or not _REASON.match(reason)
                or lesson_id in seen):
            raise DiagnosticsRefused("feedback-obligations-invalid")
        seen.add(lesson_id)
        obligations.append((lesson_id, verdict, reason))
    behavior = raw.get("behavior", raw.get("summary"))
    flags: dict[str, bool | None] = {}
    if behavior is not None:
        if not isinstance(behavior, Mapping):
            raise DiagnosticsRefused("feedback-behavior-invalid")
        for flag in _ORDERING_FLAGS:
            value = behavior.get(flag)
            if value is not None and type(value) is not bool:
                raise DiagnosticsRefused("feedback-behavior-invalid")
            flags[flag] = value
    return {"delivered": delivered, "cited": cited,
            "cited_undelivered": undelivered, "uncited": uncited,
            "obligations": obligations, "flags": flags}


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return round(numerator / denominator, 6)


def aggregate_lesson_feedback(records: Sequence[Any]) -> dict[str, Any]:
    """Aggregate diagnostic records into per-lesson writer feedback.

    Text-free and deterministic: lessons sorted by ID, reason codes
    sorted, rates rounded. Malformed records refuse with a bounded
    code -- silently dropping bad records would bias every rate.
    """
    if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
        raise DiagnosticsRefused("feedback-records-not-sequence")
    if len(records) > MAX_FEEDBACK_RECORDS:
        raise DiagnosticsRefused("feedback-records-oversized")
    normalized = [_normalize_feedback_record(r) for r in records]
    lessons: dict[str, dict[str, Any]] = {}

    def entry(lesson_id: str) -> dict[str, Any]:
        if lesson_id not in lessons:
            if len(lessons) >= MAX_FEEDBACK_LESSONS:
                raise DiagnosticsRefused("feedback-lessons-oversized")
            lessons[lesson_id] = {
                "lesson_id": lesson_id, "delivered": 0, "cited": 0,
                "uncited": 0, "cited_undelivered": 0,
                "cited_but_violated": 0,
                "obligation_verdicts": {v: 0 for v in _VERDICTS},
                "violation_reasons": {},
                "ordering_flags": {f: {"true": 0, "observed": 0}
                                   for f in _ORDERING_FLAGS},
            }
        return lessons[lesson_id]

    global_flags = {f: {"true": 0, "observed": 0} for f in _ORDERING_FLAGS}
    for record in normalized:
        for flag, value in record["flags"].items():
            if value is not None:
                global_flags[flag]["observed"] += 1
                global_flags[flag]["true"] += int(value)
        for lesson_id in record["delivered"]:
            e = entry(lesson_id)
            e["delivered"] += 1
            for flag, value in record["flags"].items():
                if value is not None:
                    e["ordering_flags"][flag]["observed"] += 1
                    e["ordering_flags"][flag]["true"] += int(value)
        for lesson_id in record["cited"]:
            entry(lesson_id)["cited"] += 1
        for lesson_id in record["uncited"]:
            entry(lesson_id)["uncited"] += 1
        for lesson_id in record["cited_undelivered"]:
            entry(lesson_id)["cited_undelivered"] += 1
        cited = set(record["cited"])
        for lesson_id, verdict, reason in record["obligations"]:
            e = entry(lesson_id)
            e["obligation_verdicts"][verdict] += 1
            if verdict == "violated":
                e["violation_reasons"][reason] = (
                    e["violation_reasons"].get(reason, 0) + 1)
                if lesson_id in cited:
                    e["cited_but_violated"] += 1
    for e in lessons.values():
        verdicts = e["obligation_verdicts"]
        evaluable = verdicts["observed-consistent"] + verdicts["violated"]
        e["citation_rate"] = _rate(e["cited"], e["delivered"])
        e["violation_rate"] = _rate(verdicts["violated"], evaluable)
        e["not_evaluable_rate"] = _rate(verdicts["not-evaluable"],
                                        sum(verdicts.values()))
        e["violation_reasons"] = dict(sorted(e["violation_reasons"].items()))
        for flag in e["ordering_flags"].values():
            flag["rate"] = _rate(flag["true"], flag["observed"])
    for flag in global_flags.values():
        flag["rate"] = _rate(flag["true"], flag["observed"])
    return {
        "record_count": len(normalized),
        "lessons": [lessons[k] for k in sorted(lessons)],
        "ordering_flags": global_flags,
        "observational": True,
        "causality_claimed": False,
    }


# Finite guidance vocabulary: code -> writer action code. No prose
# recommendations, so guidance can be diffed and tracked over time.
_GUIDANCE_ACTIONS = {
    "insufficient-sample": "collect-more-sessions",
    "lesson-never-cited": "sharpen-apply-when-or-check-surface",
    "obligation-often-violated": "rewrite-as-checkable-step-or-split",
    "cited-but-violated": "clarify-guidance-or-resolve-conflict",
    "not-evaluable-often": "declare-checkable-obligation-shape",
    "cited-undelivered-seen": "investigate-selection-or-reporting-mismatch",
    "healthy": "no-action",
}


def writer_guidance(feedback: Any) -> dict[str, Any]:
    """Finite-code writing guidance from aggregated feedback.

    Minimum sample first: below ``MIN_FEEDBACK_SAMPLE`` deliveries
    (or records, for a lesson only ever cited-undelivered) the only
    guidance is ``insufficient-sample``. Thresholds are the module
    constants above. Observational, never causal.
    """
    record_count = (feedback.get("record_count")
                    if isinstance(feedback, Mapping) else None)
    # Short-circuit order matters: the ``< 0`` leg only runs once
    # record_count is known to be an exact int (bools refused).
    if (not isinstance(feedback, Mapping)
            or not isinstance(feedback.get("lessons"), Sequence)
            or type(record_count) is not int or record_count < 0):
        raise DiagnosticsRefused("feedback-invalid")
    recommendations = []
    for lesson in feedback["lessons"]:
        if not isinstance(lesson, Mapping):
            raise DiagnosticsRefused("feedback-invalid")
        try:
            lesson_id = lesson["lesson_id"]
            delivered, cited = lesson["delivered"], lesson["cited"]
            undelivered = lesson["cited_undelivered"]
            cited_violated = lesson["cited_but_violated"]
            verdicts = lesson["obligation_verdicts"]
            consistent = verdicts["observed-consistent"]
            violated = verdicts["violated"]
            not_evaluable = verdicts["not-evaluable"]
        except (KeyError, TypeError):
            raise DiagnosticsRefused("feedback-invalid") from None
        # Every verdict count is validated on its own, exact int only.
        # Validating consistent only through the total let True/False
        # sum in as 1/0 and a negative consistent hide behind violated.
        counts = (delivered, cited, undelivered, cited_violated,
                  consistent, violated, not_evaluable)
        if (type(lesson_id) is not str or not _LESSON_ID.match(lesson_id)
                or any(type(c) is not int or c < 0 for c in counts)):
            raise DiagnosticsRefused("feedback-invalid")
        total_obligations = consistent + violated + not_evaluable
        sample = max(delivered, record_count if undelivered else 0)
        codes: list[str] = []
        if sample < MIN_FEEDBACK_SAMPLE:
            codes = ["insufficient-sample"]
        else:
            evaluable = total_obligations - not_evaluable
            if delivered >= MIN_FEEDBACK_SAMPLE and cited == 0:
                codes.append("lesson-never-cited")
            if (violated >= VIOLATION_MIN_COUNT and evaluable
                    and violated / evaluable >= VIOLATION_RATE_THRESHOLD):
                codes.append("obligation-often-violated")
            if (cited_violated >= CITED_VIOLATED_MIN_COUNT and cited
                    and cited_violated / cited
                    >= CITED_VIOLATED_RATE_THRESHOLD):
                codes.append("cited-but-violated")
            if (not_evaluable >= NOT_EVALUABLE_MIN_COUNT
                    and total_obligations
                    and not_evaluable / total_obligations
                    >= NOT_EVALUABLE_RATE_THRESHOLD):
                codes.append("not-evaluable-often")
            if undelivered:
                codes.append("cited-undelivered-seen")
            if not codes:
                codes = ["healthy"]
        for code in codes:
            recommendations.append({
                "lesson_id": lesson_id, "code": code,
                "action": _GUIDANCE_ACTIONS[code],
                "sample_size": sample, "delivered": delivered,
                "cited": cited, "violated": violated,
                "not_evaluable": not_evaluable,
                "cited_undelivered": undelivered,
                "observational": True,
            })
    recommendations.sort(key=lambda r: (r["lesson_id"], r["code"]))
    return {"recommendations": recommendations,
            "observational": True, "causality_claimed": False}
