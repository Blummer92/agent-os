from __future__ import annotations

from dataclasses import dataclass, field
import os
import subprocess
from types import SimpleNamespace

from scripts.agent_os_github_git_objects import BranchUpdateObservation
from scripts.agent_os_issue_labels.pr_branch_refresh import (
    BranchRefreshValidationResult,
    PullRequestBranchRefreshRequest,
    PullRequestBranchSnapshot,
)
import scripts.agent_os_issue_labels.pr_branch_refresh_provider as provider_module
from scripts.agent_os_issue_labels.pr_branch_refresh_provider import (
    GitHubPullRequestBranchRefreshBackingProvider,
    ProductionPullRequestBranchRefreshProvider,
    project_github_changed_paths,
    run_production_pull_request_branch_refresh,
)

OLD = "1" * 40
BASE = "2" * 40
MAIN = "3" * 40
NEW = "4" * 40
MERGED_TREE = "5" * 40
MERGE_COMMIT = "6" * 40
MERGE_BASE = "0" * 40
MAIN_EPOCH = "1700000000"


@dataclass
class FakeRunner:
    observations: list[BranchUpdateObservation]
    calls: list[tuple[tuple[str, ...], str, dict[str, str]]] = field(default_factory=list)
    head_subject: str = ""
    # Legacy tests can opt into synthetic successful lineage probes; new
    # strict tests exercise every Git observation in its real call order.
    strict_lineage: bool = False

    def run(self, argv, *, cwd, env):
        argv = tuple(argv)
        # #2921 adds read-only lineage probes before the existing preparation
        # sequence. Legacy provider tests model one admitted feature path and keep
        # their historical call assertions focused on the mutation lifecycle.
        if not self.strict_lineage:
            if len(argv) >= 6 and argv[0:3] == ("git", "diff", "--name-only") and argv[-2:] == (MERGE_BASE, OLD):
                return observation(stdout="scripts/example.py\n")
            if argv[:3] == ("git", "rev-list", "--no-merges"):
                return observation(stdout=f"{OLD}\n")
            if len(argv) >= 2 and argv[0:2] == ("git", "diff-tree"):
                return observation(stdout="scripts/example.py\n")
            if len(argv) >= 3 and argv[0:3] == ("git", "rev-list", "--first-parent") and "--merges" in argv:
                return observation()
        self.calls.append((argv, cwd, dict(env)))
        if len(argv) >= 4 and argv[0:3] == ("git", "show", "-s") and "--format=%s" in argv:
            return observation(stdout=f"{self.head_subject}\n")
        return self.observations.pop(0)


@dataclass
class FakeBacking:
    branch_snapshot: PullRequestBranchSnapshot
    branch_reads: int = 0
    validation_calls: list[tuple[str, int, str, tuple[str, ...]]] = field(default_factory=list)

    def read_branch(self, repository, pr_number):
        self.branch_reads += 1
        return self.branch_snapshot

    def run_required_validation(self, repository, pr_number, *, head_sha, command_ids):
        self.validation_calls.append((repository, pr_number, head_sha, command_ids))
        return BranchRefreshValidationResult(head_sha=head_sha, status="green", command_ids=command_ids)


@dataclass
class FakeValidationExecutor:
    status: str = "green"

    def run_required_validation(self, repository, pr_number, *, head_sha, command_ids):
        return BranchRefreshValidationResult(head_sha=head_sha, status=self.status, command_ids=command_ids)


class FakeIssue:
    def __init__(self, labels=("branch:behind",)):
        self.labels = [SimpleNamespace(name=label) for label in labels]
        self.added = []
        self.removed = []

    def add_to_labels(self, label):
        self.added.append(label)

    def remove_from_labels(self, label):
        self.removed.append(label)


class FakePull:
    def __init__(self):
        self.base = SimpleNamespace(ref="main")
        self.head = SimpleNamespace(ref="agent/1237-publication-required-continuation", sha=OLD)
        self.mergeable = True
        self.mergeable_state = "clean"
        self.draft = True

    def get_files(self):
        return [SimpleNamespace(filename="scripts/example.py")]


class FakeRepo:
    def __init__(self):
        self.pull = FakePull()
        self.issue = FakeIssue()

    def get_pull(self, pr_number):
        return self.pull

    def get_branch(self, branch):
        sha = MAIN if branch == "main" else BASE
        return SimpleNamespace(commit=SimpleNamespace(sha=sha))

    def compare(self, base, head):
        return SimpleNamespace(status="diverged")



class FakeGithub:
    def __init__(self, repo=None, *, fail=False):
        self.repo = repo or FakeRepo()
        self.fail = fail

    def get_repo(self, repository):
        if self.fail:
            raise RuntimeError("unavailable")
        return self.repo


def observation(*, stdout="", return_code=0, started=True, timed_out=False, termination_confirmed=True):
    return BranchUpdateObservation(
        started=started,
        return_code=return_code,
        timed_out=timed_out,
        termination_confirmed=termination_confirmed,
        stdout=stdout,
    )


def snapshot(*, head=OLD, base=BASE, main=MAIN, state="behind", mergeability="mergeable"):
    return PullRequestBranchSnapshot(
        repository="Blummer92/agent-os",
        pr_number=1363,
        base_branch="main",
        base_sha=base,
        head_branch="agent/1237-publication-required-continuation",
        head_sha=head,
        current_main_sha=main,
        branch_state=state,
        mergeability=mergeability,
        changed_paths=("scripts/example.py",),
    )


def request(**overrides):
    values = dict(
        repository="Blummer92/agent-os",
        pr_number=1363,
        base_branch="main",
        expected_base_sha=MAIN,
        expected_head_sha=OLD,
        current_main_sha=MAIN,
        authorization_id="authorization-1365",
        authorization_current=True,
        allowed_changed_paths=("scripts/example.py",),
        forbidden_paths=(".github/workflows/x.yml",),
        required_validation_command_ids=("focused",),
        branch_refresh_authorized=True,
    )
    values.update(overrides)
    return PullRequestBranchRefreshRequest(**values)


def provider(backing, runner, **overrides):
    values = dict(
        backing=backing,
        runner=runner,
        repository_root="/workspace/agent-os",
        invocation_id="invocation-1365",
        authorization_id="authorization-1365",
        authorization_current=True,
        branch_update_authorized=True,
        environment={"GIT_CONFIG_NOSYSTEM": "1"},
    )
    values.update(overrides)
    return ProductionPullRequestBranchRefreshProvider(**values)


def invoke(subject):
    return subject.rebase_onto_main(
        "Blummer92/agent-os",
        1363,
        expected_head_sha=OLD,
        expected_base_sha=BASE,
        current_main_sha=MAIN,
    )


