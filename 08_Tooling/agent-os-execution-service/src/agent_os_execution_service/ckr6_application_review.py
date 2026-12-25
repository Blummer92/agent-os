"""Read-only CKR6 application review from EXISTING evidence owners.

This is a correlation/reporting seam, not an authorization gate. A selection
receipt, prompt construction, provider receipt, worker self-report and
independent criterion proof are different facts. The trusted caller must
acquire inputs through the existing protected host/CI readers; constructing
the typed inputs here does NOT authenticate their origins. This module reads
no external service, persists nothing and never publishes a public lesson.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .ckr6_lesson_fulfillment import CriterionProof, LandingSubject, LookupEvidence, LessonCheck
from .ckr6_model_gateway.contract import canonical_json, sha256_text
from .ckr6_model_gateway.provider import PROVIDER_REQUEST_ID
from .ckr_guidance_delivery import (
    LAUNCH_BOUND, PROVIDER_RECEIVED, ResolvedGuidance, SelectedLesson, guidance_identity_sha256,
    selection_from_verified_result, verify_guidance_delivery,
)
from .coding_worker_contract import CodingWorkerRequest, CodingWorkerResult, CodingWorkerStatus
from .lesson_learning_loop import (
    parse_receipt_comment, verify_receipt_against_result,
)

# Per-lesson lifecycle vocabulary (#4310). Each value is the strongest state
# the supplied evidence supports; none of them is causal proof or authority.
DELIVERY_STATES = ("provider-received", "launch-bound", "not-observed")
REVIEW_STATES = ("receipt-bound", "receipt-invalid", "absent")
DISPOSITIONS = ("applied-claimed", "unsupported-applied-claim", "not-material", "declined", "none")
INDEPENDENT_STATES = ("criterion-verified", "not-verified")

_STEPS = (
    "selection_verified", "launch_bound", "provider_received",
    "coder_change_reported", "use_receipts_correlated", "guardrail_qa_verified",
)


@dataclass(frozen=True, slots=True)
class LessonDisposition:
    """Selected -> delivered -> reviewed -> disposition -> independent, per lesson.

    ``applied-claimed`` needs a head-bound owner receipt AND at least a
    launch-bound delivery of the exact selected guidance; an applied receipt
    without delivery is ``unsupported-applied-claim``. ``not-material`` is a
    bound ``skipped/not-relevant-to-task`` receipt: the justified outcome for
    a lexically selected lesson whose situation does not apply. ``declined``
    keeps the other finite skipped reasons. ``independent`` reflects only the
    existing protected criterion proof, never the receipt.
    """

    lesson_id: str
    source_revision: str
    delivery: str
    review: str
    disposition: str
    reason_code: str | None
    independent: str

    def as_dict(self) -> dict[str, object]:
        return {
            "lesson_id": self.lesson_id, "source_revision": self.source_revision,
            "selected": True, "delivery": self.delivery, "review": self.review,
            "disposition": self.disposition, "reason_code": self.reason_code,
            "independent": self.independent, "causal_application_proven": False,
        }


@dataclass(frozen=True, slots=True)
class ApplicationReview:
    """Evidence status only. Never a merge, coding or lesson-use authority."""

    reason: str
    pr_number: int | None
    head_sha: str | None
    steps: tuple[tuple[str, bool], ...]
    selected_lesson_ids: tuple[str, ...] = ()
    lessons: tuple[LessonDisposition, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "reason": self.reason,
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "steps": dict(self.steps),
            "selected_lesson_ids": list(self.selected_lesson_ids),
            "lessons": [item.as_dict() for item in self.lessons],
            "causal_application_proven": False,
            "execution_authorized": False,
            "merge_authorized": False,
        }


def review_lesson_application(
    *, lookup: object, result: object, result_comment_id: object,
    launch_binding: object = None, provider_claim: object = None,
    provider_observations: object = None, resolved_guidance: object = None,
    worker_request: object = None, worker_result: object = None,
    receipt_comments: object = None,
    independent_qa: object = None, provider_delivery: object = None,
) -> ApplicationReview:
    """Join protected lookup, launch, Coder output, receipts and approved QA.

    A provider observation must be independently acquired. Claude CLI launch
    ordinarily proves only LAUNCH_BOUND, not PROVIDER_RECEIVED. On the
    ModelGateway route ``provider_delivery`` is the gateway's text-free
    ``provider-guidance-received`` record (see ``gateway_delivery_inputs``):
    the receiving-boundary check already ran against the request bytes the
    provider acknowledged, so it is accepted only when it names this exact
    composition claim, launch context and selection identity. An owner use
    receipt is a bounded assertion, never proof of a changed approach.
    QA is counted only when the trusted fulfillment check verified criteria
    for the same exact head and all selected lesson identities.
    """
    subject = lookup.subject if type(lookup) is LookupEvidence else None
    pr = subject.pr_number if type(subject) is LandingSubject else None
    head = subject.head_sha if type(subject) is LandingSubject else None
    selected = lookup.selected if type(lookup) is LookupEvidence else ()
    valid_selection_shape = (
        type(selected) is tuple
        and all(type(item) is SelectedLesson for item in selected)
    )
    ids = tuple(item.lesson_id for item in selected) if valid_selection_shape else ()
    flags = dict.fromkeys(_STEPS, False)

    def bound_receipt(item: SelectedLesson) -> dict[str, object] | None:
        """The owner receipt for this lesson, bound to this PR and result, or None.

        The head is bound through the chain receipt -> result comment ->
        lookup (request naming the exact head); a receipt for another result,
        lesson, revision or task never binds.
        """
        # Only plain, bounded receipt maps can be trusted here; a missing
        # lesson or malformed receipt is invalid without probing custom mappings.
        if type(receipt_comments) is not dict:
            return None
        pull_url = f"https://github.com/{subject.repository}/pull/{subject.pr_number}"
        try:
            receipt = parse_receipt_comment(receipt_comments[item.lesson_id])
            if (receipt["lesson_id"] != item.lesson_id
                    or receipt["task_ref"] != pull_url or receipt["outcome_ref"] != pull_url
                    or verify_receipt_against_result(
                        receipt, result, result_comment_id=result_comment_id
                    ) is not None):
                return None
        except (TypeError, ValueError, KeyError):
            return None
        return receipt

    def lifecycle() -> tuple[LessonDisposition, ...]:
        if not flags["selection_verified"]:
            return ()
        delivery = ("provider-received" if flags["provider_received"]
                    else "launch-bound" if flags["launch_bound"] else "not-observed")
        independent = "criterion-verified" if flags["guardrail_qa_verified"] else "not-verified"
        rows = []
        for item in selected:
            present = type(receipt_comments) is dict and item.lesson_id in receipt_comments
            receipt = bound_receipt(item)
            if receipt is None:
                review, disposition, code = ("receipt-invalid" if present else "absent"), "none", None
            else:
                review, code = "receipt-bound", receipt["reason_code"]
                if receipt["disposition"] == "applied":
                    disposition = ("unsupported-applied-claim" if delivery == "not-observed"
                                   else "applied-claimed")
                else:
                    disposition = "not-material" if code == "not-relevant-to-task" else "declined"
            rows.append(LessonDisposition(
                item.lesson_id, item.source_revision, delivery, review, disposition, code, independent,
            ))
        return tuple(rows)

    def stop(reason: str) -> ApplicationReview:
        return ApplicationReview(reason, pr, head, tuple(flags.items()), ids, lifecycle())

    if (type(lookup) is not LookupEvidence or type(subject) is not LandingSubject
            or subject.ckr6_thread_number is None
            or type(result) is not dict or type(result_comment_id) is not int
            or result_comment_id < 1 or not selected):
        return stop("selection-unverified")
    # The exact selection comparison below already refuses non-tuples and
    # non-SelectedLesson items; repeating that shape guard here is redundant.
    try:
        actual = selection_from_verified_result(result)
        if (actual != selected
                or result.get("request_comment_id") != lookup.request_comment_id
                or result.get("repository") != subject.repository
                or result.get("issue_number") not in (subject.pr_number, *subject.linked_issue_numbers)
                or sha256_text(canonical_json(result)) != lookup.result_sha256):
            return stop("selection-unverified")
    except (TypeError, ValueError, KeyError, RuntimeError, AttributeError, RecursionError):
        return stop("selection-unverified")

    flags["selection_verified"] = True
    identity = guidance_identity_sha256([
        (item.lesson_id, item.source_revision, item.guidance_sha256)
        for item in selected
    ])
    if (type(launch_binding) is not dict
            or set(launch_binding) != {
                "classification", "guidance_identity_sha256", "launch_context_sha256",
            }
            or launch_binding.get("classification") != LAUNCH_BOUND
            or launch_binding.get("guidance_identity_sha256") != identity
            or not _hex64(launch_binding.get("launch_context_sha256"))):
        return stop("launch-unverified")
    flags["launch_bound"] = True

    # Provider evidence must describe the SAME prompt that the protected
    # Scheduler recorded, not an otherwise-valid prompt for a different task.
    if (type(provider_claim) is dict
            and provider_claim.get("context_sha256") != launch_binding["launch_context_sha256"]):
        return stop("provider-receipt-unverified")

    # This check cannot be replaced by the launch's own digest or worker prose.
    if (type(resolved_guidance) is tuple
            and len(resolved_guidance) == len(selected)
            and all(type(g) is ResolvedGuidance and
                    (g.lesson_id, g.source_revision, g.digest) ==
                    (s.lesson_id, s.source_revision, s.guidance_sha256)
                    for g, s in zip(resolved_guidance, selected))
            and provider_claim is not None and provider_observations is not None):
        flags["provider_received"] = (
            verify_guidance_delivery(provider_claim, provider_observations, resolved_guidance) is None
        )
    elif provider_delivery is not None:
        flags["provider_received"] = _gateway_delivery_matches(
            provider_delivery, provider_claim, identity, len(selected),
        )

    # The Claude adapter intentionally leaves tests_run empty: tests are
    # independently verified by the later protected QA criterion, not a worker
    # self-report. Require changed files and a patch reference here, not tests.
    # Coder's report must correspond to the same task, canonical request,
    # approved scope and exact head; a successful unrelated task proves nothing.
    if (type(worker_request) is CodingWorkerRequest
            and type(worker_result) is CodingWorkerResult
            and worker_request.task_id == subject.task_id
            and worker_request.repository == subject.repository
            and worker_request.issue_or_handoff_identity in (
                str(subject.pr_number), f"issue:{subject.pr_number}",
                *(identity for number in subject.linked_issue_numbers
                  for identity in (str(number), f"issue:{number}")),
            )
            and worker_result.request_id == worker_request.request_id
            and worker_result.task_id == worker_request.task_id
            and worker_result.base_sha == worker_request.base_sha
            and worker_result.workspace_identity == worker_request.workspace_identity
            and worker_result.status is CodingWorkerStatus.COMPLETED
            and worker_result.repository == subject.repository
            and worker_result.result_sha_or_none == head
            and bool(worker_result.files_changed)
            and bool(worker_result.patch_identity_or_none)
            and all(any(path == allowed or path.startswith(allowed + "/")
                        for allowed in worker_request.allowed_paths)
                    for path in worker_result.files_changed)
            and not worker_result.scope_violation_paths):
        flags["coder_change_reported"] = True

    # A receipt can be correlated but never proves provider read or compliance.
    # Text correlation alone does not authenticate GitHub author/location.
    if type(receipt_comments) is dict and set(receipt_comments) == set(ids):
        flags["use_receipts_correlated"] = all(
            (receipt := bound_receipt(item)) is not None and receipt["disposition"] == "applied"
            for item in selected
        )

    # A successful job, selected lesson, receipt or prompt is NOT independent QA.
    # Require the separately obtained protected fulfillment result and all
    # criterion proofs bound to exactly this lookup (including full PR head).
    if (type(independent_qa) is LessonCheck and independent_qa.passed is True
            and independent_qa.reason == "all-criteria-independently-verified"
            and bool(independent_qa.proofs)
            and all(type(proof) is CriterionProof
                    and type(proof.lookup) is LookupEvidence
                    and proof.lookup == lookup and proof.lesson in selected
                    and all(type(number) is int and number > 0 for number in (
                        proof.workflow_run_id, proof.run_attempt,
                        proof.job_id, proof.artifact_id,
                    ))
                    for proof in independent_qa.proofs)
            and {proof.lesson.lesson_id for proof in independent_qa.proofs} == set(ids)):
        flags["guardrail_qa_verified"] = True

    for step, reason in (
        ("provider_received", "provider-receipt-unverified"),
        ("coder_change_reported", "coder-change-unverified"),
        ("use_receipts_correlated", "use-receipts-unverified"),
        ("guardrail_qa_verified", "guardrail-qa-unverified"),
    ):
        if not flags[step]:
            return stop(reason)
    return stop("application-evidence-complete-causality-unproven")


def _hex64(value: object) -> bool:
    return type(value) is str and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _gateway_delivery_matches(delivery: object, claim: object, identity: str, count: int) -> bool:
    """The gateway's receiving-boundary pass for exactly this claim (the caller
    has already bound the claim's context to the launch binding)."""
    return (type(delivery) is dict and type(claim) is dict
            and set(delivery) - {"seq", "ts"} == {
                "event", "classification", "context_sha256", "guidance_identity_sha256",
                "body_sha256", "provider_request_id"}
            and delivery["event"] == "provider-guidance-received"
            and delivery["classification"] == PROVIDER_RECEIVED
            and set(claim) - {"seq", "ts"} == {
                "event", "lesson_count", "context_sha256", "guidance_identity_sha256", "selection_provenance"}
            and claim.get("event") == "advisory-guidance-composed"
            and claim.get("selection_provenance") == "verified"
            and claim.get("lesson_count") == count
            and delivery["context_sha256"] == claim.get("context_sha256")
            and delivery["guidance_identity_sha256"] == claim.get("guidance_identity_sha256") == identity
            and _hex64(delivery["body_sha256"])
            and type(delivery["provider_request_id"]) is str
            and PROVIDER_REQUEST_ID.fullmatch(delivery["provider_request_id"]) is not None)


