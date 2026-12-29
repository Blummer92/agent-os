"""CKR11 comparison, reviewed evidence joins, and inert review payloads."""
from dataclasses import dataclass, replace, asdict
from datetime import datetime
from hashlib import sha256
import json
import re

from agent_memory_context_manager.lesson_retrieval_orchestrator import orchestrate_lesson_retrieval
from agent_memory_context_manager.lesson_preflight import LessonRetrievalStatus

from .observations import Coverage, Subject, oid, safe_path

REPO_URL = "https://github.com/Blummer92/agent-os"
ID = re.compile(r"LL-[1-9][0-9]{0,8}")
HASH = re.compile(r"[a-f0-9]{64}")
SYM = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,127}")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
REF = re.compile(re.escape(REPO_URL) + r"/(?:blob/[a-f0-9]{40}/[A-Za-z0-9_./-]+(?:#L\d+(?:-L\d+)?)?|commit/[a-f0-9]{40}|pull/[1-9]\d*(?:#discussion_r\d+)?|issues/[1-9]\d*)")

# Repository-independent presentation policy for this lab. No external text here.
ACTIONS = {
    "dual-representation": (
        "Conflicting representations can make readback validate a different value.",
        "Test matching, divergent, and single-representation property values; verify divergent values are rejected.",
    ),
    "scoped-api-read": (
        "A repeated evidence lookup needs the job-scoped authenticated reader.",
        "Verify both API reads carry the scoped token; missing or denied credentials must not trigger anonymous retry.",
    ),
}
MAX_CASES = 12
MAX_OUTPUT = 3


def public_ref(ref):
    if type(ref) is not str or len(ref) > 360 or not REF.fullmatch(ref):
        return False
    if "/blob/" in ref:
        return safe_path(ref.split("/blob/", 1)[1].split("/", 1)[1].split("#", 1)[0])
    return True


def revision_stamp(text):
    if type(text) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", text):
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


@dataclass(frozen=True)
class HistoricalCase:
    # In-process frozen registry maintained by a reviewer, not deserialized PR prose.
    case_id: str
    family: str
    mechanism: str
    pr_ref: str
    issue_ref: str
    corrective_commit: str
    affected_path: str
    affected_symbol: str
    finding_ref: str
    correction_ref: str
    regression_ref: str
    available_at: str
    review_level: str
    supersession: str
    lesson_id: str | None = None
    lesson_revision: str | None = None

    def qualified(self, cutoff, current_family):
        when, boundary = revision_stamp(self.available_at), revision_stamp(cutoff)
        return bool(
            when and boundary and when < boundary
            and type(current_family) is str and SLUG.fullmatch(current_family)
            and self.family != current_family
            and self.review_level == "independently-replayed" and self.supersession == "current"
            and SLUG.fullmatch(self.case_id) and SLUG.fullmatch(self.family)
            and self.mechanism in ACTIONS and oid(self.corrective_commit)
            and safe_path(self.affected_path) and SYM.fullmatch(self.affected_symbol)
            and all(public_ref(ref) for ref in self.references())
            and self.pr_ref.startswith(REPO_URL + "/pull/")
            and self.issue_ref.startswith(REPO_URL + "/issues/")
            and self.finding_ref.startswith(self.pr_ref + "#discussion_r")
            and self.correction_ref.startswith(f"{REPO_URL}/blob/{self.corrective_commit}/{self.affected_path}#L")
            and self.regression_ref.startswith(f"{REPO_URL}/blob/{self.corrective_commit}/")
        )

    def references(self):
        return self.pr_ref, self.issue_ref, self.finding_ref, self.correction_ref, self.regression_ref