def test_rebase_preparation_then_expected_head_transport_updates_once():
    backing = FakeBacking(snapshot())
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout=f"{OLD}\trefs/heads/agent/1237-publication-required-continuation\n"),
        observation(),
        observation(stdout=f"{NEW}\trefs/heads/agent/1237-publication-required-continuation\n"),
    ])
    result = invoke(provider(
        backing,
        runner,
        environment={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Untrusted Caller",
            "GIT_AUTHOR_EMAIL": "caller@example.invalid",
            "GIT_COMMITTER_NAME": "Different Caller",
            "GIT_COMMITTER_EMAIL": "different@example.invalid",
        },
    ))
    assert result.status == "updated"
    assert result.old_head_sha == OLD and result.new_head_sha == NEW
    assert runner.calls[0][0] == ("git", "merge-base", OLD, MAIN)
    assert runner.calls[1][0] == ("git", "rev-list", "--merges", f"{MERGE_BASE}..{OLD}")
    assert runner.calls[2][0] == ("git", "show", "-s", "--format=%s", OLD)
    assert runner.calls[3][0] == ("git", "rebase", "--no-autostash", "--onto", MAIN, MERGE_BASE, OLD)
    assert runner.calls[3][2]["GIT_AUTHOR_NAME"] == "Agent OS Branch Refresh"
    assert runner.calls[3][2]["GIT_AUTHOR_EMAIL"] == "agent-os-branch-refresh@localhost"
    assert runner.calls[3][2]["GIT_COMMITTER_NAME"] == "Agent OS Branch Refresh"
    assert runner.calls[3][2]["GIT_COMMITTER_EMAIL"] == "agent-os-branch-refresh@localhost"
    assert all("merge-tree" not in call[0] for call in runner.calls)
    assert sum("push" in call[0] for call in runner.calls) == 1


def test_previously_refreshed_candidate_uses_merge_tree_without_rebase():
    backing = FakeBacking(snapshot())
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(stdout=f"{MERGED_TREE}\n"),
        observation(stdout=f"{MAIN_EPOCH}\n"),
        observation(stdout=f"{NEW}\n"),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout="scripts/example.py\n"),
        observation(stdout=f"{OLD}\trefs/heads/agent/1237-publication-required-continuation\n"),
        observation(),
        observation(stdout=f"{NEW}\trefs/heads/agent/1237-publication-required-continuation\n"),
    ], head_subject=provider_module._TOPOLOGY_COMMIT_MESSAGE)
    result = invoke(provider(backing, runner))
    assert result.status == "updated"
    assert result.new_head_sha == NEW
    assert runner.calls[2][0] == ("git", "show", "-s", "--format=%s", OLD)
    assert runner.calls[3][0] == ("git", "merge-tree", "--write-tree", MAIN, OLD)
    assert all("rebase" not in call[0] for call in runner.calls)
    assert sum("push" in call[0] for call in runner.calls) == 1


def test_merge_shaped_candidate_uses_final_tree_and_expected_head_transport_once():
    backing = FakeBacking(snapshot())
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\n"),
        observation(stdout=f"{MERGED_TREE}\n"),
        observation(stdout=f"{MAIN_EPOCH}\n"),
        observation(stdout=f"{NEW}\n"),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout="scripts/example.py\n"),
        observation(stdout=f"{OLD}\trefs/heads/agent/1237-publication-required-continuation\n"),
        observation(),
        observation(stdout=f"{NEW}\trefs/heads/agent/1237-publication-required-continuation\n"),
    ])
    result = invoke(provider(
        backing,
        runner,
        environment={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Untrusted Caller",
            "GIT_AUTHOR_EMAIL": "caller@example.invalid",
            "GIT_COMMITTER_NAME": "Different Caller",
            "GIT_COMMITTER_EMAIL": "different@example.invalid",
        },
    ))
    assert result.status == "updated"
    assert result.new_head_sha == NEW
    assert runner.calls[2][0] == ("git", "merge-tree", "--write-tree", MAIN, OLD)
    assert runner.calls[3][0] == ("git", "show", "-s", "--format=%ct", MAIN)
    assert runner.calls[4][0][:5] == ("git", "commit-tree", MERGED_TREE, "-p", MAIN)
    assert runner.calls[4][2]["GIT_AUTHOR_NAME"] == "Agent OS Branch Refresh"
    assert runner.calls[4][2]["GIT_AUTHOR_EMAIL"] == "agent-os-branch-refresh@localhost"
    assert runner.calls[4][2]["GIT_COMMITTER_NAME"] == "Agent OS Branch Refresh"
    assert runner.calls[4][2]["GIT_COMMITTER_EMAIL"] == "agent-os-branch-refresh@localhost"
    assert runner.calls[4][2]["GIT_AUTHOR_DATE"] == f"@{MAIN_EPOCH} +0000"
    assert runner.calls[4][2]["GIT_COMMITTER_DATE"] == f"@{MAIN_EPOCH} +0000"
    assert runner.calls[5][0] == ("git", "checkout", "--detach", NEW)
    assert runner.calls[7][0] == ("git", "diff", "--name-only", "--no-renames", MAIN, NEW)
    assert all("rebase" not in call[0] for call in runner.calls)
    assert sum("push" in call[0] for call in runner.calls) == 1


def test_merge_shaped_tree_conflict_blocks_without_transport_or_retry():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\n"),
        observation(return_code=1),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "reconciliation.semantic-conflict"
    assert all("push" not in call[0] for call in runner.calls)
    assert len(runner.calls) == 3


def test_merge_shaped_uncertain_tree_blocks_without_transport():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\n"),
        observation(return_code=None, timed_out=True, termination_confirmed=False),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "ambiguous"
    assert result.reason_code == "topology-merge-tree-outcome-uncertain"
    assert all("push" not in call[0] for call in runner.calls)