# A trace that also records a failed call, an unverified delivery or a stopped
# boundary contradicts a receiving-boundary pass, however the rest is ordered.
_CONTRADICTS_DELIVERY = frozenset({"provider-guidance-unverified", "model-call-failed", "boundary-stopped"})


def gateway_delivery_inputs(events: object) -> dict[str, object]:
    """Review inputs from ONE ModelGateway invocation trace (``InvocationOutcome.trace``).

    The gateway's single-use receipt binds the composed prompt to its one
    dispatch, so a composition claim that was consumed and then dispatched is
    the launch binding of this route. Returns ``{}`` (nothing proven) unless
    the trace shows, in order: one composition claim, receipt consumption,
    model call start and completion, then one receiving-boundary pass, and
    records no failed call, unverified delivery or stopped boundary. The claim
    is accepted only with exactly the keys the gateway records, so an extra
    assertion such as ``applied`` is refused. Trace order is list order;
    ``seq`` is not consulted. The trace is the trusted gateway's own log, not
    provider-side corroboration, and is not bound to a task prompt.
    """
    if type(events) not in (list, tuple) or not all(type(e) is dict for e in events):
        return {}
    names = [e.get("event") for e in events]
    order = ("advisory-guidance-composed", "receipt-consumed", "model-call-started",
             "model-call-completed", "provider-guidance-received")
    if any(names.count(name) != 1 for name in order) or _CONTRADICTS_DELIVERY.intersection(names):
        return {}
    positions = [names.index(name) for name in order]
    if positions != sorted(positions):
        return {}
    claim, delivery = events[positions[0]], events[positions[-1]]
    if not _hex64(claim.get("context_sha256")) or not _hex64(claim.get("guidance_identity_sha256")):
        return {}
    return {
        "launch_binding": {
            "classification": LAUNCH_BOUND,
            "guidance_identity_sha256": claim["guidance_identity_sha256"],
            "launch_context_sha256": claim["context_sha256"],
        },
        "provider_claim": dict(claim),
        "provider_delivery": dict(delivery),
    }


