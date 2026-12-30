"""Pure admission guard for one Agent OS issue's primary Draft PR creation.

The caller must supply fresh canonical primary-PR evidence immediately before
materializing a Draft PR. The evaluators perform no GitHub reads or writes and
grant no repository or lifecycle authority.

The same primary-issue linkage rule serves both ends (#3722): the exact text
proposed before creation, and, through the read-only command below, the live PR
text that the required validation status depends on.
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
    detect_github_effective_closing_references,
    linked_issue_from_pr_body,
)

LINK_TARGET_MISMATCH = "primary-pr.link-target-mismatch"
LINK_TARGET_NOT_OPEN_ISSUE = "primary-pr.link-target-not-open-issue"
CLOSING_REFERENCE_CONFLICT = "primary-pr.closing-reference-conflict"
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

    With the exact proposed title and body, creation is admitted only when that
    text links ``issue_number`` and nothing else (#3722).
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
    if not ordered and proposed_body is not None:
        try:
            linked = _linked_issue(proposed_title, proposed_body)
            failure = None if linked == issue_number else LINK_TARGET_MISMATCH
        except ValueError as exc:
            failure = str(exc)
        if failure is not None:
            return PrimaryPrCreationAdmission(
                action=PrimaryPrCreationAction.MANUAL_RECONCILIATION,
                existing_pull_request_number=None,
                reason_codes=(failure,),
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

    def __post_init__(self) -> None:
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
        if issue.get("number") != issue_number or issue.get("state") != "open" or "pull_request" in issue:
            return LINK_TARGET_NOT_OPEN_ISSUE
        # Commit messages close issues too once they reach the default
        # branch, and a web-UI merge bypasses host merge authorization, so
        # the required status scans them with the same rule. A closing
        # reference in a commit is allowed only when the PR description
        # itself carries the standalone closing directive for the issue.
        body = pull.get("body") if type(pull.get("body")) is str else ""
        body_closes = any(
            ref.target == f"#{issue_number}"
            for ref in detect_github_effective_closing_references(body)
        )
        page = 1
        while True:
            commits = get_json(f"{api}/pulls/{pr_number}/commits?per_page=100&page={page}")
            if type(commits) is not list:
                return CLOSING_REFERENCE_CONFLICT
            for entry in commits:
                message = ""
                if isinstance(entry, Mapping) and isinstance(entry.get("commit"), Mapping):
                    raw = entry["commit"].get("message")
                    message = raw if type(raw) is str else ""
                if not message:
                    return CLOSING_REFERENCE_CONFLICT
                if closing_reference_conflicts("", message, issue_number):
                    return CLOSING_REFERENCE_CONFLICT
                if not body_closes and detect_github_effective_closing_references(message):
                    return CLOSING_REFERENCE_CONFLICT
            if len(commits) < 100:
                break
            page += 1
    except ValueError as exc:  # includes the route's finite VerificationFailure
        return str(exc)
    return None


def _live_reader(url: str):
    """Object endpoints read as mappings; the commits endpoint as a list."""
    if "/commits?" in url:
        return exact_file_draft_route._get_json_list(url)
    return exact_file_draft_route._get_json(url)


def main(argv: list[str] | None = None) -> int:
    """Exit 0 only when the live PR text links one open primary issue."""
    parser = argparse.ArgumentParser(description="Verify a live PR's primary issue linkage.")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--pr-number", type=int, required=True)
    args = parser.parse_args(argv)
    failure = (
        "repository-not-allowed" if args.repository != exact_file_draft_route.REPO
        else live_primary_issue_link_failure(args.pr_number, _live_reader)
    )
    print(json.dumps({"linked": failure is None, "pr_number": args.pr_number,
                      "reason_code": failure}, sort_keys=True))
    if failure is not None:
        advice = (
            "Keep one 'Part of #<number>' line, and reword any sentence that puts a closing word "
            "(fix, close, resolve, address) before an issue or PR number: GitHub treats that "
            "wording as a closing reference even when negated, including for the linked issue. "
            "Only a standalone 'Closes #<number>' line, with no 'Part of' line for that issue, "
            "may carry closing wording. The same rule applies to every commit message in the PR."
            if failure in (ISSUE_LINK_AMBIGUOUS, CLOSING_REFERENCE_CONFLICT)
            else "Put 'Part of #<number>' on its own line in the description, naming one open issue."
        )
        print(f"{advice} Then re-run the Agent OS Validation Gate.", file=sys.stderr)
    return 1 if failure is not None else 0


if __name__ == "__main__":
    sys.exit(main())