def test_merge_shaped_missing_main_timestamp_blocks_before_candidate_commit():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\n"),
        observation(stdout=f"{MERGED_TREE}\n"),
        observation(stdout="not-a-timestamp\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "topology-main-timestamp-unavailable"
    assert all("commit-tree" not in call[0] for call in runner.calls)
    assert all("push" not in call[0] for call in runner.calls)


def test_merge_shaped_scope_mismatch_blocks_before_transport():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\n"),
        observation(stdout=f"{MERGED_TREE}\n"),
        observation(stdout=f"{MAIN_EPOCH}\n"),
        observation(stdout=f"{NEW}\n"),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout="scripts/other.py\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "topology-candidate-scope-mismatch"
    assert all("push" not in call[0] for call in runner.calls)


def test_unproven_multiple_merge_commits_fail_closed_before_candidate_preparation():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\n{'7' * 40}\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "topology-history-ambiguous"
    assert len(runner.calls) == 2
    assert all("merge-tree" not in call[0] for call in runner.calls)
    assert all("push" not in call[0] for call in runner.calls)


def test_ambiguous_topology_marker_fails_closed_before_candidate_preparation():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout="not-a-sha\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "topology-history-ambiguous"
    assert len(runner.calls) == 2


def test_duplicate_merge_history_fails_closed_before_candidate_preparation():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\n{MERGE_COMMIT}\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "topology-history-ambiguous"
    assert all("push" not in call[0] for call in runner.calls)


def test_excessive_merge_history_fails_closed_before_candidate_preparation():
    history = "".join(f"{value:040x}\n" for value in range(33))
    runner = FakeRunner([observation(stdout=f"{MERGE_BASE}\n"), observation(stdout=history)])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "topology-history-ambiguous"
    assert all("merge-tree" not in call[0] for call in runner.calls)


def test_malformed_second_merge_fails_closed_before_candidate_preparation():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout=f"{MERGE_COMMIT}\nnot-a-sha\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "topology-history-ambiguous"
    assert all("push" not in call[0] for call in runner.calls)


def test_moved_head_blocks_before_any_git_command():
    runner = FakeRunner([])
    result = invoke(provider(FakeBacking(snapshot(head="5" * 40)), runner))
    assert result.reason_code == "head.moved-before-preparation" and runner.calls == []


def test_moved_main_blocks_before_any_git_command():
    runner = FakeRunner([])
    result = invoke(provider(FakeBacking(snapshot(main="6" * 40)), runner))
    assert result.reason_code == "base.moved-before-preparation" and runner.calls == []


def test_conflicted_branch_reaches_deterministic_git_preparation():
    runner = FakeRunner([observation(return_code=1)])
    result = invoke(provider(FakeBacking(snapshot(mergeability="conflicted")), runner))
    assert result.reason_code == "merge-base-unavailable"
    assert runner.calls[0][0] == ("git", "merge-base", OLD, MAIN)


def test_transport_authorization_blocks_before_local_preparation():
    runner = FakeRunner([])
    result = invoke(provider(FakeBacking(snapshot()), runner, authorization_current=False))
    assert result.reason_code == "authorization.refresh-required-before-preparation"
    assert runner.calls == []


def test_missing_merge_base_blocks_before_rebase_or_push():
    runner = FakeRunner([observation(return_code=1)])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "merge-base-unavailable"
    assert len(runner.calls) == 1


def test_rebase_failure_is_bounded_and_does_not_attempt_push():
    # #3772: a rejected replay falls back to bounded merge-tree preparation;
    # when the final tree also conflicts the attempt stays blocked and no
    # remote transport is reached.
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(return_code=1),
        observation(),
        observation(return_code=1),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "reconciliation.semantic-conflict"
    assert runner.calls[3][0] == ("git", "rebase", "--no-autostash", "--onto", MAIN, MERGE_BASE, OLD)
    assert runner.calls[4][0] == ("git", "rebase", "--abort")
    assert runner.calls[5][0] == ("git", "merge-tree", "--write-tree", MAIN, OLD)
    assert all("push" not in call[0] for call in runner.calls)


def test_rebase_rejected_falls_back_to_merge_tree_candidate_and_updates_once():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(return_code=1),
        observation(),
        observation(stdout=f"{MERGED_TREE}\n"),
        observation(stdout=f"{MAIN_EPOCH}\n"),
        observation(stdout=f"{NEW}\n"),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout="scripts/example.py\n"),
        observation(stdout=f"{OLD}\trefs/heads/agent/1237-publication-required-continuation\n"),
        observation(),
        observation(stdout=f"{NEW}\trefs/heads/agent/1237-publication-required-continuation\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "updated"
    assert result.old_head_sha == OLD and result.new_head_sha == NEW
    assert runner.calls[3][0] == ("git", "rebase", "--no-autostash", "--onto", MAIN, MERGE_BASE, OLD)
    assert runner.calls[4][0] == ("git", "rebase", "--abort")
    assert runner.calls[5][0] == ("git", "merge-tree", "--write-tree", MAIN, OLD)
    assert runner.calls[10][0] == ("git", "diff", "--name-only", "--no-renames", MAIN, NEW)
    assert sum("push" in call[0] for call in runner.calls) == 1


def test_rebase_abort_failure_blocks_without_fallback_or_transport():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(return_code=1),
        observation(return_code=1),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "rebase-abort-rejected"
    assert all("merge-tree" not in call[0] for call in runner.calls)
    assert all("push" not in call[0] for call in runner.calls)


def test_rebase_abort_uncertain_maps_to_ambiguous_without_fallback():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(return_code=1),
        observation(return_code=None, timed_out=True, termination_confirmed=False),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "ambiguous"
    assert result.reason_code == "rebase-abort-outcome-uncertain"
    assert all("merge-tree" not in call[0] for call in runner.calls)
    assert all("push" not in call[0] for call in runner.calls)


def test_rebase_timeout_is_ambiguous_and_does_not_retry():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(return_code=None, timed_out=True, termination_confirmed=False),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "ambiguous" and len(runner.calls) == 4


def test_unproven_rebased_head_blocks_before_remote_transport():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(),
        observation(stdout="not-a-sha\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.reason_code == "rebased-head-unavailable"
    assert all("push" not in call[0] for call in runner.calls)


def test_rebased_head_unchanged_blocks_before_transport():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(),
        observation(stdout=f"{OLD}\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "blocked"
    assert result.reason_code == "rebased-head-unchanged"
    assert result.new_head_sha is None
    assert all("push" not in call[0] for call in runner.calls)


def test_conflicted_snapshot_routes_directly_to_merge_tree_without_rebase():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(stdout=f"{MERGED_TREE}\n"),
        observation(stdout=f"{MAIN_EPOCH}\n"),
        observation(stdout=f"{NEW}\n"),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout="scripts/example.py\n"),
        observation(stdout=f"{OLD}\trefs/heads/agent/1237-publication-required-continuation\n"),
        observation(),
        observation(stdout=f"{NEW}\trefs/heads/agent/1237-publication-required-continuation\n"),
    ])
    result = invoke(provider(FakeBacking(snapshot(mergeability="conflicted")), runner))
    assert result.status == "updated"
    assert result.new_head_sha == NEW
    assert runner.calls[2][0] == ("git", "merge-tree", "--write-tree", MAIN, OLD)
    assert all("rebase" not in argv for argv, _, _ in runner.calls)
    assert sum("push" in argv for argv, _, _ in runner.calls) == 1


def test_strict_lineage_runner_rejects_unattributed_scope_before_transport():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout="unadmitted.txt\n"),
    ], strict_lineage=True)
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "blocked"
    assert result.reason_code == "lineage-integrity.admitted-scope-mismatch"
    assert len(runner.calls) == 2
    assert runner.calls[1][0] == ("git", "diff", "--name-only", "--no-renames", MERGE_BASE, OLD)
    assert all("push" not in argv for argv, _, _ in runner.calls)


