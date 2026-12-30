"""Pure admission guard for one Agent OS issue's primary Draft PR creation.

The caller must supply fresh canonical primary-PR evidence immediately before
materializing a Draft PR. The evaluators perform no GitHub reads or writes and
grant no repository or lifecycle authority.

The same primary-issue linkage rule serves both ends (#3722): the exact text
proposed before creation or editing, and, through the read-only command below,
the live PR text that the required validation status depends on.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum

from . import exact_file_draft_route
from .parse_pr import (
    ISSUE_LINK_AMBIGUOUS,
    ISSUE_LINK_MISSING,
    closing_reference_conflicts,
    linked_issue_from_pr_body,
)

LINK_TARGET_MISMATCH = "primary-pr.link-target-mismatch"
LINK_TARGET_NOT_OPEN_ISSUE = "primary-pr.link-target-not-open-issue"
CLOSING_REFERENCE_CONFLICT = "primary-pr.closing-reference-conflict"
PROPOSED_TEXT_MISSING = "primary-pr.proposed-text-missing"
# GitHub's own Dependabot account, as the API reports a PR's author.
_DEPENDABOT = {"login": "dependabot[bot]", "id": 49699333, "type": "Bot"}


class PrimaryPrCreationAction(str, Enum):
    CREATE_PRIMARY_PR = "create-primary-pr"
    REUSE_EXISTING_PRIMARY_PR = "reuse-existing-primary-pr"
    MANUAL_RECONCILIATION = "manual-reconciliation"


@dataclass(frozen=True, slots=True)
class ActivePrimaryPr:
    pull_request_number: int
    branch: str
    head_sha: str

    def __post_init__(self) -> None:
        if type(self.pull_request_number) is not int or self.pull_request_number < 1:
            raise TypeError("pull_request_number must be a positive built-in integer")
        if type(self.branch) is not str or not self.branch:
            raise ValueError("branch must be a non-empty string")
        if (
            type(self.head_sha) is not str
            or len(self.head_sha) != 40
            or any(character not in "0123456789abcdef" for character in self.head_sha)
        ):
            raise ValueError("head_sha must be a lowercase 40-character SHA")


@dataclass(frozen=True, slots=True)
class PrimaryPrCreationAdmission:
    action: PrimaryPrCreationAction
    existing_pull_request_number: int | None
    reason_codes: tuple[str, ...]
    safe_alternative: str | None = None
    github_writes_authorized: bool = False

    @property
    def creation_admitted(self) -> bool:
        return self.action is PrimaryPrCreationAction.CREATE_PRIMARY_PR


def _linked_issue(title: object, body: object) -> int:
    """The one issue this PR text links; ``ValueError`` carries the reason code.

    A GitHub-effective closing reference is allowed only as the explicit
    standalone closing directive for the linked issue. Negated or prose
    closing wording aimed at the linked issue itself is a conflict, not a
    disclaimer: GitHub closed the linked issue at merge for exactly that
    text (#4550), because it ignores negation.
    """
    issue = linked_issue_from_pr_body(body)
    if closing_reference_conflicts(title, body, issue):
        raise ValueError(CLOSING_REFERENCE_CONFLICT)
    return issue


def _safe_alternative(issue_number: int) -> str:
    """Detector-clean wording that keeps the author's non-closing intent."""
    return f"Part of #{issue_number} (non-closing); #{issue_number} remains open."


@dataclass(frozen=True, slots=True)
class PrimaryPrTextAdmission:
    admitted: bool
    reason_codes: tuple[str, ...]
    safe_alternative: str | None = None
    github_writes_authorized: bool = False


def evaluate_primary_pr_text_admission(
    *,
    issue_number: int,
    proposed_title: str,
    proposed_body: str,
) -> PrimaryPrTextAdmission:
    """Admit the exact title/body proposed for creation or editing (#3722).

    The same linkage rule as creation and the live check, applied before the
    text is published: negated closing prose is refused here, with wording
    that preserves the non-closing intent, instead of closing the issue at
    merge. A standalone closing directive for ``issue_number`` still passes.
    """
    if type(issue_number) is not int or issue_number < 1:
        raise TypeError("issue_number must be a positive built-in integer")
    if type(proposed_title) is not str or type(proposed_body) is not str:
        raise TypeError("proposed_title and proposed_body must be strings")
    try:
        linked = _linked_issue(proposed_title, proposed_body)
    except ValueError as exc:
        failure = str(exc)
    else:
        failure = None if linked == issue_number else LINK_TARGET_MISMATCH
    if failure is not None:
        return PrimaryPrTextAdmission(
            admitted=False,
            reason_codes=(failure,),
            safe_alternative=_safe_alternative(issue_number),
        )
    return PrimaryPrTextAdmission(
        admitted=True,
        reason_codes=("primary-pr.text-links-issue",),
    )


def evaluate_primary_pr_creation_admission(
    *,
    issue_number: int,
    issue_open: bool,
    evidence_current: bool,
    active_primary_prs: tuple[ActivePrimaryPr, ...],
    changed_files: int,
    in_scope_changed_files: int,
    branch_exists: bool = False,
    canonical_no_diff_permitted: bool = False,
    proposed_title: str | None = None,
    proposed_body: str | None = None,
) -> PrimaryPrCreationAdmission:
    """Classify create/reuse/conflict from fresh canonical primary-PR evidence.

    Creation is admitted only with the exact proposed title and body, and
    only when that text links ``issue_number`` and nothing else (#3722):
    omitting the text never admits creation.
    """
    if (proposed_title is None) != (proposed_body is None):
        raise TypeError("proposed_title and proposed_body must be supplied together")
    if type(issue_number) is not int or issue_number < 1:
        raise TypeError("issue_number must be a positive built-in integer")
    if (
        type(issue_open) is not bool
        or type(evidence_current) is not bool
        or type(branch_exists) is not bool
        or type(canonical_no_diff_permitted) is not bool
    ):
        raise TypeError("issue_open, evidence_current, branch_exists, and canonical_no_diff_permitted must be built-in bools")
    if type(changed_files) is not int or changed_files < 0:
        raise TypeError("changed_files must be a non-negative built-in integer")
    if type(in_scope_changed_files) is not int or in_scope_changed_files < 0:
        raise TypeError("in_scope_changed_files must be a non-negative built-in integer")
    if in_scope_changed_files > changed_files:
        raise ValueError("in_scope_changed_files cannot exceed changed_files")
    if type(active_primary_prs) is not tuple or any(
        type(item) is not ActivePrimaryPr for item in active_primary_prs
    ):
        raise TypeError("active_primary_prs must be an exact tuple of ActivePrimaryPr values")

    ordered = tuple(sorted(active_primary_prs, key=lambda item: item.pull_request_number))
    if len({item.pull_request_number for item in ordered}) != len(ordered):
        raise ValueError("active_primary_prs contains duplicate pull request numbers")

    if not issue_open:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
            existing_pull_request_number=None,
            reason_codes=("issue.not-open",),
        )
    if not evidence_current:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
            existing_pull_request_number=None,
            reason_codes=("primary-pr-evidence.stale",),
        )
    if not ordered and branch_exists:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
            existing_pull_request_number=None,
            reason_codes=("primary-pr.branch-without-active-pr",),
        )
    if not ordered and changed_files == 0 and not canonical_no_diff_permitted:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
            existing_pull_request_number=None,
            reason_codes=("primary-pr.empty-implementation-diff",),
        )
    if not ordered and changed_files > 0 and in_scope_changed_files == 0:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
            existing_pull_request_number=None,
            reason_codes=("primary-pr.no-in-scope-diff",),
        )
    if not ordered and proposed_body is None:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
            existing_pull_request_number=None,
            reason_codes=(PROPOSED_TEXT_MISSING,),
            safe_alternative=_safe_alternative(issue_number),
        )
    if not ordered:
        text = evaluate_primary_pr_text_admission(
            issue_number=issue_number,
            proposed_title=proposed_title,
            proposed_body=proposed_body,
        )
        if not text.admitted:
            return PrimaryPrCreationAdmission(
                action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
                existing_pull_request_number=None,
                reason_codes=text.reason_codes,
                safe_alternative=text.safe_alternative,
            )
    if not ordered:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.CREATE_PRIMARY_PR,
            existing_pull_request_number=None,
            reason_codes=("primary-pr.none-active",),
        )
    if len(ordered) == 1:
        return PrimaryPrCreationAdmission(
            action=PrimaryPrCreationAction.REUSE_EXISTING_PRIMARY_PR,
            existing_pull_request_number=ordered[0].pull_request_number,
            reason_codes=("primary-pr.existing-active",),
        )
    return PrimaryPrCreationAdmission(
        action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
        existing_pull_request_number=None,
        reason_codes=("primary-pr.multiple-active",),
    )


