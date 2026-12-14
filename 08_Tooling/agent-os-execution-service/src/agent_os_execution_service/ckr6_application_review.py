"""Read-only CKR6 application review from EXISTING evidence owners.

This is a correlation/reporting seam, not an authorization gate. A selection
receipt, prompt construction, provider receipt, worker self-report and
independent criterion proof are different facts. The trusted caller must
acquire inputs through the existing protected host/CI readers; constructing
the typed inputs here does NOT authenticate their origins. This module reads
no external service, persists nothing and never publishes a public lesson.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .ckr6_lesson_fulfillment import CriterionProof, LandingSubject, LookupEvidence, LessonCheck
from .ckr6_model_gateway.contract import canonical_json, sha256_text
from .ckr_guidance_delivery import (
    LAUNCH_BOUND, ResolvedGuidance, SelectedLesson, guidance_identity_sha256,
    selection_from_verified_result, verify_guidance_delivery,
)
from .coding_worker_contract import CodingWorkerRequest, CodingWorkerResult, CodingWorkerStatus
from .lesson_learning_loop import (
    parse_receipt_comment, verify_receipt_against_result,
)

_STEPS = (
    "selection_verified", "launch_bound", "provider_received",
    "coder_change_reported", "use_receipts_correlated", "guardrail_qa_verified",
)


@dataclass(frozen=True, slots=True)
class ApplicationReview:
    """Evidence status only. Never a merge, coding or lesson-use authority."""

    reason: str
    pr_number: int | None
    head_sha: str | None
    steps: tuple[tuple[str, bool], ...]
    selected_lesson_ids: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "reason": self.reason,
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "steps": dict(self.steps),
            "selected_lesson_ids": list(self.selected_lesson_ids),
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
    independent_qa: object = None,
) -> ApplicationReview:
    """Join protected lookup, launch, Coder output, receipts and approved QA.

    A provider observation must be independently acquired. Claude CLI launch
    ordinarily proves only LAUNCH_BOUND, not PROVIDER_RECEIVED. An owner use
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

    def stop(reason: str) -> ApplicationReview:
        return ApplicationReview(reason, pr, head, tuple(flags.items()), ids)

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
            or type(launch_binding.get("launch_context_sha256")) is not str
            or len(launch_binding["launch_context_sha256"]) != 64
            or any(ch not in "0123456789abcdef" for ch in launch_binding["launch_context_sha256"])):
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
    if type(receipt_comments) is dict and set(receipt_comments) == set(ids):
        valid_receipts = True
        for item in selected:
            try:
                receipt = parse_receipt_comment(receipt_comments[item.lesson_id])
                if (receipt["disposition"] != "applied"
                        or receipt["task_ref"] !=
                        f"https://github.com/{subject.repository}/pull/{subject.pr_number}"
                        or receipt["outcome_ref"] !=
                        f"https://github.com/{subject.repository}/pull/{subject.pr_number}"
                        or verify_receipt_against_result(
                            receipt, result, result_comment_id=result_comment_id
                        ) is not None):
                    valid_receipts = False
                    break
            except (TypeError, ValueError, KeyError):
                valid_receipts = False
                break
        # Text correlation alone does not authenticate GitHub author/location.
        flags["use_receipts_correlated"] = valid_receipts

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