def test_strict_lineage_runner_requires_explicit_history_before_one_push():
    remote_ref = "refs/heads/agent/1237-publication-required-continuation"
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(stdout="scripts/example.py\n"),
        observation(stdout=f"{OLD}\n"),
        observation(stdout="scripts/example.py\n"),
        observation(),
        observation(),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout=f"{OLD}\t{remote_ref}\n"),
        observation(),
        observation(stdout=f"{NEW}\t{remote_ref}\n"),
    ], strict_lineage=True)
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "updated"
    assert result.new_head_sha == NEW
    assert runner.observations == []
    assert runner.calls[1][0] == ("git", "diff", "--name-only", "--no-renames", MERGE_BASE, OLD)
    assert runner.calls[2][0] == ("git", "rev-list", "--no-merges", "--max-count=257", f"{MERGE_BASE}..{OLD}")
    assert runner.calls[3][0] == ("git", "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "--no-renames", OLD)
    assert runner.calls[4][0] == ("git", "rev-list", "--first-parent", "--merges", f"{MERGE_BASE}..{OLD}")
    assert sum("push" in argv for argv, _, _ in runner.calls) == 1


def test_transport_rejection_blocks_with_exact_reason_and_no_second_push():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout=f"{OLD}\trefs/heads/agent/1237-publication-required-continuation\n"),
        observation(return_code=1),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "blocked"
    assert result.reason_code == "transport.push-rejected"
    assert result.new_head_sha is None
    assert sum("push" in argv for argv, _, _ in runner.calls) == 1


def test_transport_uncertainty_maps_to_ambiguous_without_retry():
    runner = FakeRunner([
        observation(stdout=f"{MERGE_BASE}\n"),
        observation(),
        observation(),
        observation(stdout=f"{NEW}\n"),
        observation(stdout=f"{OLD}\trefs/heads/agent/1237-publication-required-continuation\n"),
        observation(return_code=None, timed_out=True, termination_confirmed=False),
    ])
    result = invoke(provider(FakeBacking(snapshot()), runner))
    assert result.status == "ambiguous"
    assert result.reason_code is not None and result.reason_code.startswith("transport.")
    assert result.new_head_sha is None
    assert sum("push" in call[0] for call in runner.calls) == 1


def test_validation_operation_delegates_to_existing_backing_provider():
    backing = FakeBacking(snapshot())
    subject = provider(backing, FakeRunner([]))
    validation = subject.run_required_validation(
        "Blummer92/agent-os", 1363, head_sha=NEW, command_ids=("focused", "aggregate")
    )
    assert validation.status == "green"


def test_live_github_backing_normalizes_branch_scope_evidence():
    repo = FakeRepo()
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(repo),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.head_sha == OLD and branch.current_main_sha == MAIN
    assert branch.branch_state == "behind" and branch.mergeability == "mergeable"
    assert branch.changed_paths == ("scripts/example.py",)


def test_live_github_read_failure_is_fail_closed_unknown_not_authority():
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(fail=True),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.branch_state == "unknown" and branch.mergeability == "unknown"
    assert branch.changed_paths == ()



def test_validation_failure_is_projected_for_existing_lifecycle_owner():
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(),
        request=request(),
        validation_executor=FakeValidationExecutor(status="failing"),
    )
    result = backing.run_required_validation("Blummer92/agent-os", 1363, head_sha=NEW, command_ids=("focused",))
    assert result.status == "failing"


def test_production_entrypoint_delegates_exactly_once_to_1187(monkeypatch):
    calls = []
    sentinel = object()

    def fake_refresh(provider, supplied_request):
        calls.append((provider, supplied_request))
        return sentinel

    monkeypatch.setattr(provider_module, "refresh_pull_request_branch", fake_refresh)
    supplied_request = request()
    runner = FakeRunner([])
    result = run_production_pull_request_branch_refresh(
        github_client=FakeGithub(),
        runner=runner,
        validation_executor=FakeValidationExecutor(),
        request=supplied_request,
        repository_root="/workspace/agent-os",
        invocation_id="invocation-1365",
        environment={"GIT_CONFIG_NOSYSTEM": "1"},
    )

    assert result is sentinel
    assert len(calls) == 1
    delegated_provider, delegated_request = calls[0]
    assert isinstance(delegated_provider, ProductionPullRequestBranchRefreshProvider)
    assert isinstance(delegated_provider.backing, GitHubPullRequestBranchRefreshBackingProvider)
    assert delegated_request is supplied_request
    assert delegated_provider.authorization_id == supplied_request.authorization_id
    assert delegated_provider.authorization_current is supplied_request.authorization_current
    assert delegated_provider.branch_update_authorized is supplied_request.branch_refresh_authorized
    assert runner.calls == []