_GATEWAY_STATE_PHASES = frozenset({
    "model-call-started", "model-call-completed", "model-call-failed",
    "provider-guidance-received", "provider-guidance-unverified",
})
_STATE_REASON = re.compile(r"[a-z][a-z0-9-]{0,63}")


def _once_in_order(names: list, order: tuple) -> bool:
    if any(names.count(name) != 1 for name in order):
        return False
    positions = [names.index(name) for name in order]
    return positions == sorted(positions)


def gateway_delivery_state(events: object) -> dict[str, object]:
    """What ONE ModelGateway invocation trace proves about guidance delivery.

    A text-free reading of events the gateway already records (also valid on
    the sanitized audit copy). The review's ``delivery`` field keeps its three
    values and only ever reads ``provider-received``; this keeps the states it
    collapses into ``not-observed`` apart:

    - ``provider-received``: exactly the ordered receiving-boundary pass of
      ``gateway_delivery_inputs``.
    - ``attempted-unverified`` (with ``reason``): the call completed but the
      receiving-boundary check did not pass.
    - ``provider-call-failed``: guidance was composed and dispatched and the
      provider call failed, so nothing was received.
    - ``not-dispatched``: guidance was composed but no model call started.
    - ``not-checked``: no guidance was composed, so there was nothing to check.
    - ``invalid-trace``: duplicated, reordered or contradictory events. Nothing
      is proven and no other state is claimed.
    """
    if type(events) not in (list, tuple) or not all(type(e) is dict for e in events):
        return {"state": "invalid-trace"}
    if gateway_delivery_inputs(events):
        return {"state": "provider-received"}
    names = [e.get("event") for e in events]
    claims = names.count("advisory-guidance-composed")
    seen = {name for name in names if name in _GATEWAY_STATE_PHASES}
    if claims == 0:
        if seen & {"provider-guidance-received", "provider-guidance-unverified"}:
            return {"state": "invalid-trace"}
        return {"state": "not-checked"}
    if claims != 1:
        return {"state": "invalid-trace"}
    head = ("advisory-guidance-composed", "receipt-consumed", "model-call-started")
    if not seen:
        return {"state": "not-dispatched"}
    if seen == {"model-call-started", "model-call-failed"} and _once_in_order(names, head + ("model-call-failed",)):
        failed = events[names.index("model-call-failed")]
        if failed.get("reason") == "provider-call-failed":
            return {"state": "provider-call-failed"}
    if seen == {"model-call-started", "model-call-completed", "provider-guidance-unverified"} and _once_in_order(
            names, head + ("model-call-completed", "provider-guidance-unverified")):
        reason = events[names.index("provider-guidance-unverified")].get("reason")
        return {"state": "attempted-unverified",
                "reason": reason if type(reason) is str and _STATE_REASON.fullmatch(reason) else "redacted"}
    return {"state": "invalid-trace"}


def gateway_audit_delivery_inputs(record: object, lookup: object) -> dict[str, object]:
    """Review inputs from one durable ``ckr6-gateway`` audit record (sanitized trace).

    The record must be an admitted invocation answered by exactly the CKR6
    request and result this review's lookup names; otherwise nothing is proven.
    """
    if (type(record) is not dict or type(lookup) is not LookupEvidence
            or record.get("kind") != "ckr6-gateway" or record.get("admitted") is not True
            or record.get("request_comment_id") != lookup.request_comment_id
            or record.get("result_sha256") != lookup.result_sha256):
        return {}
    return gateway_delivery_inputs(record.get("events"))
