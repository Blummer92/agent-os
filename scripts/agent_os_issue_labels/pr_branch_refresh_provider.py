"""Production composition for the governed #1187 PR branch-refresh lifecycle.

This module implements the concrete ``PullRequestBranchRefreshProvider`` seam
without owning refresh admission, scope checks, validation ordering, or final
branch-current proof. Those semantics remain in
``pr_branch_refresh.refresh_pull_request_branch``.

The provider prepares exactly one topology-appropriate candidate head with fixed
Git argv and then delegates the only remote non-fast-forward mutation to #1381
``update_branch_with_expected_head``. Linear history keeps the existing rebase
preparation when GitHub reports a clean merge; conflicted stale history uses a
bounded ``merge-tree`` final-tree projection so Git, not GitHub's coarse
mergeability flag, decides whether reconciliation is mechanically possible.
The live backing provider reacquires GitHub PR/base/head/scope evidence.
Validation and bounded process execution remain injected from their existing
canonical owners. There is no retry, merge-main fallback, unconditional force
push, protected-branch mutation, credential acquisition, or alternate remote
update path here.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Mapping, Protocol, runtime_checkable

from scripts.agent_os_github_git_objects import (
    BranchUpdateRunner,
    ExpectedHeadBranchUpdateRequest,
    ExpectedHeadBranchUpdateStatus,
    update_branch_with_expected_head,
)

from .pr_branch_refresh import (
    BranchRefreshMutationResult,
    BranchRefreshValidationResult,
    PullRequestBranchRefreshProvider,
    PullRequestBranchRefreshRequest,
    PullRequestBranchRefreshResult,
    PullRequestBranchSnapshot,
    refresh_pull_request_branch,
)

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_TOPOLOGY_COMMIT_MESSAGE = "Agent OS governed PR refresh candidate"
_MAX_MERGE_HISTORY = 32
# #3127: GitHub computes `mergeable` asynchronously after the base branch
# moves, so the first PR read after main advances commonly reports
# `mergeable=None` ("unknown"). A bounded warm-up gives GitHub a chance to
# finish computing before the refresh treats the PR as not eligible.
_MERGEABILITY_WARMUP_ATTEMPTS = 3
_MERGEABILITY_WARMUP_DELAY_SECONDS = 5.0
_PROVIDER_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Agent OS Branch Refresh",
    "GIT_AUTHOR_EMAIL": "agent-os-branch-refresh@localhost",
    "GIT_COMMITTER_NAME": "Agent OS Branch Refresh",
    "GIT_COMMITTER_EMAIL": "agent-os-branch-refresh@localhost",
}


@runtime_checkable
class PullRequestBranchRefreshBackingProvider(Protocol):
    def read_branch(self, repository: str, pr_number: int) -> PullRequestBranchSnapshot: ...
    def run_required_validation(self, repository: str, pr_number: int, *, head_sha: str, command_ids: tuple[str, ...]) -> BranchRefreshValidationResult: ...


@runtime_checkable
class BranchRefreshValidationExecutor(Protocol):
    def run_required_validation(self, repository: str, pr_number: int, *, head_sha: str, command_ids: tuple[str, ...]) -> BranchRefreshValidationResult: ...



@dataclass(slots=True)
class GitHubPullRequestBranchRefreshBackingProvider(PullRequestBranchRefreshBackingProvider):
    github_client: object
    request: PullRequestBranchRefreshRequest
    validation_executor: BranchRefreshValidationExecutor

    def __post_init__(self) -> None:
        if not hasattr(self.github_client, "get_repo"):
            raise TypeError("github_client must provide get_repo")
        if not isinstance(self.validation_executor, BranchRefreshValidationExecutor):
            raise TypeError("validation_executor does not satisfy BranchRefreshValidationExecutor")
        if not isinstance(self.request, PullRequestBranchRefreshRequest):
            raise TypeError("request must be exact PullRequestBranchRefreshRequest")

    def read_branch(self, repository: str, pr_number: int) -> PullRequestBranchSnapshot:
        try:
            repo = self.github_client.get_repo(repository)
            pr = repo.get_pull(pr_number)
            # #3127: warm a transiently-unknown mergeability before snapshotting.
            pr, mergeability = _mergeability_with_warmup(repo, pr_number, pr)
            base_branch = str(pr.base.ref)
            head_branch = str(pr.head.ref)
            head_sha = _require_sha40(str(pr.head.sha), "head_sha")
            base_sha = _require_sha40(str(repo.get_branch(base_branch).commit.sha), "base_sha")
            current_main_sha = _require_sha40(str(repo.get_branch("main").commit.sha), "current_main_sha")
            comparison = repo.compare(current_main_sha, head_sha)
            comparison_status = str(getattr(comparison, "status", "unknown"))
            if comparison_status in {"ahead", "identical"}:
                branch_state = "current"
            elif comparison_status in {"behind", "diverged"}:
                branch_state = "behind"
            else:
                branch_state = "unknown"
            changed_paths = project_github_changed_paths(
                pr.get_files(), expected_row_count=getattr(pr, "changed_files", None)
            )
            return PullRequestBranchSnapshot(
                repository=repository,
                pr_number=pr_number,
                base_branch=base_branch,
                base_sha=base_sha,
                head_branch=head_branch,
                head_sha=head_sha,
                current_main_sha=current_main_sha,
                branch_state=branch_state,
                mergeability=mergeability,
                changed_paths=changed_paths,
            )
        except Exception:
            return self._unknown_branch(repository, pr_number)

    def run_required_validation(self, repository: str, pr_number: int, *, head_sha: str, command_ids: tuple[str, ...]) -> BranchRefreshValidationResult:
        try:
            result = self.validation_executor.run_required_validation(repository, pr_number, head_sha=head_sha, command_ids=command_ids)
        except Exception:
            result = BranchRefreshValidationResult(head_sha=head_sha, status="failing", command_ids=command_ids)
        return result

    def _unknown_branch(self, repository: str, pr_number: int) -> PullRequestBranchSnapshot:
        request = self.request
        return PullRequestBranchSnapshot(
            repository=repository,
            pr_number=pr_number,
            base_branch=request.base_branch,
            base_sha=request.expected_base_sha,
            head_branch="unknown",
            head_sha=request.expected_head_sha,
            current_main_sha=request.current_main_sha,
            branch_state="unknown",
            mergeability="unknown",
            changed_paths=(),
        )


@dataclass(slots=True)
class ProductionPullRequestBranchRefreshProvider(PullRequestBranchRefreshProvider):
    backing: PullRequestBranchRefreshBackingProvider
    runner: BranchUpdateRunner
    repository_root: str
    invocation_id: str
    authorization_id: str
    authorization_current: bool
    branch_update_authorized: bool
    environment: Mapping[str, str] = field(default_factory=dict)
    git_binary: str = "git"

    def __post_init__(self) -> None:
        if not isinstance(self.backing, PullRequestBranchRefreshBackingProvider):
            raise TypeError("backing does not satisfy PullRequestBranchRefreshBackingProvider")
        if not isinstance(self.runner, BranchUpdateRunner):
            raise TypeError("runner does not satisfy BranchUpdateRunner")
        if not isinstance(self.repository_root, str) or not self.repository_root:
            raise ValueError("repository_root is required")
        if not isinstance(self.git_binary, str) or not self.git_binary or "\x00" in self.git_binary:
            raise ValueError("git_binary is malformed")
        for name in ("invocation_id", "authorization_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"{name} is required")
        if type(self.authorization_current) is not bool or type(self.branch_update_authorized) is not bool:
            raise TypeError("authorization flags must be bool")

    def read_branch(self, repository: str, pr_number: int) -> PullRequestBranchSnapshot:
        return self.backing.read_branch(repository, pr_number)

    def run_required_validation(self, repository: str, pr_number: int, *, head_sha: str, command_ids: tuple[str, ...]) -> BranchRefreshValidationResult:
        return self.backing.run_required_validation(repository, pr_number, head_sha=head_sha, command_ids=command_ids)

    def rebase_onto_main(self, repository: str, pr_number: int, *, expected_head_sha: str, expected_base_sha: str, current_main_sha: str) -> BranchRefreshMutationResult:
        snapshot = self.backing.read_branch(repository, pr_number)
        blocker = _preparation_blocker(snapshot, repository=repository, pr_number=pr_number, expected_head_sha=expected_head_sha, expected_base_sha=expected_base_sha, current_main_sha=current_main_sha)
        if blocker is not None:
            return _blocked(expected_head_sha, blocker)
        if not self.authorization_current or not self.branch_update_authorized:
            return _blocked(expected_head_sha, "authorization.refresh-required-before-preparation")

        merge_base_result = self.runner.run((self.git_binary, "merge-base", expected_head_sha, current_main_sha), cwd=self.repository_root, env=dict(self.environment))
        merge_base_sha = _exact_head(merge_base_result)
        if merge_base_sha is None:
            return _blocked(expected_head_sha, "merge-base-unavailable")
        if merge_base_sha == current_main_sha:
            return _blocked(expected_head_sha, "branch.refresh-not-required-after-merge-base")

        integrity_blocker = self._lineage_integrity_blocker(
            merge_base_sha=merge_base_sha,
            expected_head_sha=expected_head_sha,
            admitted_paths=snapshot.changed_paths,
        )
        if integrity_blocker is not None:
            return _blocked(expected_head_sha, integrity_blocker)

        history = self.runner.run((self.git_binary, "rev-list", "--merges", f"{merge_base_sha}..{expected_head_sha}"), cwd=self.repository_root, env=dict(self.environment))
        if not history.started:
            return _blocked(expected_head_sha, "topology-history-not-started")
        if history.timed_out or not history.termination_confirmed:
            return _ambiguous(expected_head_sha, "topology-history-outcome-uncertain")
        if history.return_code != 0:
            return _blocked(expected_head_sha, "topology-history-rejected")
        history_lines = [line.strip() for line in history.stdout.splitlines() if line.strip()]
        if (len(history_lines) > _MAX_MERGE_HISTORY
                or len(set(history_lines)) != len(history_lines)
                or any(_SHA40_RE.fullmatch(sha) is None for sha in history_lines)):
            return _blocked(expected_head_sha, "topology-history-ambiguous")
        if len(history_lines) > 1:
            # Integrity checked every first-parent merge against Git's clean
            # deterministic tree. Prove that inventory covers the entire merge
            # history before admitting a bounded multi-merge candidate.
            first_parent = self.runner.run((self.git_binary, "rev-list", "--first-parent", "--merges", f"{merge_base_sha}..{expected_head_sha}"), cwd=self.repository_root, env=dict(self.environment))
            if not first_parent.succeeded:
                return _blocked(expected_head_sha, "topology-history-ambiguous")
            proven = [line.strip() for line in first_parent.stdout.splitlines() if line.strip()]
            if len(proven) != len(history_lines) or set(proven) != set(history_lines):
                return _blocked(expected_head_sha, "topology-history-ambiguous")

        # A GitHub-conflicted stale branch is routed directly to merge-tree so the
        # working tree is never left in a partially rebased state. Existing merge-
        # shaped history uses the same bounded final-tree projection. A previously
        # generated governed refresh candidate uses that same deterministic path
        # if it later falls behind main again.
        use_merge_tree = bool(history_lines) or snapshot.mergeability == "conflicted"
        if not use_merge_tree:
            subject = self.runner.run((self.git_binary, "show", "-s", "--format=%s", expected_head_sha), cwd=self.repository_root, env=dict(self.environment))
            if not subject.started:
                return _blocked(expected_head_sha, "topology-head-subject-not-started")
            if subject.timed_out or not subject.termination_confirmed:
                return _ambiguous(expected_head_sha, "topology-head-subject-outcome-uncertain")
            if subject.return_code != 0:
                return _blocked(expected_head_sha, "topology-head-subject-rejected")
            use_merge_tree = subject.stdout.strip() == _TOPOLOGY_COMMIT_MESSAGE

        if use_merge_tree:
            proposed_head_sha = self._prepare_merge_shaped_candidate(expected_head_sha=expected_head_sha, current_main_sha=current_main_sha, admitted_paths=snapshot.changed_paths)
            if isinstance(proposed_head_sha, BranchRefreshMutationResult):
                return proposed_head_sha
        else:
            rebase_env = dict(self.environment)
            rebase_env.update(_PROVIDER_GIT_IDENTITY)
            rebase = self.runner.run((self.git_binary, "rebase", "--no-autostash", "--onto", current_main_sha, merge_base_sha, expected_head_sha), cwd=self.repository_root, env=rebase_env)
            if not rebase.started:
                return _blocked(expected_head_sha, "rebase-not-started")
            if rebase.timed_out or not rebase.termination_confirmed:
                return _ambiguous(expected_head_sha, "rebase-outcome-uncertain")
            if rebase.return_code != 0:
                fallback = self._rebase_rejected_fallback(expected_head_sha=expected_head_sha, current_main_sha=current_main_sha, admitted_paths=snapshot.changed_paths)
                if isinstance(fallback, BranchRefreshMutationResult):
                    return fallback
                proposed_head_sha = fallback
            else:
                head = self.runner.run((self.git_binary, "rev-parse", "--verify", "HEAD^{commit}"), cwd=self.repository_root, env=dict(self.environment))
                proposed_head_sha = _exact_head(head)
                if proposed_head_sha is None:
                    return _blocked(expected_head_sha, "rebased-head-unavailable")

        if proposed_head_sha == expected_head_sha:
            return _blocked(expected_head_sha, "rebased-head-unchanged")
        update = update_branch_with_expected_head(
            ExpectedHeadBranchUpdateRequest(
                repository=repository,
                branch=snapshot.head_branch,
                expected_head_sha=expected_head_sha,
                proposed_head_sha=proposed_head_sha,
                admitted_main_sha=current_main_sha,
                invocation_id=self.invocation_id,
                authorization_id=self.authorization_id,
                authorization_current=self.authorization_current,
                branch_update_authorized=self.branch_update_authorized,
            ),
            self.runner,
            repository_root=self.repository_root,
            environment=dict(self.environment),
            git_binary=self.git_binary,
        )
        if update.status is ExpectedHeadBranchUpdateStatus.CONFIRMED:
            return BranchRefreshMutationResult(status="updated", old_head_sha=expected_head_sha, new_head_sha=proposed_head_sha, reason_code=update.reason)
        if update.status is ExpectedHeadBranchUpdateStatus.UNCERTAIN:
            return _ambiguous(expected_head_sha, f"transport.{update.reason}")
        return _blocked(expected_head_sha, f"transport.{update.reason}")

    def _rebase_rejected_fallback(self, *, expected_head_sha: str, current_main_sha: str, admitted_paths: tuple[str, ...]) -> str | BranchRefreshMutationResult:
        """#3772: a rejected intermediate replay does not imply a final-tree conflict.

        Linear history keeps rebase-first preparation so clean replays preserve
        the original commits. When the replay conflicts but the final tree
        reconciles cleanly with current main, restore the working tree and
        reuse the existing bounded merge-tree candidate preparation within the
        same single mutation attempt. Failure of both routes stays blocked with
        the reconciliation reason; an uncertain restore stays ambiguous. No
        retry, alternate remote path, or second mutation is introduced. The
        candidate preparation verifies its own checkout, head, and scope, so a
        confirmed abort is sufficient restore evidence here.
        """
        abort = self.runner.run((self.git_binary, "rebase", "--abort"), cwd=self.repository_root, env=dict(self.environment))
        if not abort.started:
            return _blocked(expected_head_sha, "rebase-abort-not-started")
        if abort.timed_out or not abort.termination_confirmed:
            return _ambiguous(expected_head_sha, "rebase-abort-outcome-uncertain")
        if abort.return_code != 0:
            return _blocked(expected_head_sha, "rebase-abort-rejected")
        return self._prepare_merge_shaped_candidate(expected_head_sha=expected_head_sha, current_main_sha=current_main_sha, admitted_paths=admitted_paths)

    def _lineage_integrity_blocker(
        self,
        *,
        merge_base_sha: str,
        expected_head_sha: str,
        admitted_paths: tuple[str, ...],
    ) -> str | None:
        """Reject PR diff paths that exist only because of merge-shaped lineage.

        A legitimate PR path must be attributable to at least one non-merge
        commit after the merge base. This prevents a hand-built merge commit
        from silently importing stale content for a path the PR never changed.
        """
        diff = self.runner.run(
            (self.git_binary, "diff", "--name-only", "--no-renames", merge_base_sha, expected_head_sha),
            cwd=self.repository_root,
            env=dict(self.environment),
        )
        net_paths = _exact_paths(diff)
        if net_paths is None:
            return "lineage-integrity.net-diff-unavailable"
        if net_paths != tuple(sorted(admitted_paths)):
            return "lineage-integrity.admitted-scope-mismatch"
        commits = self.runner.run(
            (self.git_binary, "rev-list", "--first-parent", "--no-merges", f"{merge_base_sha}..{expected_head_sha}"),
            cwd=self.repository_root,
            env=dict(self.environment),
        )
        if not commits.started or commits.timed_out or not commits.termination_confirmed or commits.return_code != 0:
            return "lineage-integrity.commit-history-unavailable"
        commit_shas = tuple(line.strip() for line in commits.stdout.splitlines() if line.strip())
        if any(_SHA40_RE.fullmatch(sha) is None for sha in commit_shas):
            return "lineage-integrity.commit-history-malformed"
        touched: set[str] = set()
        for commit_sha in commit_shas:
            paths = self.runner.run(
                (self.git_binary, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "--no-renames", commit_sha),
                cwd=self.repository_root,
                env=dict(self.environment),
            )
            exact = _exact_paths(paths)
            if exact is None:
                return "lineage-integrity.commit-paths-unavailable"
            touched.update(exact)
        if set(net_paths) - touched:
            return "lineage-integrity.merge-only-path"

        merges = self.runner.run(
            (self.git_binary, "rev-list", "--first-parent", "--merges", f"{merge_base_sha}..{expected_head_sha}"),
            cwd=self.repository_root,
            env=dict(self.environment),
        )
        if not merges.started or merges.timed_out or not merges.termination_confirmed or merges.return_code != 0:
            return "lineage-integrity.merge-history-unavailable"
        merge_shas = tuple(line.strip() for line in merges.stdout.splitlines() if line.strip())
        if any(_SHA40_RE.fullmatch(sha) is None for sha in merge_shas):
            return "lineage-integrity.merge-history-malformed"
        for merge_sha in merge_shas:
            parents = self.runner.run(
                (self.git_binary, "rev-list", "--parents", "-n", "1", merge_sha),
                cwd=self.repository_root,
                env=dict(self.environment),
            )
            if not parents.started or parents.timed_out or not parents.termination_confirmed or parents.return_code != 0:
                return "lineage-integrity.merge-parents-unavailable"
            parts = parents.stdout.strip().split()
            if len(parts) != 3 or parts[0] != merge_sha or any(_SHA40_RE.fullmatch(sha) is None for sha in parts):
                return "lineage-integrity.merge-parents-ambiguous"
            deterministic = self.runner.run(
                (self.git_binary, "merge-tree", "--write-tree", parts[1], parts[2]),
                cwd=self.repository_root,
                env=dict(self.environment),
            )
            if not deterministic.started or deterministic.timed_out or not deterministic.termination_confirmed:
                return "lineage-integrity.merge-result-unavailable"
            if deterministic.return_code != 0:
                return "lineage-integrity.semantic-conflict"
            expected_tree = _exact_head(deterministic)
            if expected_tree is None:
                return "lineage-integrity.merge-result-unavailable"
            actual = self.runner.run(
                (self.git_binary, "rev-parse", "--verify", f"{merge_sha}^{{tree}}"),
                cwd=self.repository_root,
                env=dict(self.environment),
            )
            if _exact_head(actual) != expected_tree:
                return "lineage-integrity.stale-merge-tree"
        return None

    def _prepare_merge_shaped_candidate(self, *, expected_head_sha: str, current_main_sha: str, admitted_paths: tuple[str, ...]) -> str | BranchRefreshMutationResult:
        merge_tree = self.runner.run((self.git_binary, "merge-tree", "--write-tree", current_main_sha, expected_head_sha), cwd=self.repository_root, env=dict(self.environment))
        if not merge_tree.started:
            return _blocked(expected_head_sha, "topology-merge-tree-not-started")
        if merge_tree.timed_out or not merge_tree.termination_confirmed:
            return _ambiguous(expected_head_sha, "topology-merge-tree-outcome-uncertain")
        if merge_tree.return_code != 0:
            return _blocked(expected_head_sha, "reconciliation.semantic-conflict")
        merged_tree_sha = _exact_head(merge_tree)
        if merged_tree_sha is None:
            return _blocked(expected_head_sha, "topology-merged-tree-unavailable")
        main_epoch_result = self.runner.run((self.git_binary, "show", "-s", "--format=%ct", current_main_sha), cwd=self.repository_root, env=dict(self.environment))
        main_epoch = _exact_epoch(main_epoch_result)
        if main_epoch is None:
            return _blocked(expected_head_sha, "topology-main-timestamp-unavailable")
        commit_env = dict(self.environment)
        commit_env.update(_PROVIDER_GIT_IDENTITY)
        commit_env.update({
            "GIT_AUTHOR_DATE": f"@{main_epoch} +0000",
            "GIT_COMMITTER_DATE": f"@{main_epoch} +0000",
        })
        commit = self.runner.run((self.git_binary, "commit-tree", merged_tree_sha, "-p", current_main_sha, "-m", _TOPOLOGY_COMMIT_MESSAGE), cwd=self.repository_root, env=commit_env)
        if not commit.started:
            return _blocked(expected_head_sha, "topology-commit-not-started")
        if commit.timed_out or not commit.termination_confirmed:
            return _ambiguous(expected_head_sha, "topology-commit-outcome-uncertain")
        if commit.return_code != 0:
            return _blocked(expected_head_sha, "topology-commit-rejected")
        proposed_head_sha = _exact_head(commit)
        if proposed_head_sha is None:
            return _blocked(expected_head_sha, "topology-candidate-head-unavailable")
        checkout = self.runner.run((self.git_binary, "checkout", "--detach", proposed_head_sha), cwd=self.repository_root, env=dict(self.environment))
        if not checkout.started:
            return _blocked(expected_head_sha, "topology-checkout-not-started")
        if checkout.timed_out or not checkout.termination_confirmed:
            return _ambiguous(expected_head_sha, "topology-checkout-outcome-uncertain")
        if checkout.return_code != 0:
            return _blocked(expected_head_sha, "topology-checkout-rejected")
        head = self.runner.run((self.git_binary, "rev-parse", "--verify", "HEAD^{commit}"), cwd=self.repository_root, env=dict(self.environment))
        if _exact_head(head) != proposed_head_sha:
            return _blocked(expected_head_sha, "topology-candidate-head-unproven")
        scope = self.runner.run((self.git_binary, "diff", "--name-only", "--no-renames", current_main_sha, proposed_head_sha), cwd=self.repository_root, env=dict(self.environment))
        candidate_paths = _exact_paths(scope)
        if candidate_paths is None:
            return _blocked(expected_head_sha, "topology-candidate-scope-unavailable")
        if candidate_paths != tuple(sorted(admitted_paths)):
            return _blocked(expected_head_sha, "topology-candidate-scope-mismatch")
        return proposed_head_sha


def run_production_pull_request_branch_refresh(*, github_client: object, runner: BranchUpdateRunner, validation_executor: BranchRefreshValidationExecutor, request: PullRequestBranchRefreshRequest, repository_root: str, invocation_id: str, environment: Mapping[str, str] | None = None, git_binary: str = "git") -> PullRequestBranchRefreshResult:
    if not isinstance(request, PullRequestBranchRefreshRequest):
        raise TypeError("request must be exact PullRequestBranchRefreshRequest")
    backing = GitHubPullRequestBranchRefreshBackingProvider(github_client=github_client, request=request, validation_executor=validation_executor)
    provider = ProductionPullRequestBranchRefreshProvider(backing=backing, runner=runner, repository_root=repository_root, invocation_id=invocation_id, authorization_id=request.authorization_id, authorization_current=request.authorization_current, branch_update_authorized=request.branch_refresh_authorized, environment=dict(environment or {}), git_binary=git_binary)
    return refresh_pull_request_branch(provider, request)


def _preparation_blocker(snapshot: PullRequestBranchSnapshot, *, repository: str, pr_number: int, expected_head_sha: str, expected_base_sha: str, current_main_sha: str) -> str | None:
    if snapshot.repository != repository or snapshot.pr_number != pr_number:
        return "identity.mismatch-before-preparation"
    if snapshot.head_sha != expected_head_sha:
        return "head.moved-before-preparation"
    if snapshot.base_sha != expected_base_sha or snapshot.current_main_sha != current_main_sha:
        return "base.moved-before-preparation"
    if snapshot.branch_state != "behind":
        return "branch.refresh-not-eligible-before-preparation"
    if snapshot.mergeability == "unknown":
        # #3127: name the actual condition so the blocked receipt distinguishes
        # GitHub mergeability-computation lag from genuine refresh ineligibility.
        return "branch.mergeability-unknown-before-preparation"
    return None


def _mergeability(pr: object) -> str:
    mergeable_state = str(getattr(pr, "mergeable_state", "unknown") or "unknown")
    mergeable = getattr(pr, "mergeable", None)
    if mergeable_state == "dirty" or mergeable is False:
        return "conflicted"
    if mergeable is None or mergeable_state == "unknown":
        return "unknown"
    return "mergeable"


def _mergeability_with_warmup(repo: object, pr_number: int, pr: object) -> tuple[object, str]:
    """Re-read a transiently-unknown mergeability a bounded number of times.

    GitHub computes `mergeable` asynchronously after the base branch moves;
    the first read after main advances commonly reports `mergeable=None`
    (#3127). The warm-up re-fetches the PR up to
    `_MERGEABILITY_WARMUP_ATTEMPTS` times so a merely-slow computation does
    not fail the refresh preflight. Fail-closed: a re-fetch error keeps the
    last observed state, and a still-unknown mergeability stays "unknown" so
    the caller blocks with `branch.mergeability-unknown-before-preparation`.
    """
    mergeability = _mergeability(pr)
    attempts = 0
    while mergeability == "unknown" and attempts < _MERGEABILITY_WARMUP_ATTEMPTS:
        time.sleep(_MERGEABILITY_WARMUP_DELAY_SECONDS)
        attempts += 1
        try:
            pr = repo.get_pull(pr_number)
        except Exception:
            break
        mergeability = _mergeability(pr)
    return pr, mergeability


def _require_sha40(value: str, name: str) -> str:
    normalized = value.lower()
    if _SHA40_RE.fullmatch(normalized) is None:
        raise ValueError(f"{name} must be a full lowercase commit SHA")
    return normalized


def _github_file_field(row: object, name: str) -> object:
    """Read one field from a GitHub file row, whether mapping or attribute."""
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def project_github_changed_paths(
    file_rows: object, *, expected_row_count: int | None = None
) -> tuple[str, ...]:
    """Project raw GitHub PR file rows to the exact ``git diff --no-renames`` path set.

    GitHub reports one row per changed file, named by its new path. Git with
    ``--no-renames`` reports a rename as two paths: the deleted previous path
    and the added new path. The governed refresh compares Git output against
    the GitHub-derived scope exactly, so a rename-only difference (45 GitHub
    rows, 47 Git paths on PR #4189) must not read as a scope mismatch, and
    must not silently widen the admitted scope either.

    Completeness is counted in raw rows, before expansion: when
    ``expected_row_count`` (the PR's ``changed_files``) is known, the number
    of rows must equal it exactly, so a truncated file list fails closed
    instead of projecting a partial scope. Each rename row must carry its
    previous path; a rename without a source fails closed. Non-rename rows
    contribute only their filename. The result is the sorted, deduplicated
    union of new paths and rename sources, matching ``--no-renames`` output
    for ordinary adds, modifications, deletions, and renames (including a
    rename whose source is also another row's new path, as in a swap).

    This is the one shared projection for the Actions runner and this
    provider: both must derive the same scope from the same rows, or the
    refresh blocks. It grants no authority; callers keep the exact head,
    main, and scope comparisons that consume its result.
    """
    if expected_row_count is not None and type(expected_row_count) is not int:
        raise TypeError("expected_row_count must be an exact integer when present")
    if expected_row_count is not None and expected_row_count < 0:
        raise ValueError("expected_row_count must not be negative")
    try:
        rows = list(file_rows)  # type: ignore[arg-type]
    except TypeError:
        raise TypeError("file_rows must be an iterable of GitHub file rows") from None
    if expected_row_count is not None and len(rows) != expected_row_count:
        raise ValueError("github file list is incomplete")
    filenames: list[str] = []
    expanded: set[str] = set()
    for row in rows:
        filename = _github_file_field(row, "filename")
        if type(filename) is not str or not filename or "\x00" in filename:
            raise ValueError("github file row is missing its filename")
        filenames.append(filename)
        expanded.add(filename)
        status = _github_file_field(row, "status")
        previous = _github_file_field(row, "previous_filename")
        if status == "renamed":
            if type(previous) is not str or not previous or "\x00" in previous or previous == filename:
                raise ValueError("renamed github file row is missing its previous path")
            expanded.add(previous)
        elif previous is not None:
            if type(previous) is not str or not previous or "\x00" in previous:
                raise ValueError("github file row carries a malformed previous path")
            if previous != filename:
                expanded.add(previous)
    if len(set(filenames)) != len(filenames):
        raise ValueError("github file list contains a duplicate filename")
    return tuple(sorted(expanded))


def _exact_head(observation: object) -> str | None:
    if not hasattr(observation, "succeeded") or not bool(getattr(observation, "succeeded")) or not isinstance(getattr(observation, "stdout", None), str):
        return None
    lines = [line.strip() for line in observation.stdout.splitlines() if line.strip()]
    if len(lines) != 1 or _SHA40_RE.fullmatch(lines[0]) is None:
        return None
    return lines[0]


def _exact_epoch(observation: object) -> str | None:
    if not hasattr(observation, "succeeded") or not bool(getattr(observation, "succeeded")) or not isinstance(getattr(observation, "stdout", None), str):
        return None
    value = observation.stdout.strip()
    return value if value.isdigit() else None


def _exact_paths(observation: object) -> tuple[str, ...] | None:
    if not hasattr(observation, "succeeded") or not bool(getattr(observation, "succeeded")) or not isinstance(getattr(observation, "stdout", None), str):
        return None
    paths = [line for line in observation.stdout.splitlines() if line]
    if any("\x00" in path for path in paths):
        return None
    return tuple(sorted(paths))


def _blocked(old_head_sha: str, reason: str) -> BranchRefreshMutationResult:
    return BranchRefreshMutationResult(status="blocked", old_head_sha=old_head_sha, reason_code=reason)


def _ambiguous(old_head_sha: str, reason: str) -> BranchRefreshMutationResult:
    return BranchRefreshMutationResult(status="ambiguous", old_head_sha=old_head_sha, reason_code=reason)