@dataclass(frozen=True, slots=True)
class BatchIssuePrimaryPrEvidence:
    """Fresh canonical per-issue lineage evidence for one batch member."""

    issue_number: int
    issue_open: bool
    objective_ref: str
    changed_files: int
    in_scope_changed_files: int
    active_primary_prs: tuple[ActivePrimaryPr, ...] = ()
    branch_exists: bool = False
    canonical_no_diff_permitted: bool = False
    proposed_title: str | None = None
    proposed_body: str | None = None

    def __post_init__(self) -> None:
        if (self.proposed_title is None) != (self.proposed_body is None):
            raise TypeError("proposed_title and proposed_body must be supplied together")
        if self.proposed_title is not None and (
            type(self.proposed_title) is not str or type(self.proposed_body) is not str
        ):
            raise TypeError("proposed_title and proposed_body must be strings")
        if type(self.issue_number) is not int or self.issue_number < 1:
            raise TypeError("issue_number must be a positive built-in integer")
        if (
            type(self.issue_open) is not bool
            or type(self.branch_exists) is not bool
            or type(self.canonical_no_diff_permitted) is not bool
        ):
            raise TypeError("issue_open, branch_exists, and canonical_no_diff_permitted must be built-in bools")
        if type(self.changed_files) is not int or self.changed_files < 0:
            raise TypeError("changed_files must be a non-negative built-in integer")
        if type(self.in_scope_changed_files) is not int or self.in_scope_changed_files < 0:
            raise TypeError("in_scope_changed_files must be a non-negative built-in integer")
        if self.in_scope_changed_files > self.changed_files:
            raise ValueError("in_scope_changed_files cannot exceed changed_files")
        if type(self.objective_ref) is not str or not self.objective_ref:
            raise ValueError("objective_ref must be non-empty canonical issue objective evidence")
        if type(self.active_primary_prs) is not tuple or any(
            type(item) is not ActivePrimaryPr for item in self.active_primary_prs
        ):
            raise TypeError("active_primary_prs must be an exact tuple of ActivePrimaryPr values")


