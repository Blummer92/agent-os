"""Protected, explicitly human-approved GitHub merge executor.

Not an authorization issuer. The trusted host supplies the CURRENT merge
applicability evaluator, a per-call runtime human approval-card port and the
native GitHub merge port. None may come from a PR checkout or worker payload.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .merge_applicability import _bound_merge_message, require_bound_merge_message


class GovernedMergeBlocked(ValueError):
    """No GitHub merge call was made."""


class GovernedMergeUnconfirmed(RuntimeError):
    """A GitHub merge call may have landed; reconcile before any retry."""


_BINDING_FIELDS = (
    "repository", "pr_number", "expected_head_sha", "observed_head_sha",
    "observed_base_sha", "expected_method", "authorization_id",
    "authorization_revision", "authorization_expires_at",
)


def _binding(receipt: object) -> dict:
    if type(receipt) is not dict:
        raise GovernedMergeBlocked("merge-executor-admission-unavailable")
    canonical = receipt.get("canonical_applicability_result")
    human = receipt.get("human_origin_attestation")
    bound = human.get("binding") if type(human) is dict else None
    if (receipt.get("status") != "awaiting-human-attestation"
            or receipt.get("dispatch_checks_passed") is not True
            or receipt.get("merge_authorized") is not False
            or receipt.get("canonical_applicability_evaluated") is not True
            or type(canonical) is not dict
            or canonical.get("status") != "applicable"
            or canonical.get("merge_authorized") is not True
            or type(human) is not dict
            or human.get("status") != "required-not-observed"
            or human.get("mechanism") != "runtime-human-approval-card"
            or type(bound) is not dict):
        raise GovernedMergeBlocked("merge-executor-admission-unverified")
    repo, pr, sha, method = (
        receipt.get("repository"), receipt.get("pr_number"),
        receipt.get("expected_head_sha"), receipt.get("expected_method"))
    if (type(repo) is not str or not repo
            or type(pr) is not int or pr < 1
            or type(sha) is not str or len(sha) != 40
            or any(c not in "0123456789abcdef" for c in sha)
            or receipt.get("observed_head_sha") != sha
            or type(receipt.get("observed_base_sha")) is not str
            or len(receipt["observed_base_sha"]) != 40
            or any(c not in "0123456789abcdef" for c in receipt["observed_base_sha"])
            or not isinstance(receipt.get("authorization_id"), str)
            or not isinstance(receipt.get("authorization_revision"), str)
            or not isinstance(receipt.get("authorization_expires_at"), str)
            or canonical.get("authorization_id") != receipt["authorization_id"]
            or canonical.get("authorization_revision") != receipt["authorization_revision"]
            # GitHub does not guarantee custom merge text for rebase merges.
            or method not in ("merge", "squash")):
        raise GovernedMergeBlocked("merge-executor-binding-invalid")
    expected = _bound_merge_message(pr, sha)
    try:
        require_bound_merge_message(receipt, **expected)
    except ValueError:
        raise GovernedMergeBlocked("merge-executor-message-unverified") from None
    for name, value in (
        ("repository", repo), ("pr_number", pr), ("head_sha", sha),
        ("base_sha", receipt["observed_base_sha"]), ("base_branch", "main"),
        ("merge_method", method),
        ("authorization_id", receipt["authorization_id"]),
        ("authorization_revision", receipt["authorization_revision"]),
        ("merge_message", expected),
    ):
        if bound.get(name) != value:
            raise GovernedMergeBlocked("merge-executor-binding-invalid")
    if not bound.get("changed_scope_fingerprint"):
        raise GovernedMergeBlocked("merge-executor-scope-unavailable")
    return dict(bound)


def execute_governed_merge(
    original_receipt: object, *,
    evaluate_current: Callable[[], dict[str, Any]],
    request_human_approval: Callable[[Mapping[str, object]], bool],
    native_merge: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Run one native merge with only the exact bound title and message.

    Host ports must be installed outside candidate-controlled code. Approval
    must invoke a fresh, task-bound runtime human card, never a standing grant.
    The evaluator must re-read live GitHub, reviews, checks and owner authority.
    """
    if not all(callable(x) for x in (
            evaluate_current, request_human_approval, native_merge)):
        raise GovernedMergeBlocked("merge-executor-host-ports-missing")
    original = _binding(original_receipt)
    current = evaluate_current()
    if (_binding(current) != original
            or any(current.get(k) != original_receipt.get(k)
                   for k in _BINDING_FIELDS)):
        raise GovernedMergeBlocked("merge-executor-stale-before-approval")
    if request_human_approval(dict(original)) is not True:
        raise GovernedMergeBlocked("merge-executor-human-approval-required")
    # A human card tap can outlive the exact head, checks, scope or owner grant.
    latest = evaluate_current()
    if (_binding(latest) != original
            or any(latest.get(k) != current.get(k) for k in _BINDING_FIELDS)
            or latest.get("canonical_applicability_result")
            != current.get("canonical_applicability_result")):
        raise GovernedMergeBlocked("merge-executor-stale-after-approval")
    pr, sha, repo = (
        latest["pr_number"], latest["expected_head_sha"], latest["repository"])
    message = _bound_merge_message(pr, sha)
    require_bound_merge_message(latest, **message)
    # No caller-supplied custom message can reach the native GitHub API.
    try:
        result = native_merge(
            repository_full_name=repo, pr_number=pr,
            merge_method=latest["expected_method"], expected_head_sha=sha,
            commit_title=message["commit_title"],
            commit_message=message["commit_message"])
    except Exception:
        # Ambiguous write: do not try again; reconcile through GitHub readback.
        raise GovernedMergeUnconfirmed("merge-executor-native-unconfirmed") from None
    if (type(result) is not dict or result.get("merged") is not True
            or type(result.get("sha")) is not str or len(result["sha"]) != 40
            or any(c not in "0123456789abcdef" for c in result["sha"])):
        raise GovernedMergeUnconfirmed("merge-executor-native-unconfirmed")
    # Does not close issues, stage learning or claim terminal acceptance.
    return {
        "status": "merge-api-reported-success", "repository": repo,
        "pr_number": pr, "source_head_sha": sha, "merge_commit_sha": result["sha"],
    }


__all__ = ["GovernedMergeBlocked", "GovernedMergeUnconfirmed",
           "execute_governed_merge"]
