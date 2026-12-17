"""Offline, authority-free writer relevance qualification using canonical CKR2.

A proposed catalog lesson is not evidence of live Notion eligibility. This
pre-publication check projects ONLY reviewed writer fields through the existing
CKR11 normalizer, then measures expected positives and hard negatives with
the existing CKR2 selector. Do not use its output for write or gate authority.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Mapping

from .catalog import entry_for


@dataclass(frozen=True)
class RelevanceReview:
    qualified: bool
    reason_codes: tuple[str, ...]
    positive_hits: int
    positive_total: int
    hard_negative_false_positives: int
    hard_negative_total: int
    publication_authorized: bool = False
    activation_authorized: bool = False


def _simulated_readback(values: Mapping[str, object]) -> dict[str, object]:
    """Project reviewed writer properties into Notion read shapes, offline only."""
    from .catalog import WRITABLE_TYPES
    props: dict[str, object] = {
        "Lesson ID": {"type": "unique_id", "unique_id": {"prefix": "LL", "number": 999999999}},
        # Synthetic eligibility inputs are NEVER evidence of actual owner activation.
        "Status": {"type": "select", "select": {"name": "New"}},
        "Surface Before Work?": {"type": "checkbox", "checkbox": True},
        # Notion returns an empty multi_select property even when no option is set.
        "Applies To": {"type": "multi_select", "multi_select": []},
    }
    from .writer import _lesson_properties

    for name, value in _lesson_properties(values).items():
        kind = WRITABLE_TYPES[name]
        if kind in ("title", "rich_text"):
            value[kind] = [
                {**item, "plain_text": item["text"]["content"]} for item in value[kind]
            ]
        props[name] = {"type": kind, **value}
    return {"object": "page", "last_edited_time": "2026-11-23T00:00:00.000Z", "properties": props}


def reader_contract_accepts(page: Mapping[str, object]) -> bool:
    """Structural CKR contract only, not proof of selection or activation."""
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, normalize_lesson_row,
    )

    normalized = normalize_lesson_row(page)
    return (
        not isinstance(normalized, LessonActivationSkip)
        and bool(normalized.canonical_github_refs)
        and not normalized.dropped_supporting_refs
        and bool(normalized.applicability_cases)
    )


def reviewed_reader_contract(values: Mapping[str, object]) -> bool:
    """Auto-enrolled lessons carry explicit applicability and reviewed metadata."""
    return reader_contract_accepts(_simulated_readback(values))


def qualify_reviewed_create(
    request_id: str,
    *,
    positive_requests: tuple[Any, ...],
    hard_negative_requests: tuple[Any, ...],
) -> RelevanceReview:
    """Evaluate an exact reviewed create entry; never inspect or write Notion.

    Every reviewed test case must be a genuine typed CodingKnowledgeRequest.
    A positive must select this lesson. A negative must select no lesson.
    Refuse missing metadata, missing tests, or oversized tests. This check is
    advisory review evidence: the synthetic Status/Surface inputs are not
    assertions about the real Notion page or its activation.
    """
    entry = entry_for(request_id)
    values = entry["properties"]
    if entry["target_lesson_id"] is not None:
        return RelevanceReview(False, ("create-entry-required",), 0, 0, 0, 0)
    return _qualify_readback(
        lambda: _simulated_readback(values), positive_requests, hard_negative_requests,
        reviewed_metadata_complete={"Area", "Learning Type", "Source Link"} <= set(values),
    )


def qualify_unenrolled_create(
    entry: object,
    *,
    expected_entry_digest: str,
    positive_requests: tuple[Any, ...],
    hard_negative_requests: tuple[Any, ...],
) -> RelevanceReview:
    """Qualify a novel staged create against independently obtained test cases.

    The protected caller obtains the digest and cases from verified evidence,
    not the proposal. The result has no write, activation or enrollment
    authority. Nothing is looked up by a catalog request ID.
    """
    from .auto_publish import reviewed_entry_digest
    from .catalog import SUPPORTING_SOURCE_LINKS, WRITABLE_TYPES, validate_entry

    try:
        if type(entry) is not dict or type(entry.get("properties")) is not dict:
            raise ValueError
        # Journal JSON encodes validated tuples as arrays. Decode only the
        # known collection-valued fields; the shared catalog validator
        # rejects malformed elements and all protected properties.
        values = {
            k: tuple(v) if type(v) is list and (
                k == SUPPORTING_SOURCE_LINKS or WRITABLE_TYPES.get(k) == "multi_select"
            ) else v
            for k, v in entry["properties"].items()
        }
        create = validate_entry({**entry, "properties": values})
        if create["target_lesson_id"] is not None:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        return RelevanceReview(False, ("novel-create-content-invalid",), 0, 0, 0, 0)
    if type(expected_entry_digest) is not str or reviewed_entry_digest(create) != expected_entry_digest:
        return RelevanceReview(False, ("novel-create-digest-mismatch",), 0, 0, 0, 0)
    return _qualify_readback(
        lambda: _simulated_readback(values), positive_requests, hard_negative_requests,
        reviewed_metadata_complete={"Area", "Learning Type", "Source Link"} <= set(values),
        require_explicit_applicability=True, require_no_known_ids=True,
    )


def _qualify_readback(
    read_page: Callable[[], Mapping[str, object]],
    positive_requests: tuple[Any, ...],
    hard_negative_requests: tuple[Any, ...],
    *,
    reviewed_metadata_complete: bool,
    require_explicit_applicability: bool = False,
    require_no_known_ids: bool = False,
) -> RelevanceReview:
    from agent_memory_context_manager.coding_knowledge_selection import (
        CodingKnowledgeRequest, SufficiencyStatus, select_coding_knowledge,
    )
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, _as_selection_candidate, normalize_lesson_row,
    )

    if (
        # Reject wrong containers before evaluating len() or concatenating.
        type(positive_requests) is not tuple or type(hard_negative_requests) is not tuple
        or not positive_requests or not hard_negative_requests
        or len(positive_requests) > 8 or len(hard_negative_requests) > 8
        or any(type(req) is not CodingKnowledgeRequest for req in positive_requests + hard_negative_requests)
    ):
        return RelevanceReview(False, ("bounded-review-scenarios-required",), 0, 0, 0, 0)

    if require_no_known_ids and any(
        req.known_knowledge_refs for req in positive_requests + hard_negative_requests
    ):
        return RelevanceReview(False, ("novel-create-known-id-refused",), 0, 0, 0, 0)
    if not reviewed_metadata_complete:
        return RelevanceReview(False, ("writer-relevance-metadata-incomplete",), 0, 0, 0, 0)
    normalized = normalize_lesson_row(read_page())
    if isinstance(normalized, LessonActivationSkip):
        return RelevanceReview(False, ("writer-ckr11-normalization-ineligible",), 0, 0, 0, 0)
    if require_explicit_applicability and (
        normalized.dropped_supporting_refs or not normalized.applicability_cases
    ):
        return RelevanceReview(False, ("lesson-applicability-incomplete",), 0, 0, 0, 0)
    candidate = _as_selection_candidate(normalized)
    # A canonical source may not be borrowed from the task's rule references.
    if not candidate.canonical_github_refs:
        return RelevanceReview(False, ("lesson-owned-provenance-required",), 0, 0, 0, 0)

    # These canonical CKR2 reasons carry more context than a generic
    # classification/keyword overlap. Do not turn a generic match into
    # semantic verification merely because an isolated selector says SUFFICIENT.
    context_reasons = frozenset({
        "verified-ckr6-mutation-context-match",
        "pr-refresh-reconciliation-text-match",
        "verified-notion-executor-outcome-match",
        "applicability-evidence-text-match",
        # A writer lesson has no independent library_name. CKR2's
        # "exact-library-match" here can be obtained by repeating the
        # lesson title as a library hint; it is a title echo, not evidence
        # that a real library-specific task requires the lesson.
    })

    def selection(req: CodingKnowledgeRequest) -> tuple[bool, bool]:
        result = select_coding_knowledge(req, (candidate,))
        matched = (
            result.sufficiency_status is SufficiencyStatus.SUFFICIENT
            and result.knowledge_refs == (candidate.knowledge_id,)
        )
        # Distinguish a successful algorithmic selection from a defensible
        # contextual selection. Neither proves semantic truth or authorizes a write.
        contextual = (
            matched
            and len(result.selected) == 1
            and bool(context_reasons.intersection(result.selected[0].reason_codes))
        )
        return matched, contextual

    positives = tuple(selection(req) for req in positive_requests)
    negatives = tuple(selection(req) for req in hard_negative_requests)
    positive_hits = sum(hit for hit, _ in positives)
    false_positives = sum(hit for hit, _ in negatives)
    reasons = []
    if positive_hits != len(positive_requests):
        reasons.append("expected-task-not-selected")
    if positive_hits and not all(contextual for _, contextual in positives):
        reasons.append("positive-relevance-basis-unverified")
    if false_positives:
        reasons.append("unrelated-task-false-positive")
    return RelevanceReview(
        not reasons, tuple(reasons), positive_hits, len(positive_requests),
        false_positives, len(hard_negative_requests),
    )


# Each automatic entry carries a bounded, reviewable no-ID applicability pair.
# Add new entries here alongside their catalog and manifest review.
_AUTOMATIC_CASES = {
    "ckr-4202-copy-versus-rename-scope": (
        "https://github.com/Blummer92/agent-os/pull/4202",
        "python",
        (
            ("Review changed-file projection in Git",
             ("qa feedback", "compare the Git changed paths to provider copy and rename rows")),
            # The independent task wording is not itself match evidence. The
            # second hint names the observed path-projection mechanism.
            ("A status C diff has an unchanged origin and a new destination. "
             "Validation counted both paths and refused the refresh as out of scope.",
             ("qa feedback", "git changed paths for a copied file with an unchanged source")),
        ),
        (
            ("Review read-only file history", ("qa feedback", "display-only file history")),
            ("Review unconditional style checks", ("qa feedback", "unconditional lint and formatting checks")),
        ),
    ),
    "ckr4189-workflow-owner-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "agent-os",
        (
            ("The PR-run verifier loads main, but an unprotected workflow declares the check", ("quality-assurance","CI checks claim protected authority while its workflow comes from a candidate revision",)),
            ("A code review flags trusted checkout as insufficient proof of check ownership", ("quality-assurance","CI job asserts protected authority yet workflow producer remains unverified",)),
        ),
        (
            ("Review advisory workflow formatting only", ("quality-assurance","purely advisory checks with no authority verdict",)),
            ("Repair pipeline notification labels, leaving the verification boundary intact", ("testing","workflow naming and presentation lint",)),
        ),
    ),
    "ckr4189-verifier-before-job-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("A protected main checkout cannot import the verifier during a required CI check", ("quality-assurance","checks load verifier code from protected ref before module exists",)),
            ("The policy checker starts before its independently hosted verifier is landed", ("quality-assurance","load protected verifier module after enabling CI check",)),
        ),
        (
            ("Refactor candidate-only unit test fixtures", ("testing","candidate-owned unit tests for parser formatting",)),
            ("Add a test file for a self-contained candidate package", ("testing","local packaging unit tests",)),
        ),
    ),
    "ckr4189-stale-run-early-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("The old SHA's CI check enters the job reader even though the run-head guard should reject it", ("testing","CI run head filters fail before job artifact retrieval",)),
            ("A verifier fetches jobs for a stale run after head checking", ("testing","stale run-head filter bypass before artifact retrieval",)),
        ),
        (
            ("Review ordinary CI artifact compression", ("testing","store compressed test reports",)),
            ("Write an offline markdown summary with no downstream fetch", ("testing","no downstream calls needed for offline summary",)),
        ),
    ),
    "ckr4189-exact-provider-receipt-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "agent-os",
        (
            ("A Coder was launched on a changed PR revision and its model receipt was not correlated", ("quality-assurance","lesson must guide model on pinned PR head and prove context receipt",)),
            ("An independent reviewer asks whether the provider received the selected lesson", ("quality-assurance","specific PR head lesson guide to model needs receiving proof",)),
        ),
        (
            ("Audit only which records rank in a search response", ("quality-assurance","retrieval only audit of search ranking",)),
            ("Document lesson taxonomy choices without a running model", ("testing","metadata classification without model invocation",)),
        ),
    ),
    "ckr4189-ca-by-descriptor-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "agent-os",
        (
            ("A service loads its private trusted root after the CA path was swapped", ("quality-assurance","custom TLS CA files replaced between validation and load",)),
            ("Certificate validation fails because an operator trust-anchor file is not parseable", ("quality-assurance","operator supplied TLS CA files unreadable PEM",)),
        ),
        (
            ("Update the platform CA store without a custom file", ("quality-assurance","ordinary system CA trust maintenance",)),
            ("Change a web UI stylesheet", ("testing","CSS layout and font sizing",)),
        ),
    ),
    "ckr4189-default-off-complete-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "agent-os",
        (
            ("An OFF switch still creates audit files and an overlong mode is interpreted as valid", ("failure-avoidance","enforcement mode files contain trailing bytes",)),
            ("A valid mode-file prefix followed by extra content activates a guarded service", ("failure-avoidance","enforcement mode files contain valid prefix then junk",)),
        ),
        (
            ("Adjust an unrelated feature flag", ("testing","unprivileged feature flags for menus",)),
            ("Replace user interface labels", ("testing","translation labels for UI",)),
        ),
    ),
    "ckr4189-prepost-retry-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "agent-os",
        (
            ("GitHub GET failed before POST while a journal claim remains pending", ("quality-assurance","durable claim precedes external POST and preflight GET failed",)),
            ("Remote currentness check refuses before the write while the original reservation stays consumed", ("quality-assurance","external POST requires durable claim and proven prewrite failure",)),
        ),
        (
            ("The POST timed out with unknown commit state", ("quality-assurance","write attempt status unknown after HTTP timeout",)),
            ("Tune a pure selection function with no network", ("testing","pure function no external write",)),
        ),
    ),
    "ckr4189-journal-time-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("A restarted workflow accepts an impossible future-dated GitHub receipt", ("quality-assurance","durable remote receipt reconciliation with future timestamp",)),
            ("A pending claim has a naive UTC timestamp and cannot be safely recovered", ("quality-assurance","remote receipt reconciliation when journal timestamp is invalid",)),
        ),
        (
            ("Refactor in-memory queue iteration", ("testing","memory only tasks without remote state",)),
            ("Validate a function returning local integers", ("testing","local pure arithmetic inputs",)),
        ),
    ),
    "ckr4189-journal-write-all-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("The claim journal receives a short syscall write and is then renamed as complete", ("quality-assurance","low level journal persistence with partial os.write",)),
            ("Crash recovery cannot parse a durable claim after a partial write", ("quality-assurance","journal persistence fsync rename after short write",)),
        ),
        (
            ("Use storage with verified complete-write guarantees", ("testing","storage interfaces with verified complete write guarantees",)),
            ("Change unit test data names", ("testing","refactor labels in fixtures",)),
        ),
    ),
    "ckr4189-fifo-before-check-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("Journal recovery hangs because a FIFO appears in a private state directory", ("quality-assurance","private state directories contain replaceable FIFO entries",)),
            ("Audit open blocks on substituted special file before type validation", ("quality-assurance","private replaceable entries in audit state directory",)),
        ),
        (
            ("Read immutable bundled configuration resources", ("testing","immutable packaged resources only",)),
            ("Generate a CSS bundle", ("testing","frontend styling build",)),
        ),
    ),
    "ckr4189-observer-nonblocking-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("An audit sink stalls the gateway's shared invocation lock", ("quality-assurance","logging and metrics block execution gateway calls",)),
            ("Unrelated model sessions wait on a slow diagnostic append", ("quality-assurance","execution gateway logging metrics sink blocked",)),
        ),
        (
            ("Inspect a mandatory authorization log", ("quality-assurance","mandatory authorization logging policy",)),
            ("Build images for a dashboard", ("testing","graphic export pipeline",)),
        ),
    ),
    "ckr4189-audit-write-all-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("A short append writes only half of the audit JSON line", ("quality-assurance","direct low level audit appends truncate evidence",)),
            ("A completed audit fsync is followed by unparsable partial record", ("quality-assurance","audit appends use low level os.write single short call",)),
        ),
        (
            ("Use a transactional audit store that guarantees completeness", ("testing","verified complete write storage abstraction",)),
            ("Update a UI accessibility caption", ("testing","interface caption support",)),
        ),
    ),
    "ckr4189-rpc-frame-size-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("A worker sends an oversized newline-terminated JSON frame and bypasses the cap", ("testing","line delimited worker RPC frame size overflow",)),
            ("The RPC transport reads the entire huge line before applying its size check", ("testing","worker RPC line delimited oversized newline",)),
        ),
        (
            ("Audit a protocol with built-in framing byte caps", ("testing","externally size enforced framed protocols",)),
            ("Fix a CLI help string", ("testing","readme typo and usage text",)),
        ),
    ),
    "ckr4189-strict-junit-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("CI reports success while fewer JUnit testcases are emitted than declared", ("testing","CI gates consuming JUnit evidence with fewer emitted testcases",)),
            ("Mandatory privileged witness skipped but the aggregate job still passes", ("testing","JUnit evidence count for CI gates omits witness testcase",)),
        ),
        (
            ("Run one exploratory local calculation", ("testing","exploratory local tests only",)),
            ("Improve a release notes paragraph", ("testing","documentation punctuation fixes",)),
        ),
    ),
    "ckr4189-real-isolated-worker-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("A test launcher bypasses the production sandbox and claims worker isolation succeeded", ("quality-assurance","sandboxed coding worker claims using fake spawn",)),
            ("Privileged CI witness is skipped while the host spawner is untested", ("quality-assurance","coding worker sandboxed claims exercised by a fake host",)),
        ),
        (
            ("Unit test an ordinary helper process", ("testing","ordinary test only subprocesses",)),
            ("Change README examples for a subprocess library", ("testing","documentation for subprocess options",)),
        ),
    ),
    "ckr4189-recursive-input-20261217": (
        "https://github.com/Blummer92/agent-os/pull/4189",
        "python",
        (
            ("External nested Mapping causes a RecursionError during guidance receipt validation", ("quality-assurance","nested external structured evidence with recursive mappings",)),
            ("Reader accepts a self-referential evidence map even though it should emit a bounded refusal", ("quality-assurance","structured evidence nested recursive input",)),
        ),
        (
            ("Validate known-flat numbers and strings", ("testing","prevalidated flat scalar records",)),
            ("Reformat documentation prose", ("testing","markdown list cleanup",)),
        ),
    ),

}


def _automatic_requests(request_id: str):
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest

    cases = _AUTOMATIC_CASES.get(request_id)
    if cases is None:
        return None
    ref, ecosystem, positives, negatives = cases

    def request(case):
        description, hints = case
        return CodingKnowledgeRequest(
            task_reference=description,
            ecosystem_hints=(ecosystem,),
            capability_keywords=hints,
            canonical_rule_refs=(ref,),
            specialized_knowledge_required=True,
        )

    return tuple(map(request, positives)), tuple(map(request, negatives))


def qualify_automatic_enrollment(request_id: str) -> bool:
    """Missing independently authored scenarios fail closed before mutation."""
    requests = _automatic_requests(request_id)
    if requests is None:
        return False
    return qualify_reviewed_create(
        request_id, positive_requests=requests[0], hard_negative_requests=requests[1],
    ).qualified


def qualify_active_readback(request_id: str, page: Mapping[str, object]) -> bool:
    """Use actual page properties, never synthetic activation. Not live discovery."""
    requests = _automatic_requests(request_id)
    if requests is None:
        return False
    return _qualify_readback(
        lambda: page, *requests, reviewed_metadata_complete=True, require_explicit_applicability=True,
    ).qualified