@dataclass(frozen=True, slots=True)
class BatchPrimaryPrPackagingAdmission:
    packaging_admitted: bool
    issue_numbers: tuple[int, ...]
    per_issue_admissions: tuple[tuple[int, PrimaryPrCreationAdmission], ...]
    reason_codes: tuple[str, ...]
    github_writes_authorized: bool = False


def evaluate_batch_primary_pr_packaging(
    *,
    issue_evidence: tuple[BatchIssuePrimaryPrEvidence, ...],
    evidence_current: bool,
) -> BatchPrimaryPrPackagingAdmission:
    """Preserve independent primary-PR lineage across one batch (#2447).

    Batching is a sequencing mechanism, not permission to erase issue/PR lineage.
    Every per-issue create/reuse/reconcile decision is delegated to
    ``evaluate_primary_pr_creation_admission`` so no second lifecycle exists here,
    and multi-issue packaging is admitted only when the supplied canonical
    objective evidence proves one focused implementation objective owns them.
    """
    if type(issue_evidence) is not tuple or not issue_evidence:
        raise TypeError("issue_evidence must be a non-empty exact tuple")
    if any(type(item) is not BatchIssuePrimaryPrEvidence for item in issue_evidence):
        raise TypeError("issue_evidence must be an exact tuple of BatchIssuePrimaryPrEvidence values")
    if type(evidence_current) is not bool:
        raise TypeError("evidence_current must be a built-in bool")

    ordered = tuple(sorted(issue_evidence, key=lambda item: item.issue_number))
    issue_numbers = tuple(item.issue_number for item in ordered)
    if len(set(issue_numbers)) != len(issue_numbers):
        raise ValueError("issue_evidence must carry unique issue numbers")

    per_issue = tuple(
        (
            item.issue_number,
            evaluate_primary_pr_creation_admission(
                issue_number=item.issue_number,
                issue_open=item.issue_open,
                evidence_current=evidence_current,
                active_primary_prs=item.active_primary_prs,
                changed_files=item.changed_files,
                in_scope_changed_files=item.in_scope_changed_files,
                branch_exists=item.branch_exists,
                canonical_no_diff_permitted=item.canonical_no_diff_permitted,
                proposed_title=item.proposed_title,
                proposed_body=item.proposed_body,
            ),
        )
        for item in ordered
    )

    reasons: list[str] = []
    creation_blocked = False
    for _, admission in per_issue:
        if not admission.creation_admitted:
            creation_blocked = True
            reasons.extend(admission.reason_codes)

    # One issue trivially shares its own objective, so this single expression
    # covers both the single-issue and the multi-issue packaging question.
    shared_objective = len({item.objective_ref for item in ordered}) == 1
    if not shared_objective:
        reasons.append("primary-pr.independent-issues-require-separate-prs")
    elif not creation_blocked:
        reasons.append(
            "primary-pr.single-issue"
            if len(ordered) == 1
            else "primary-pr.shared-focused-objective-proven"
        )

    return BatchPrimaryPrPackagingAdmission(
        packaging_admitted=shared_objective and not creation_blocked,
        issue_numbers=issue_numbers,
        per_issue_admissions=per_issue,
        reason_codes=tuple(dict.fromkeys(reasons)),
    )