@dataclass(frozen=True)
class Binding:
    """Review-approved mapping, not a guess from a function or filename.

    definition_span + exact blob pins the function; the line hashes are a
    separate, stricter relevance witness, not simply any changed line in it.
    """
    subject: Subject
    path: str
    blob: str
    symbol: str
    kind: str
    definition_span: tuple[int, int]
    anchor: tuple[tuple[int, str], ...]
    lesson_id: str
    lesson_revision: str
    lesson_ref: str
    mechanism: str
    evidence_class: str  # synthetic-replay or independently-reviewed
    lesson_visibility: str = "private"

    def valid(self):
        return (type(self.subject) is Subject and safe_path(self.path) and oid(self.blob)
                and type(self.symbol) is str and bool(SYM.fullmatch(self.symbol))
                and type(self.kind) is str and self.kind in {"function_definition", "class_definition"}
                and type(self.definition_span) is tuple and len(self.definition_span) == 2
                and all(type(x) is int and x >= 1 for x in self.definition_span)
                and self.definition_span[0] <= self.definition_span[1]
                and type(self.anchor) is tuple and len(self.anchor) <= 8
                and all(type(x) is tuple and len(x) == 2 and type(x[0]) is int
                        and self.definition_span[0] <= x[0] <= self.definition_span[1]
                        and type(x[1]) is str and HASH.fullmatch(x[1]) for x in self.anchor)
                and all(b[0] == a[0] + 1 for a, b in zip(self.anchor, self.anchor[1:]))
                and type(self.lesson_id) is str and bool(ID.fullmatch(self.lesson_id)) and revision_stamp(self.lesson_revision) is not None
                and public_ref(self.lesson_ref) and type(self.mechanism) is str and self.mechanism in ACTIONS
                and type(self.evidence_class) is str
                and self.evidence_class in {"synthetic-replay", "independently-reviewed"}
                and type(self.lesson_visibility) is str and self.lesson_visibility in {"private", "approved-public"})


@dataclass(frozen=True)
class Comparison:
    baseline: object
    structural: object
    trial_ran: bool


def compare(request, executor, obs):
    """Canonical algorithms, separate offline executions; never modifies request."""
    if request.structural_findings:
        raise ValueError("baseline-request-must-be-metadata-only")
    base = orchestrate_lesson_retrieval(request, execute_read=executor)
    findings = obs.shadow_findings()
    trial = (orchestrate_lesson_retrieval(replace(request, structural_findings=findings),
                                        execute_read=executor) if findings else base)
    return Comparison(base, trial, bool(findings))


def discover(history, bindings, obs, *, cutoff, family):
    # Separate hints; never passed as known IDs/authority or to the shortlist.
    if (len(history) > MAX_CASES or len(bindings) > MAX_CASES
            or len({case.case_id for case in history}) != len(history)):
        return ()
    if obs.status is not Coverage.OBSERVED:
        return ()
    qualified = [c for c in history if c.qualified(cutoff, family)]
    mechanisms = {}
    for case in qualified:
        key = (case.lesson_id, case.lesson_revision)
        mechanisms.setdefault(key, set()).add(case.mechanism)
    return tuple(sorted(
        (c for c in qualified
         if len(mechanisms[c.lesson_id, c.lesson_revision]) == 1
         and any(b.subject == obs.subject and _locate(b, obs) is not None
                 and b.mechanism == c.mechanism and b.lesson_id == c.lesson_id
                 and b.lesson_revision == c.lesson_revision for b in bindings)),
        key=lambda c: c.case_id,
    ))


def _locate(binding, obs):
    if type(binding) is not Binding or binding.subject != obs.subject or not binding.valid():
        return None
    for f in obs.examined:
        if (f.path, f.blob) != (binding.path, binding.blob):
            continue
        matching = [d for d in f.definitions
                    if (d.kind, d.name, d.line_start, d.line_end) ==
                    (binding.kind, binding.symbol, *binding.definition_span)]
        if len(matching) == 1:
            return f
    return None


def _anchor(binding, f):
    wanted = binding.anchor
    if not wanted or not any(set(wanted) <= set(h) for h in f.additions):
        return None
    lo, hi = wanted[0][0], wanted[-1][0]
    # A nested definition touching any requested line makes the outer anchor
    # ambiguous. Don't borrow a changed line from another definition.
    start, end = binding.definition_span
    if any(start <= d.line_start <= hi and lo <= d.line_end <= end
           and (d.kind, d.name, d.line_start, d.line_end) !=
               (binding.kind, binding.symbol, start, end)
           and (start < d.line_start or d.line_end < end) for d in f.definitions):
        return None
    return lo, hi


@dataclass(frozen=True)
class Advisory:
    subject: Subject
    path: str
    blob: str
    symbol: str
    line_start: int | None
    line_end: int | None
    lesson_id: str
    lesson_revision: str
    lesson_ref: str
    selection_status: str
    evidence_class: str
    mechanism: str
    recommended_check: str
    evidence_refs: tuple[str, ...]
    historical_case_ids: tuple[str, ...]
    scope_complete_for_pr: bool
    association_status: str = "advisory"
    coverage_status: str = "observed"
    authority_created: bool = False
    publishable: bool = False
    # Deliberately no raw code, provider rows, review bodies or lesson prose.