@dataclass
class LocalGitRunner:
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def run(self, argv, *, cwd, env):
        self.calls.append(tuple(argv))
        try:
            completed = subprocess.run(
                list(argv),
                cwd=cwd,
                env=dict(env),
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except subprocess.TimeoutExpired as error:
            return BranchUpdateObservation(
                started=True,
                return_code=None,
                timed_out=True,
                termination_confirmed=False,
                stdout=str(error.stdout or ""),
                stderr=str(error.stderr or ""),
            )
        return BranchUpdateObservation(
            started=True,
            return_code=completed.returncode,
            timed_out=False,
            termination_confirmed=True,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )


def _git(repo, *args, check=True):
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if check and completed.returncode != 0:
        raise AssertionError(completed.stderr)
    return completed


def _git_out(repo, *args):
    return _git(repo, *args).stdout.strip()


def test_merge_shaped_local_git_fixture_reproduces_old_rebase_rejection_and_v2_succeeds(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")

    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-qm", "base")
    base = _git_out(repo, "rev-parse", "HEAD")

    _git(repo, "switch", "-qc", "feature-a")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "example.py").write_text("A\n", encoding="utf-8")
    _git(repo, "add", "scripts/example.py")
    _git(repo, "commit", "-qm", "feature A")
    feature_a = _git_out(repo, "rev-parse", "HEAD")

    _git(repo, "switch", "-qc", "feature-b", base)
    (repo / "scripts").mkdir(exist_ok=True)
    (repo / "scripts" / "example.py").write_text("B\n", encoding="utf-8")
    _git(repo, "add", "scripts/example.py")
    _git(repo, "commit", "-qm", "feature B")
    feature_b = _git_out(repo, "rev-parse", "HEAD")

    tree_b = _git_out(repo, "rev-parse", f"{feature_b}^{{tree}}")
    reconciled = _git_out(
        repo,
        "commit-tree",
        tree_b,
        "-p",
        feature_a,
        "-p",
        feature_b,
        "-m",
        "reconcile selected B",
    )
    _git(repo, "reset", "-q", "--hard", reconciled)
    (repo / "scripts" / "example.py").write_text("B\nrepair\n", encoding="utf-8")
    _git(repo, "add", "scripts/example.py")
    _git(repo, "commit", "-qm", "repair")
    feature_head = _git_out(repo, "rev-parse", "HEAD")

    _git(repo, "switch", "-qc", "main-new", base)
    (repo / "main.txt").write_text("main\n", encoding="utf-8")
    _git(repo, "add", "main.txt")
    _git(repo, "commit", "-qm", "main advance")
    current_main = _git_out(repo, "rev-parse", "HEAD")
    merge_base = _git_out(repo, "merge-base", feature_head, current_main)

    _git(repo, "checkout", "-q", "--detach", feature_head)
    old_rebase = _git(
        repo,
        "rebase",
        "--no-autostash",
        "--onto",
        current_main,
        merge_base,
        feature_head,
        check=False,
    )
    assert old_rebase.returncode != 0
    _git(repo, "rebase", "--abort")

    live = PullRequestBranchSnapshot(
        repository="Blummer92/agent-os",
        pr_number=1397,
        base_branch="main",
        base_sha=current_main,
        head_branch="agent/1387-governed-visual-identity",
        head_sha=feature_head,
        current_main_sha=current_main,
        branch_state="behind",
        mergeability="mergeable",
        changed_paths=("scripts/example.py",),
    )
    subject = ProductionPullRequestBranchRefreshProvider(
        backing=FakeBacking(live),
        runner=LocalGitRunner(),
        repository_root=str(repo),
        invocation_id="invocation-1463",
        authorization_id="authorization-1463",
        authorization_current=True,
        branch_update_authorized=True,
        environment=dict(os.environ),
    )
    candidate = subject._prepare_merge_shaped_candidate(
        expected_head_sha=feature_head,
        current_main_sha=current_main,
        admitted_paths=live.changed_paths,
    )

    assert isinstance(candidate, str)
    assert _git_out(repo, "rev-parse", f"{candidate}^1") == current_main
    assert _git_out(repo, "diff", "--name-only", "--no-renames", current_main, candidate) == "scripts/example.py"
    assert (repo / "scripts" / "example.py").read_text(encoding="utf-8") == "B\nrepair\n"


def _commit_file(repo, path, content, message):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", path)
    _git(repo, "commit", "-qm", message)
    return _git_out(repo, "rev-parse", "HEAD")


def _local_integrity_provider(repo):
    return ProductionPullRequestBranchRefreshProvider(
        backing=FakeBacking(snapshot()),
        runner=LocalGitRunner(),
        repository_root=str(repo),
        invocation_id="invocation-2921",
        authorization_id="authorization-2921",
        authorization_current=True,
        branch_update_authorized=True,
        environment=dict(os.environ),
    )


def test_conflicted_snapshot_uses_native_merge_tree_without_rebase(tmp_path):
    # The snapshot is deliberately marked conflicted to prove topology
    # dispatch: Git's independent final-tree reconciliation is still clean.
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    _commit_file(repo, "base.txt", "base\n", "base")
    _git(repo, "switch", "-qc", "feature")
    old = _commit_file(repo, "scripts/example.py", "feature\n", "feature")
    _git(repo, "switch", "-q", "main")
    main = _commit_file(repo, "main.txt", "main\n", "main")

    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(remote, "init", "--bare", "-q")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "origin", f"{old}:refs/heads/feature")
    _git(repo, "checkout", "-q", "--detach", old)

    live = PullRequestBranchSnapshot(
        repository="Blummer92/agent-os", pr_number=1363,
        base_branch="main", base_sha=main, head_branch="feature",
        head_sha=old, current_main_sha=main, branch_state="behind",
        mergeability="conflicted", changed_paths=("scripts/example.py",),
    )
    subject = _local_integrity_provider(repo)
    subject.backing = FakeBacking(live)
    result = subject.rebase_onto_main(
        "Blummer92/agent-os", 1363, expected_head_sha=old,
        expected_base_sha=main, current_main_sha=main,
    )
    assert result.status == "updated"
    assert result.new_head_sha is not None and result.new_head_sha != old
    assert _git_out(repo, "rev-parse", f"{result.new_head_sha}^1") == main
    assert _git_out(repo, "diff", "--name-only", "--no-renames", main, result.new_head_sha) == "scripts/example.py"
    assert all("rebase" not in argv for argv in subject.runner.calls)
    assert sum("push" in argv for argv in subject.runner.calls) == 1