def live_primary_issue_link_failure(
    pr_number: int, get_json: Callable[[str], Mapping[str, object]]
) -> str | None:
    """Return why a live PR lacks one open primary issue, or ``None`` when it has one.

    Governed exceptions stay narrow: GitHub's Dependabot account, and an
    allowlisted exact-file Draft whose owner grant the existing route verifies.
    """
    api = f"https://api.github.com/repos/{exact_file_draft_route.REPO}"
    try:
        pull = get_json(f"{api}/pulls/{pr_number}")
        author = pull.get("user")
        if isinstance(author, Mapping) and all(author.get(k) == v for k, v in _DEPENDABOT.items()):
            return None
        try:
            issue_number = _linked_issue(pull.get("title"), pull.get("body"))
        except ValueError as exc:
            if str(exc) != ISSUE_LINK_MISSING or pr_number not in exact_file_draft_route.WORKSTREAMS:
                raise
            # Only the grant is needed here; the CKR6 gate still proves the diff.
            exact_file_draft_route.verify(pr_number, get_json, check_git=False)
            return None
        issue = get_json(f"{api}/issues/{issue_number}")
    except ValueError as exc:  # includes the route's finite VerificationFailure
        return str(exc)
    if issue.get("number") != issue_number or issue.get("state") != "open" or "pull_request" in issue:
        return LINK_TARGET_NOT_OPEN_ISSUE
    return None


def main(argv: list[str] | None = None) -> int:
    """Exit 0 only when the live PR text links one open primary issue."""
    parser = argparse.ArgumentParser(description="Verify a live PR's primary issue linkage.")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--pr-number", type=int, required=True)
    args = parser.parse_args(argv)
    failure = (
        "repository-not-allowed" if args.repository != exact_file_draft_route.REPO
        else live_primary_issue_link_failure(args.pr_number, exact_file_draft_route._get_json)
    )
    print(json.dumps({"linked": failure is None, "pr_number": args.pr_number,
                      "reason_code": failure}, sort_keys=True))
    if failure is not None:
        advice = (
            "Keep one 'Part of #<number>' line, and reword any sentence that puts a closing word "
            "(fix, close, resolve, address) before an issue or PR number: GitHub treats that "
            "wording as a closing reference even when negated, including for the linked issue. "
            "Only a standalone 'Closes #<number>' line, with no 'Part of' line for that issue, "
            "may carry closing wording."
            if failure in (ISSUE_LINK_AMBIGUOUS, CLOSING_REFERENCE_CONFLICT)
            else "Put 'Part of #<number>' on its own line in the description, naming one open issue."
        )
        print(f"{advice} Then re-run the Agent OS Validation Gate.", file=sys.stderr)
    return 1 if failure is not None else 0


if __name__ == "__main__":
    sys.exit(main())