def associate(obs, selection, bindings, *, history=(), canonical=None):
    if (obs.status is not Coverage.OBSERVED or len(bindings) > MAX_CASES
            or selection.lesson_retrieval_status is not LessonRetrievalStatus.SUFFICIENT
            or selection.selection is None):
        return ()
    # One reviewed mapping per exact subject+lesson. Conflicting evidence
    # abstains rather than choosing by input order.
    by_lesson = {}
    for b in bindings:
        if (type(b) is Binding and b.subject == obs.subject
                and type(b.lesson_id) is str and type(b.lesson_revision) is str):
            # A malformed mapping for the same identity must not resolve a conflict.
            by_lesson.setdefault((b.lesson_id, b.lesson_revision), set()).add(b if b.valid() else None)
    advisories = []
    canonical_items = (() if canonical is None or canonical.selection is None
                       or canonical.lesson_retrieval_status is not LessonRetrievalStatus.SUFFICIENT
                       else canonical.selection.selected)
    canonical_keys = {(x.candidate.knowledge_id, x.candidate.source_revision) for x in canonical_items}
    for chosen in selection.selection.selected[:MAX_OUTPUT]:
        c = chosen.candidate
        key = (c.knowledge_id, c.source_revision)
        matches = by_lesson.get(key, ())
        if len(matches) != 1 or None in matches:
            continue
        b = next(iter(matches))
        if b.lesson_ref not in c.canonical_github_refs:
            continue
        f = _locate(b, obs)
        if f is None:
            continue
        anchor = _anchor(b, f)
        # No changed definition => not even a file advisory for this mapping.
        if not any(b.definition_span[0] <= n <= b.definition_span[1]
                   for h in f.additions for n, _ in h):
            continue
        line_start, line_end = anchor or (None, None)
        src = f"{REPO_URL}/blob/{b.subject.head}/{b.path}"
        if anchor:
            src += f"#L{line_start}" + (f"-L{line_end}" if line_start != line_end else "")
        accepted_cases = tuple(c for c in history[:MAX_CASES]
                               if c.lesson_id == b.lesson_id and c.lesson_revision == b.lesson_revision
                               and c.mechanism == b.mechanism)
        refs = tuple(dict.fromkeys((src, b.lesson_ref, *(c.regression_ref for c in accepted_cases))))
        mechanism, check = ACTIONS[b.mechanism]
        advisories.append(Advisory(
            obs.subject, b.path, b.blob, b.symbol, line_start, line_end,
            b.lesson_id, b.lesson_revision, b.lesson_ref,
            ("canonical-baseline-selected" if key in canonical_keys else "shadow-selected"),
            b.evidence_class, mechanism, check, refs,
            tuple(c.case_id for c in accepted_cases), not obs.omitted))
    return tuple(advisories)


def packet(obs, comparison, bindings, *, history=(), cutoff="", family="",
           discovery_report=None, discovery_subject=None):
    discovery_status = "not-requested"
    if discovery_report is not None:
        from .discovery_bridge import proposal_keys, restrict_bindings
        keys = proposal_keys(discovery_report, acquired_subject=discovery_subject, expected=obs.subject)
        bindings = restrict_bindings((b for b in bindings if type(b) is Binding), keys)
        discovery_status = "received-hints-only" if keys is not None else "report-unusable"
    candidates = discover(history, bindings, obs, cutoff=cutoff, family=family)
    annotations = associate(obs, comparison.structural, bindings, history=candidates,
                            canonical=comparison.baseline)
    def summary(r):
        # Explicit allowlist; CKR handoff text, raw references and IDs not selected
        # by a reviewed map do not enter the public draft path.
        d = r.retrieval_diagnostics
        return {"status": r.lesson_retrieval_status.value,
                "candidate_count": min(5, r.candidate_count),
                "selected_count": min(3, r.selected_count),
                "selected_ids": [i for i in r.selected_lesson_ids if ID.fullmatch(i)],
                "rejected_ids": [i for item in r.rejected_candidate_provenance
                                 if (i := item.get("lesson_id")) and ID.fullmatch(i)][:5],
                "incomplete_reason": d.get("incomplete_reason_code")}
    return {
        "shadow_only": True, "authority_created": False, "publishable": False,
        "subject": asdict(obs.subject), "coverage": obs.status.value,
        "requested": obs.requested, "examined": [f.path for f in obs.examined],
        "file_blobs": [{"path": f.path, "base_blob": f.base_blob,
                        "head_blob": f.blob} for f in obs.examined],
        "omitted": obs.omitted, "reasons": obs.reasons, "analyzer": obs.analyzer,
        "baseline": summary(comparison.baseline), "shadow": summary(comparison.structural),
        "structural_trial_ran": comparison.trial_ran,
        "historical_candidates_advisory": [c.case_id for c in candidates],
        "discovery_sidecar": discovery_status,
        "annotations": [asdict(a) for a in annotations],
        "live_admission_observed": False, "provider_dispatch_observed": False,
    }, annotations