def test_linear_replay_conflict_falls_back_to_merge_tree_candidate_with_local_git(tmp_path):
    # #3772 shape: a linear feature lineage whose intermediate replay conflicts
    # with current main while the final tree reconciles cleanly. The fallback
    # must restore the working tree and produce the bounded merge-tree
    # candidate through the same preparation path a conflicted branch uses.
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    _commit_file(repo, "changelog.txt", "anchor\n", "base")
    _git(repo, "switch", "-qc", "agent/linear-replay-conflict")
    _commit_file(repo, "changelog.txt", "feature entry\nanchor\n", "feature 1")
    _commit_file(repo, "changelog.txt", "anchor\nfeature entry\n", "feature 2 repair")
    feature_head = _git_out(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-q", "main")
    _commit_file(repo, "changelog.txt", "main entry\nanchor\n", "main advance")
    current_main = _git_out(repo, "rev-parse", "HEAD")
    merge_base = _git_out(repo, "merge-base", feature_head, current_main)

    _git(repo, "checkout", "-q", "--detach", feature_head)
    replay = _git(
        repo,
        "rebase",
        "--no-autostash",
        "--onto",
        current_main,
        merge_base,
        feature_head,
        check=False,
    )
    assert replay.returncode != 0

    live = PullRequestBranchSnapshot(
        repository="Blummer92/agent-os",
        pr_number=3772,
        base_branch="main",
        base_sha=current_main,
        head_branch="agent/linear-replay-conflict",
        head_sha=feature_head,
        current_main_sha=current_main,
        branch_state="behind",
        mergeability="mergeable",
        changed_paths=("changelog.txt",),
    )
    subject = _local_integrity_provider(repo)
    subject.backing = FakeBacking(live)
    candidate = subject._rebase_rejected_fallback(
        expected_head_sha=feature_head,
        current_main_sha=current_main,
        admitted_paths=live.changed_paths,
    )

    assert isinstance(candidate, str)
    assert _git_out(repo, "rev-parse", f"{candidate}^1") == current_main
    assert _git_out(repo, "diff", "--name-only", "--no-renames", current_main, candidate) == "changelog.txt"
    assert (repo / "changelog.txt").read_text(encoding="utf-8") == "main entry\nanchor\nfeature entry\n"


def _multiple_merge_fixture(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    base = _commit_file(repo, "base.txt", "base\n", "base")
    _git(repo, "switch", "-qc", "agent/multiple-merges")
    _commit_file(repo, "scripts/example.py", "feature\n", "feature")
    for number in (1, 2):
        _git(repo, "switch", "-q", "main")
        _commit_file(repo, f"main-{number}.txt", f"main {number}\n", f"main {number}")
        _git(repo, "switch", "-q", "agent/multiple-merges")
        _git(repo, "merge", "--no-ff", "main", "-m", f"merge main {number}")
    old = _git_out(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-q", "main")
    main = _commit_file(repo, "current-main.txt", "preserve current main\n", "current main")
    _git(repo, "checkout", "-q", "--detach", old)
    live = PullRequestBranchSnapshot(
        repository="Blummer92/agent-os", pr_number=3183, base_branch="main",
        base_sha=main, head_branch="agent/multiple-merges", head_sha=old,
        current_main_sha=main, branch_state="behind", mergeability="mergeable",
        changed_paths=("scripts/example.py",),
    )
    subject = _local_integrity_provider(repo)
    subject.backing = FakeBacking(live)
    return repo, old, main, subject


def test_proven_multiple_merges_preserve_current_main_and_publish_once(tmp_path):
    repo, old, main, subject = _multiple_merge_fixture(tmp_path)
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(remote, "init", "--bare", "-q")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "origin", f"{old}:refs/heads/agent/multiple-merges")
    result = subject.rebase_onto_main(
        "Blummer92/agent-os", 3183, expected_head_sha=old,
        expected_base_sha=main, current_main_sha=main,
    )
    assert result.status == "updated"
    assert result.new_head_sha != old
    assert _git_out(repo, "rev-parse", f"{result.new_head_sha}^1") == main
    assert _git_out(repo, "diff", "--name-only", main, result.new_head_sha) == "scripts/example.py"
    assert (repo / "current-main.txt").read_text() == "preserve current main\n"
    assert (repo / "scripts/example.py").read_text() == "feature\n"
    assert _git_out(repo, "ls-remote", "origin", "refs/heads/agent/multiple-merges").startswith(result.new_head_sha)
    assert sum("push" in argv for argv in subject.runner.calls) == 1
    assert all("rebase" not in argv for argv in subject.runner.calls)


def test_multiple_merges_reject_semantic_conflict_without_publication(tmp_path):
    repo, old, main, subject = _multiple_merge_fixture(tmp_path)
    _git(repo, "checkout", "-q", "--detach", main)
    main = _commit_file(repo, "scripts/example.py", "different main\n", "conflicting main")
    subject.backing.branch_snapshot = PullRequestBranchSnapshot(
        repository="Blummer92/agent-os", pr_number=3183, base_branch="main",
        base_sha=main, head_branch="agent/multiple-merges", head_sha=old,
        current_main_sha=main, branch_state="behind", mergeability="conflicted",
        changed_paths=("scripts/example.py",),
    )
    result = subject.rebase_onto_main(
        "Blummer92/agent-os", 3183, expected_head_sha=old,
        expected_base_sha=main, current_main_sha=main,
    )
    assert result.status == "blocked"
    assert result.reason_code == "reconciliation.semantic-conflict"
    assert result.new_head_sha is None
    assert all("push" not in argv for argv in subject.runner.calls)


def test_multiple_merges_reject_expanded_scope_before_publication(tmp_path):
    repo, old, main, subject = _multiple_merge_fixture(tmp_path)
    _git(repo, "checkout", "-q", "--detach", old)
    old = _commit_file(repo, "unadmitted.txt", "outside scope\n", "outside scope")
    subject.backing.branch_snapshot = PullRequestBranchSnapshot(
        repository="Blummer92/agent-os", pr_number=3183, base_branch="main",
        base_sha=main, head_branch="agent/multiple-merges", head_sha=old,
        current_main_sha=main, branch_state="behind", mergeability="mergeable",
        changed_paths=("scripts/example.py",),
    )
    result = subject.rebase_onto_main(
        "Blummer92/agent-os", 3183, expected_head_sha=old,
        expected_base_sha=main, current_main_sha=main,
    )
    assert result.reason_code == "lineage-integrity.admitted-scope-mismatch"
    assert result.new_head_sha is None
    assert all("push" not in argv for argv in subject.runner.calls)


def test_lineage_commit_history_probe_failure_blocks_without_publication(monkeypatch):
    runner = FakeRunner([])
    original_run = runner.run

    def fail_history(argv, *, cwd, env):
        if tuple(argv[:3]) == ("git", "rev-list", "--no-merges"):
            return observation(return_code=1)
        return original_run(argv, cwd=cwd, env=env)

    monkeypatch.setattr(runner, "run", fail_history)
    result = provider(FakeBacking(snapshot()), runner)._lineage_integrity_blocker(
        merge_base_sha=MERGE_BASE, expected_head_sha=OLD,
        admitted_paths=("scripts/example.py",),
    )
    assert result == "lineage-integrity.commit-history-unavailable"
    assert all("push" not in argv for argv, _, _ in runner.calls)


def test_lineage_commit_history_limit(monkeypatch):
    runner = FakeRunner([])
    original_run = runner.run
    commands = []

    count = 257

    def read_history(argv, *, cwd, env):
        commands.append(tuple(argv))
        if tuple(argv[:3]) == ("git", "rev-list", "--no-merges"):
            return observation(stdout="".join(f"{i:040x}\n" for i in range(1, count + 1)))
        return original_run(argv, cwd=cwd, env=env)

    monkeypatch.setattr(runner, "run", read_history)
    result = provider(FakeBacking(snapshot()), runner)._lineage_integrity_blocker(
        merge_base_sha=MERGE_BASE, expected_head_sha=OLD,
        admitted_paths=("scripts/example.py",),
    )
    assert result == "lineage-integrity.commit-history-too-large"
    assert "--max-count=257" in commands[1]
    assert not any(argv[1] in ("diff-tree", "push") for argv in commands)

    count = 256
    commands.clear()
    assert provider(FakeBacking(snapshot()), runner)._lineage_integrity_blocker(
        merge_base_sha=MERGE_BASE, expected_head_sha=OLD,
        admitted_paths=("scripts/example.py",),
    ) is None
    assert sum(argv[1] == "diff-tree" for argv in commands) == count
    assert not any(argv[1] == "push" for argv in commands)


def test_lineage_malformed_merge_parents_block_before_transport():
    class MergeHistoryRunner(FakeRunner):
        def run(self, argv, *, cwd, env):
            if tuple(argv[:4]) == ("git", "rev-list", "--first-parent", "--merges"):
                self.calls.append((tuple(argv), cwd, dict(env)))
                return observation(stdout=f"{MERGE_COMMIT}\n")
            return super().run(argv, cwd=cwd, env=env)

    runner = MergeHistoryRunner([observation(stdout=f"{MERGE_COMMIT}\n")])
    result = provider(FakeBacking(snapshot()), runner)._lineage_integrity_blocker(
        merge_base_sha=MERGE_BASE, expected_head_sha=OLD,
        admitted_paths=("scripts/example.py",),
    )
    assert result == "lineage-integrity.merge-parents-ambiguous"
    assert all("push" not in argv for argv, _, _ in runner.calls)


def test_lineage_semantic_conflict_blocks_without_transport():
    class MergeHistoryRunner(FakeRunner):
        def run(self, argv, *, cwd, env):
            if tuple(argv[:4]) == ("git", "rev-list", "--first-parent", "--merges"):
                self.calls.append((tuple(argv), cwd, dict(env)))
                return observation(stdout=f"{MERGE_COMMIT}\n")
            return super().run(argv, cwd=cwd, env=env)

    runner = MergeHistoryRunner([
        observation(stdout=f"{MERGE_COMMIT} {MERGE_BASE} {OLD}\n"),
        observation(return_code=1),
    ])
    result = provider(FakeBacking(snapshot()), runner)._lineage_integrity_blocker(
        merge_base_sha=MERGE_BASE, expected_head_sha=OLD,
        admitted_paths=("scripts/example.py",),
    )
    assert result == "lineage-integrity.semantic-conflict"
    assert all("push" not in argv for argv, _, _ in runner.calls)


def test_lineage_integrity_rejects_path_introduced_only_by_hand_built_merge(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    base = _commit_file(repo, "base.txt", "base\n", "base")

    _git(repo, "switch", "-qc", "main-line", base)
    main_head = _commit_file(repo, "main.txt", "new-main\n", "main fix")
    _git(repo, "switch", "-qc", "unrelated", base)
    unrelated = _commit_file(repo, "protected.txt", "unrelated\n", "unrelated work")

    _git(repo, "switch", "-qc", "feature", base)
    feature_commit = _commit_file(repo, "feature.txt", "feature\n", "feature work")

    # Neither parent contains this path; only the proposed merge introduces it.
    unrelated_tree = _git_out(repo, "rev-parse", f"{unrelated}^{{tree}}")
    stale_merge = _git_out(
        repo,
        "commit-tree",
        unrelated_tree,
        "-p",
        feature_commit,
        "-p",
        main_head,
        "-m",
        "hand-built reconcile",
    )

    blocker = _local_integrity_provider(repo)._lineage_integrity_blocker(
        merge_base_sha=base,
        expected_head_sha=stale_merge,
        admitted_paths=("protected.txt",),
    )
    assert blocker == "lineage-integrity.merge-only-path"


def test_lineage_integrity_accepts_paths_owned_by_non_merge_feature_commits(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    base = _commit_file(repo, "base.txt", "base\n", "base")

    _git(repo, "switch", "-qc", "feature", base)
    feature_head = _commit_file(repo, "feature.txt", "feature\n", "feature work")

    blocker = _local_integrity_provider(repo)._lineage_integrity_blocker(
        merge_base_sha=base,
        expected_head_sha=feature_head,
        admitted_paths=("feature.txt",),
    )
    assert blocker is None



def test_lineage_integrity_accepts_clean_side_branch_paths(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    base = _commit_file(repo, "base.txt", "base\n", "base")

    _git(repo, "switch", "-qc", "side", base)
    _commit_file(repo, "side.txt", "side\n", "side feature")
    _git(repo, "switch", "-qc", "feature", base)
    _commit_file(repo, "feature.txt", "feature\n", "first-parent feature")
    _git(repo, "merge", "--no-ff", "--no-edit", "side")

    assert _local_integrity_provider(repo)._lineage_integrity_blocker(
        merge_base_sha=base,
        expected_head_sha=_git_out(repo, "rev-parse", "HEAD"),
        admitted_paths=("feature.txt", "side.txt"),
    ) is None


def test_lineage_integrity_rejects_merge_commit_tree_that_differs_from_clean_git_merge(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    base = _commit_file(repo, "shared.txt", "base\n", "base")

    _git(repo, "switch", "-qc", "main-line", base)
    main_head = _commit_file(repo, "main.txt", "main\n", "main work")

    _git(repo, "switch", "-qc", "feature", base)
    feature_head = _commit_file(repo, "feature.txt", "feature\n", "feature work")

    # Parents merge cleanly, but manufacture a merge commit with only the
    # feature parent's tree. This drops main.txt despite there being no conflict.
    feature_tree = _git_out(repo, "rev-parse", f"{feature_head}^{{tree}}")
    stale_merge = _git_out(
        repo,
        "commit-tree",
        feature_tree,
        "-p",
        feature_head,
        "-p",
        main_head,
        "-m",
        "stale reconcile tree",
    )

    blocker = _local_integrity_provider(repo)._lineage_integrity_blocker(
        merge_base_sha=base,
        expected_head_sha=stale_merge,
        admitted_paths=("feature.txt",),
    )
    assert blocker == "lineage-integrity.stale-merge-tree"


class SequencedPullRepo(FakeRepo):
    """#3127: get_pull returns a scripted sequence of mergeability states."""

    def __init__(self, states):
        super().__init__()
        self.states = list(states)
        self.get_pull_calls = 0

    def get_pull(self, pr_number):
        self.get_pull_calls += 1
        index = min(self.get_pull_calls - 1, len(self.states) - 1)
        state = self.states[index]
        pull = FakePull()
        if state == "unknown":
            pull.mergeable = None
            pull.mergeable_state = "unknown"
        elif state == "conflicted":
            pull.mergeable = False
            pull.mergeable_state = "dirty"
        else:
            pull.mergeable = True
            pull.mergeable_state = "clean"
        return pull


def _no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(provider_module, "time", SimpleNamespace(sleep=lambda s: sleeps.append(s)))
    return sleeps


def test_read_branch_warms_transient_unknown_mergeability(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    repo = SequencedPullRepo(["unknown", "unknown", "mergeable"])
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(repo),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.mergeability == "mergeable"
    assert repo.get_pull_calls == 3
    assert sleeps == [provider_module._MERGEABILITY_WARMUP_DELAY_SECONDS] * 2


def test_read_branch_keeps_unknown_after_bounded_warmup(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    repo = SequencedPullRepo(["unknown"] * 10)
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(repo),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.mergeability == "unknown"
    assert repo.get_pull_calls == 1 + provider_module._MERGEABILITY_WARMUP_ATTEMPTS
    assert len(sleeps) == provider_module._MERGEABILITY_WARMUP_ATTEMPTS


def test_read_branch_warmup_tolerates_refetch_error(monkeypatch):
    _no_sleep(monkeypatch)
    repo = SequencedPullRepo(["unknown"])
    real_get_pull = repo.get_pull
    calls = {"n": 0}

    def flaky(pr_number):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("transient refetch failure")
        return real_get_pull(pr_number)

    repo.get_pull = flaky
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(repo),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.mergeability == "unknown"


def test_read_branch_does_not_warm_conflicted_mergeability(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    repo = SequencedPullRepo(["conflicted"])
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(repo),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.mergeability == "conflicted"
    assert repo.get_pull_calls == 1
    assert sleeps == []


def test_preparation_blocker_names_mergeability_unknown():
    snap = snapshot(state="behind", mergeability="unknown")
    assert provider_module._preparation_blocker(
        snap,
        repository="Blummer92/agent-os",
        pr_number=1363,
        expected_head_sha=OLD,
        expected_base_sha=BASE,
        current_main_sha=MAIN,
    ) == "branch.mergeability-unknown-before-preparation"


# --- Rename-aware GitHub scope projection (PR #4189: 45 rows, 47 Git paths) ---

def _file_row(filename, *, status=None, previous_filename=None):
    row = SimpleNamespace(filename=filename)
    if status is not None:
        row.status = status
    if previous_filename is not None:
        row.previous_filename = previous_filename
    return row


def test_projection_counts_raw_rows_then_includes_both_rename_paths():
    # The exact PR #4189 rename pair, plus one add and one modification.
    rows = [
        _file_row(
            "08_Tooling/agent-os-execution-service/tests/ckr6_fake_provider_process.py",
            status="renamed",
            previous_filename="08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_model_gateway/fake_provider.py",
        ),
        _file_row(
            "08_Tooling/agent-os-execution-service/tests/test_ckr6_guidance_gateway.py",
            status="renamed",
            previous_filename="08_Tooling/agent-os-execution-service/tests/test_ckr6_guidance_gateway_pilot.py",
        ),
        _file_row("08_Tooling/agent-os-execution-service/tests/test_new.py", status="added"),
        _file_row("08_Tooling/agent-os-execution-service/pyproject.toml", status="modified"),
    ]
    assert project_github_changed_paths(rows, expected_row_count=4) == (
        "08_Tooling/agent-os-execution-service/pyproject.toml",
        "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_model_gateway/fake_provider.py",
        "08_Tooling/agent-os-execution-service/tests/ckr6_fake_provider_process.py",
        "08_Tooling/agent-os-execution-service/tests/test_ckr6_guidance_gateway.py",
        "08_Tooling/agent-os-execution-service/tests/test_ckr6_guidance_gateway_pilot.py",
        "08_Tooling/agent-os-execution-service/tests/test_new.py",
    )


def test_projection_accepts_mapping_rows_and_swap_renames():
    rows = [
        {"filename": "b.py", "status": "renamed", "previous_filename": "a.py"},
        {"filename": "a.py", "status": "renamed", "previous_filename": "b.py"},
    ]
    assert project_github_changed_paths(rows, expected_row_count=2) == ("a.py", "b.py")


def test_projection_copy_does_not_admit_unchanged_source_path():
    rows = [
        {"filename": "new.py", "status": "copied", "previous_filename": "old.py"},
        {"filename": "kept.py", "status": "modified"},
    ]
    assert project_github_changed_paths(rows, expected_row_count=2) == (
        "kept.py",
        "new.py",
    )


def test_projection_rejects_incomplete_file_list_and_missing_rename_source():
    import pytest

    rows = [_file_row("a.py", status="modified")]
    with pytest.raises(ValueError, match="incomplete"):
        project_github_changed_paths(rows, expected_row_count=2)
    with pytest.raises(ValueError, match="previous path"):
        project_github_changed_paths(
            [_file_row("new.py", status="renamed")], expected_row_count=1
        )
    with pytest.raises(ValueError, match="previous path"):
        project_github_changed_paths(
            [_file_row("new.py", status="renamed", previous_filename="new.py")],
            expected_row_count=1,
        )
    with pytest.raises(ValueError, match="duplicate"):
        project_github_changed_paths(
            [_file_row("a.py"), _file_row("a.py")], expected_row_count=2
        )
    with pytest.raises(ValueError, match="filename"):
        project_github_changed_paths(
            [SimpleNamespace()], expected_row_count=1
        )


def test_read_branch_projects_rename_sources_from_github_rows():
    repo = FakeRepo()
    repo.pull.get_files = lambda: [
        _file_row("new.py", status="renamed", previous_filename="old.py"),
        _file_row("kept.py", status="modified"),
    ]
    repo.pull.changed_files = 2
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(repo),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.changed_paths == ("kept.py", "new.py", "old.py")


def test_read_branch_fails_closed_on_incomplete_github_file_list():
    repo = FakeRepo()
    repo.pull.get_files = lambda: [_file_row("kept.py", status="modified")]
    repo.pull.changed_files = 2
    backing = GitHubPullRequestBranchRefreshBackingProvider(
        github_client=FakeGithub(repo),
        request=request(),
        validation_executor=FakeValidationExecutor(),
    )
    branch = backing.read_branch("Blummer92/agent-os", 1363)
    assert branch.branch_state == "unknown" and branch.changed_paths == ()


def test_lineage_integrity_accepts_rename_when_projection_includes_both_paths(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    base = _commit_file(repo, "old_name.py", "old\n", "base")
    _git(repo, "switch", "-qc", "feature", base)
    _git(repo, "mv", "old_name.py", "new_name.py")
    _git(repo, "commit", "-qm", "rename file")
    head = _git_out(repo, "rev-parse", "HEAD")
    # Git itself reports both paths with --no-renames, as in PR #4189.
    assert sorted(_git_out(repo, "diff", "--name-only", "--no-renames", base, head).splitlines()) == [
        "new_name.py",
        "old_name.py",
    ]
    rows = [_file_row("new_name.py", status="renamed", previous_filename="old_name.py")]
    projected = project_github_changed_paths(rows, expected_row_count=1)
    assert projected == ("new_name.py", "old_name.py")
    subject = _local_integrity_provider(repo)
    assert subject._lineage_integrity_blocker(
        merge_base_sha=base, expected_head_sha=head, admitted_paths=projected
    ) is None
    # The guard is not weakened: the raw new-path-only scope still mismatches.
    assert subject._lineage_integrity_blocker(
        merge_base_sha=base, expected_head_sha=head, admitted_paths=("new_name.py",)
    ) == "lineage-integrity.admitted-scope-mismatch"
def test_lineage_integrity_copy_agrees_with_git_no_renames(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Agent OS Test")
    _git(repo, "config", "user.email", "agent-os-test@example.invalid")
    base = _commit_file(repo, "old_name.py", "old\n", "base")
    _git(repo, "switch", "-qc", "feature", base)
    head = _commit_file(repo, "new_name.py", "old\n", "copy file")

    git_paths = tuple(sorted(_git_out(
        repo, "diff", "--name-only", "--no-renames", base, head
    ).splitlines()))
    assert git_paths == ("new_name.py",)
    projected = project_github_changed_paths(
        [_file_row("new_name.py", status="copied", previous_filename="old_name.py")],
        expected_row_count=1,
    )
    assert projected == git_paths

    subject = _local_integrity_provider(repo)
    assert subject._lineage_integrity_blocker(
        merge_base_sha=base, expected_head_sha=head, admitted_paths=projected
    ) is None
    assert subject._lineage_integrity_blocker(
        merge_base_sha=base, expected_head_sha=head,
        admitted_paths=("new_name.py", "old_name.py"),
    ) == "lineage-integrity.admitted-scope-mismatch"