def render(advisories, obs, exact_current, existing_fingerprints=(), *, bindings):
    """Pure draft renderer. Currentness here is a replay readback, not write approval."""
    if obs.subject != exact_current or obs.status is not Coverage.OBSERVED:
        return ()
    seen = set(tuple(existing_fingerprints)[:1000])
    output = []
    for a in sorted(advisories[:MAX_CASES], key=lambda x: (x.path, x.line_start or 0, x.lesson_id)):
        if (a.subject != exact_current or a.publishable is not False or a.authority_created is not False
                or a.association_status != "advisory" or (a.mechanism, a.recommended_check) not in ACTIONS.values()
                or a.evidence_class not in {"synthetic-replay", "independently-reviewed"}):
            continue
        f = next((f for f in obs.examined if (f.path, f.blob) == (a.path, a.blob)), None)
        if f is None:
            continue
        matching = {b for b in bindings[:MAX_CASES]
                    if _locate(b, obs) == f
                    and (b.lesson_id, b.lesson_revision, b.symbol, b.evidence_class, b.lesson_ref)
                    == (a.lesson_id, a.lesson_revision, a.symbol, a.evidence_class, a.lesson_ref)
                    and ACTIONS[b.mechanism] == (a.mechanism, a.recommended_check)}
        if len(matching) != 1:
            continue
        b = next(iter(matching))
        approved = _anchor(b, f)
        line, start = a.line_end, a.line_start
        if approved != (start, line):
            line = start = None
        if (type(line) is not int or type(start) is not int or not 0 <= line - start < 8
                or not any(set(range(start, line + 1)) <= {n for n, _ in h} for h in f.additions)):
            line = start = None
        # Only template text and built-in exact source links belong in a draft.
        # Only independently reviewed, explicitly public lesson provenance may
        # be included; private refs, review text and history URLs are never copied.
        goal = f"{REPO_URL}/blob/{a.subject.head}/{a.path}"
        if line is not None:
            goal += f"#L{start}" + (f"-L{line}" if start != line else "")
        body = (f"CKR advisory: {a.mechanism}\n\n"
                f"Verify: {a.recommended_check}\n\n"
                f"Evidence: {goal}\n\n"
                "Advisory only; not authorization or a confirmed defect.")
        if b.evidence_class == "independently-reviewed" and b.lesson_visibility == "approved-public":
            body += f"\n\nReviewed lesson: {b.lesson_id}, revision {b.lesson_revision}. Source: {b.lesson_ref}"
        if a.evidence_class == "synthetic-replay":
            body += " Offline fixture; do not publish."
        identity = [a.subject.repository_id, a.subject.pr, a.subject.head, a.path, a.blob,
                    start, line, a.mechanism]
        # Stable across whitespace/template updates and lesson source order.
        fingerprint = sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        payload = None
        if line is not None:
            payload = {"body": body, "commit_id": a.subject.head, "path": a.path,
                       "line": line, "side": "RIGHT"}
            if start != line:
                payload.update(start_line=start, start_side="RIGHT")
        output.append({"fingerprint": fingerprint, "publishable": False,
                       "subject_pr": a.subject.pr, "source_blob": a.blob,
                       "kind": "inline-draft" if payload else "unposted-file-advisory",
                       "path": a.path, "body": body, "github_payload": payload})
        if len(output) == MAX_OUTPUT:
            break
    return tuple(output)
