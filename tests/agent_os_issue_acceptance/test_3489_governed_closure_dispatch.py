"""Tests for the #3489 production GitHub closure adapter (corrected revision).

All GitHub I/O goes through a stateful fake transport: no network, no
live repository, no real issue is ever closed by these tests.

The corrected adapter takes ``IssueClosureRequest`` objects from a trusted
host caller. There is no manifest format and no CLI in the production
module (see its trust-boundary note): a caller-authored manifest must never
become an authority source, so these tests build request objects directly
and assert the manifest/CLI surface is gone.
"""

import hashlib

import pytest

from scripts.agent_os_issue_acceptance.closure_admission_actions import (
    ClosureAcceptanceEvidence,
    ClosureWriteUncertain,
    IssueClosureRequest,
)
from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
    GitHubClosureReader,
    GitHubClosureWriter,
    run_closure_dispatch,
)
from scripts.agent_os_issue_acceptance.lifecycle_mutation_authorization import (
    LifecycleOwnerDecision,
)
from scripts.agent_os_github_issue_provider.revision import issue_source_revision

REPO = "Blummer92/agent-os"
EMPTY_BODY_DIGEST = hashlib.sha256(b"").hexdigest()


def body_digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def satisfaction(issue: int, *, complete: bool, digest: str = EMPTY_BODY_DIGEST):
    if complete:
        criteria = [
            {
                "index": 1,
                "identity": "criterion-1",
                "disposition": "satisfied",
                "reason_code": "ok",
                "evidence": ["evidence-1"],
            }
        ]
        status = "complete"
    else:
        criteria = [
            {
                "index": 1,
                "identity": "criterion-1",
                "disposition": "unsatisfied",
                "reason_code": "not-done",
                "evidence": ["evidence-1"],
            }
        ]
        status = "incomplete"
    return {
        "repository": REPO,
        "issue_number": issue,
        "issue_body_digest": digest,
        "status": status,
        "criteria": criteria,
    }


def request_obj(issue: int, **overrides):
    """Build a trusted-caller request object (not a manifest dict).

    Keyword overrides mirror the old manifest fields so the negative cases
    stay readable: repository, authorizer_id, decision_id,
    decision_recorded, evaluator_id, evidence_id, verdict,
    acceptance_issue_number, acceptance_validated_head_sha, satisfaction.
    """
    data = {
        "repository": REPO,
        "authorizer_id": "repository-owner",
        "decision_id": f"owner-decision-{issue}",
        "decision_recorded": True,
        "evaluator_id": "independent-qa",
        "evidence_id": f"qa-evidence-{issue}",
        "verdict": "pass",
        "acceptance_issue_number": None,
        "acceptance_validated_head_sha": None,
        "satisfaction": None,
    }
    data.update(overrides)
    # A satisfaction mapping naming another issue is rejected by the
    # request constructor itself; tests pass the issue explicitly.
    return IssueClosureRequest(
        decision=LifecycleOwnerDecision(
            repository=data["repository"],
            issue_number=issue,
            pull_request_number=data.get("pull_request_number"),
            requested_mutations=("close-issue",),
            authorizer_id=data["authorizer_id"],
            decision_id=data["decision_id"],
            decision_recorded=data["decision_recorded"],
        ),
        acceptance=ClosureAcceptanceEvidence(
            verdict=data["verdict"],
            evidence_id=data["evidence_id"],
            evaluator_id=data["evaluator_id"],
            issue_number=data["acceptance_issue_number"],
            validated_head_sha=data["acceptance_validated_head_sha"],
        ),
        satisfaction=data["satisfaction"],
    )


class FakeGitHub:
    """Stateful fake GitHub API: GET reads, PATCH closes, DELETE labels,
    POST comments, and GET comments for requirement 3 reconciliation."""

    def __init__(self):
        self.issues: dict[int, dict] = {}
        self.comments: dict[int, list[str]] = {}
        self.patch_calls: list[tuple[str, str, dict]] = []
        self.delete_calls: list[tuple[str, str]] = []
        self.post_calls: list[tuple[str, str, dict]] = []
        self.get_counts: dict[int, int] = {}
        self.patch_behavior: dict[int, object] = {}
        self.get_fail_from: dict[int, int] = {}
        self.drift_on_first_read: set[int] = set()
        self.delete_behavior: dict[int, object] = {}
        self.post_behavior: dict[int, object] = {}

    def add(self, issue: int, **kw):
        data = {
            "state": "open",
            "body": "",
            "labels": [],
            "state_reason": None,
            "pr": False,
            "wrong_number": False,
        }
        data.update(kw)
        self.issues[issue] = data

    def _payload(self, issue: int) -> dict:
        data = self.issues[issue]
        payload: dict = {
            "number": issue + 1000 if data["wrong_number"] else issue,
            "title": f"Issue {issue}",
            "state": data["state"],
            "body": data["body"],
            "html_url": f"https://github.com/{REPO}/issues/{issue}",
            "created_at": "2026-10-01T00:00:00Z",
            "updated_at": "2026-10-26T00:00:00Z",
            "closed_at": (
                "2026-10-26T18:00:00Z" if data["state"] == "closed" else None
            ),
            "labels": [{"name": label} for label in data["labels"]],
            "repository_url": f"https://api.github.com/repos/{REPO}",
            "state_reason": data["state_reason"],
        }
        if data["pr"]:
            payload["pull_request"] = {"url": "https://api.github.com/repos/x/y/pulls/1"}
        return payload

    def __call__(self, method, path, body):
        parts = path.strip("/").split("/")
        if "comments" in parts:
            issue = int(parts[parts.index("comments") - 1])
            if method == "GET":
                return 200, [{"body": c} for c in self.comments.get(issue, [])]
            if method == "POST":
                self.post_calls.append((method, path, body))
                behavior = self.post_behavior.get(issue)
                if behavior == "timeout":
                    raise TimeoutError("connection timed out")
                if type(behavior) is int:
                    return behavior, {}
                self.comments.setdefault(issue, []).append(body["body"])
                return 201, {"body": body["body"]}
            raise AssertionError(f"unexpected method {method} for comments")
        if "labels" in parts:
            issue = int(parts[parts.index("labels") - 1])
            label = parts[-1]
            if method == "DELETE":
                self.delete_calls.append((method, path))
                behavior = self.delete_behavior.get(issue)
                if behavior == "timeout":
                    raise TimeoutError("connection timed out")
                if type(behavior) is int:
                    return behavior, {}
                if issue in self.issues and label in self.issues[issue]["labels"]:
                    self.issues[issue]["labels"].remove(label)
                return 200, [{"name": l} for l in self.issues.get(issue, {}).get("labels", [])]
            raise AssertionError(f"unexpected method {method} for labels")
        issue = int(parts[-1])
        if method == "GET":
            count = self.get_counts.get(issue, 0) + 1
            self.get_counts[issue] = count
            if issue in self.get_fail_from and count >= self.get_fail_from[issue]:
                return 503, {}
            if issue not in self.issues:
                return 404, {}
            payload = self._payload(issue)
            if issue in self.drift_on_first_read and count == 1:
                # Body changes between the initial readback and the fresh
                # pre-dispatch read, so the verification gate must fail.
                self.issues[issue]["body"] = "edited after evaluation"
            return 200, payload
        if method == "PATCH":
            self.patch_calls.append((method, path, body))
            if issue not in self.issues:
                return 404, {}
            behavior = self.patch_behavior.get(issue)
            if behavior == "timeout":
                raise TimeoutError("connection timed out")
            if behavior == "connection":
                raise ConnectionError("connection reset")
            if behavior == "uncertain-applied":
                self.issues[issue]["state"] = "closed"
                self.issues[issue]["state_reason"] = "completed"
                raise TimeoutError("response lost after write")
            if behavior == "ambiguous":
                return 200, self._payload(issue)
            if type(behavior) is int:
                return behavior, {}
            self.issues[issue]["state"] = "closed"
            self.issues[issue]["state_reason"] = "completed"
            return 200, self._payload(issue)
        raise AssertionError(f"unexpected method {method}")


def dispatch(fake, *requests):
    return run_closure_dispatch(tuple(requests), fake)


def test_fully_satisfied_issue_closes_verified_with_exact_payload():
    fake = FakeGitHub()
    fake.add(100)
    outcomes = dispatch(
        fake, request_obj(100, satisfaction=satisfaction(100, complete=True))
    )
    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome["issue_number"] == 100
    assert outcome["status"] == "closed-verified"
    assert outcome["readback_verified"] is True
    assert outcome["receipt_id"] is not None
    assert len(fake.patch_calls) == 1
    method, path, body = fake.patch_calls[0]
    assert method == "PATCH"
    assert path == "/repos/Blummer92/agent-os/issues/100"
    assert body == {"state": "closed", "state_reason": "completed"}
    assert fake.issues[100]["state"] == "closed"
    assert fake.issues[100]["state_reason"] == "completed"


def test_incomplete_satisfaction_blocks_without_write():
    fake = FakeGitHub()
    fake.add(101)
    outcomes = dispatch(
        fake, request_obj(101, satisfaction=satisfaction(101, complete=False))
    )
    assert outcomes[0]["status"] == "blocked"
    assert "closure.satisfaction-incomplete" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_unrecorded_decision_blocks_without_write():
    fake = FakeGitHub()
    fake.add(102)
    outcomes = dispatch(fake, request_obj(102, decision_recorded=False))
    assert outcomes[0]["status"] == "blocked"
    assert "closure.authorization-not-recorded" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_wrong_repository_blocks_without_write():
    fake = FakeGitHub()
    fake.add(103)
    outcomes = dispatch(
        fake, request_obj(103, repository="Other/repo")
    )
    assert outcomes[0]["status"] == "blocked"
    assert fake.patch_calls == []


def test_wrong_issue_number_in_payload_blocks_without_write():
    fake = FakeGitHub()
    fake.add(104, wrong_number=True)
    outcomes = dispatch(fake, request_obj(104))
    assert outcomes[0]["status"] == "blocked"
    assert fake.patch_calls == []


def test_self_acceptance_blocks_without_write():
    fake = FakeGitHub()
    fake.add(105)
    outcomes = dispatch(fake, request_obj(105, evaluator_id="repository-owner"))
    assert outcomes[0]["status"] == "blocked"
    assert "closure.acceptance-not-independent" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_failed_acceptance_blocks_without_write():
    fake = FakeGitHub()
    fake.add(106)
    outcomes = dispatch(fake, request_obj(106, verdict="fail"))
    assert outcomes[0]["status"] == "blocked"
    assert "closure.acceptance-not-passed" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_acceptance_issue_mismatch_blocks_without_write():
    fake = FakeGitHub()
    fake.add(107)
    outcomes = dispatch(
        fake, request_obj(107, acceptance_issue_number=999)
    )
    assert outcomes[0]["status"] == "blocked"
    assert "closure.acceptance-issue-mismatch" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_acceptance_head_mismatch_blocks_without_write():
    # The issue-only reader carries no PR head, so a head-bound QA record
    # fails closed by the canonical ADV-2 rule instead of being honoured
    # against a caller-supplied head.
    fake = FakeGitHub()
    fake.add(108)
    outcomes = dispatch(
        fake,
        request_obj(108, acceptance_validated_head_sha="f" * 40),
    )
    assert outcomes[0]["status"] == "blocked"
    assert "closure.acceptance-head-unverifiable" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_pull_request_payload_blocks_without_write():
    fake = FakeGitHub()
    fake.add(109, pr=True)
    outcomes = dispatch(fake, request_obj(109))
    assert outcomes[0]["status"] == "blocked"
    assert fake.patch_calls == []


def test_revision_change_between_reads_blocks_without_write():
    fake = FakeGitHub()
    fake.add(110)
    fake.drift_on_first_read.add(110)
    outcomes = dispatch(fake, request_obj(110))
    assert outcomes[0]["status"] == "blocked"
    assert fake.patch_calls == []


def test_already_closed_completed_is_already_closed_without_write():
    fake = FakeGitHub()
    fake.add(111, state="closed", state_reason="completed")
    outcomes = dispatch(fake, request_obj(111))
    assert outcomes[0]["status"] == "already-closed"
    assert outcomes[0]["readback_verified"] is True
    assert fake.patch_calls == []


def test_already_closed_wrong_reason_is_not_verified():
    fake = FakeGitHub()
    fake.add(112, state="closed", state_reason="not_planned")
    outcomes = dispatch(fake, request_obj(112))
    assert outcomes[0]["readback_verified"] is False
    assert fake.patch_calls == []


def test_already_closed_stale_ready_is_flagged_not_edited():
    # #3489 req 3, label leg: the batch flags stale Ready on a closed issue
    # and never edits labels through the close writer.
    fake = FakeGitHub()
    fake.add(152, state="closed", state_reason="completed", labels=["status:ready"])
    outcomes = dispatch(fake, request_obj(152))
    # The batch's already-closed short-circuit reports "already-closed"
    # (the raw classifier's "closed-verified-label-reconciliation-required"
    # is the underlying classification); the stale-ready reason must survive
    # in the outcome, and no label edit may occur.
    assert outcomes[0]["status"] == "already-closed"
    assert outcomes[0]["readback_verified"] is True
    assert "closure.stale-ready-label-present" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_uncertain_write_applied_reconciles_via_readback():
    fake = FakeGitHub()
    fake.add(113)
    fake.patch_behavior[113] = "uncertain-applied"
    outcomes = dispatch(fake, request_obj(113))
    assert outcomes[0]["status"] == "closed-verified-after-uncertain-write"
    assert outcomes[0]["readback_verified"] is True
    assert len(fake.patch_calls) == 1


def test_uncertain_write_not_applied_is_not_closed():
    fake = FakeGitHub()
    fake.add(114)
    fake.patch_behavior[114] = "timeout"
    outcomes = dispatch(fake, request_obj(114))
    assert outcomes[0]["status"] == "uncertain-write-not-closed"
    assert outcomes[0]["readback_verified"] is False


def test_ambiguous_write_response_is_uncertain_not_success():
    fake = FakeGitHub()
    fake.add(115)
    fake.patch_behavior[115] = "ambiguous"
    outcomes = dispatch(fake, request_obj(115))
    assert outcomes[0]["status"] == "uncertain-write-not-closed"
    assert outcomes[0]["readback_verified"] is False


def test_write_readback_failure_is_readback_unavailable():
    fake = FakeGitHub()
    fake.add(116)
    # Initial readback + fresh snapshot succeed; the post-write read fails.
    fake.get_fail_from[116] = 3
    outcomes = dispatch(fake, request_obj(116))
    assert outcomes[0]["status"] == "readback-unavailable"
    assert len(fake.patch_calls) == 1


def test_forbidden_write_status_is_write_failed():
    fake = FakeGitHub()
    fake.add(117)
    fake.patch_behavior[117] = 403
    outcomes = dispatch(fake, request_obj(117))
    assert outcomes[0]["status"] == "write-failed"
    assert outcomes[0]["reason_codes"] == ["closure.write-failed:RuntimeError"]


def test_duplicate_delivery_second_run_is_already_closed():
    fake = FakeGitHub()
    fake.add(118)
    first = dispatch(fake, request_obj(118))
    assert first[0]["status"] == "closed-verified"
    second = dispatch(fake, request_obj(118))
    assert second[0]["status"] == "already-closed"
    assert len(fake.patch_calls) == 1


def test_batch_continues_past_blocked_item():
    fake = FakeGitHub()
    fake.add(119)
    fake.add(120)
    fake.add(121)
    outcomes = dispatch(
        fake,
        request_obj(119),
        request_obj(120, satisfaction=satisfaction(120, complete=False)),
        request_obj(121),
    )
    assert [o["status"] for o in outcomes] == [
        "closed-verified",
        "blocked",
        "closed-verified",
    ]
    assert len(fake.patch_calls) == 2


def test_protected_issue_3292_blocks_without_write():
    fake = FakeGitHub()
    fake.add(3292)
    outcomes = dispatch(fake, request_obj(3292))
    assert outcomes[0]["status"] == "blocked"
    assert "closure.protected-target" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_malformed_label_blocks_without_silent_drop():
    fake = FakeGitHub()
    fake.add(122, labels=["Bad Label!"])
    outcomes = dispatch(fake, request_obj(122))
    assert outcomes[0]["status"] == "blocked"
    assert fake.patch_calls == []


def test_no_manifest_or_cli_surface_exists():
    """The deleted authority surface must stay deleted."""
    from scripts.agent_os_issue_acceptance import github_closure_dispatch as module

    assert not hasattr(module, "load_closure_manifest")
    assert not hasattr(module, "main")
    assert not hasattr(module, "_load_merge_observation")
    assert not hasattr(module, "_dry_run_outcomes")
    fake = FakeGitHub()
    fake.add(130)
    with pytest.raises(TypeError):
        run_closure_dispatch({"requests": [request_obj(130)]}, fake)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        run_closure_dispatch([request_obj(130)], fake)  # type: ignore[arg-type]
    assert fake.patch_calls == []


def test_reader_uses_canonical_issue_revision():
    fake = FakeGitHub()
    fake.add(160, body="hello")
    reader = GitHubClosureReader(fake)
    snapshot = reader.read_issue_snapshot(REPO, 160)
    expected = issue_source_revision(fake._payload(160))
    assert snapshot.observed_revision == expected
    assert snapshot.observed_revision.startswith("github-issue-v1:")
    # A title change moves the canonical revision (the deleted adapter-local
    # scheme omitted title and timestamps).
    payload = fake._payload(160)
    payload["title"] = "Different title"
    assert issue_source_revision(payload) != expected


def test_reader_snapshot_is_issue_only_and_review_unknown():
    fake = FakeGitHub()
    fake.add(161)
    snapshot = GitHubClosureReader(fake).read_issue_snapshot(REPO, 161)
    assert snapshot.pull_request_number is None
    assert snapshot.source_head is None
    assert snapshot.base_head is None
    assert snapshot.pr_state == "none"
    assert snapshot.merged is False
    # An issue-only read must not claim a clear review state.
    assert snapshot.review_state == "unknown"


def test_writer_transport_mapping():
    fake = FakeGitHub()
    fake.add(150)
    writer = GitHubClosureWriter(fake)
    fake.patch_behavior[150] = 503
    with pytest.raises(ClosureWriteUncertain):
        writer.close_issue(REPO, 150, state_reason="completed")
    fake.patch_behavior[150] = "timeout"
    with pytest.raises(ClosureWriteUncertain):
        writer.close_issue(REPO, 150, state_reason="completed")
    fake.patch_behavior[150] = 403
    with pytest.raises(RuntimeError, match="403"):
        writer.close_issue(REPO, 150, state_reason="completed")
    with pytest.raises(ValueError):
        writer.close_issue(REPO, 150, state_reason="not_planned")


def test_reader_rejects_pull_request_payload_directly():
    fake = FakeGitHub()
    fake.add(151, pr=True)
    reader = GitHubClosureReader(fake)
    with pytest.raises(ValueError):
        reader.read_issue_readback(REPO, 151)


def test_canonical_github_transport_reuses_shared_client_and_request(monkeypatch):
    """No private HTTP stack: one canonical request with no write retry."""
    from scripts.agent_os_issue_acceptance import github_closure_dispatch as module

    seen = []

    def fake_client(environment, *, user_agent):
        seen.append(("client", dict(environment), user_agent))
        return object()

    def fake_request(client, method, path, **kwargs):
        seen.append(("request", method, path, kwargs))
        return type("Result", (), {"payload": {"state": "closed"}})()

    monkeypatch.setattr(module, "build_token_client", fake_client)
    monkeypatch.setattr(module, "request_json", fake_request)
    request = module.github_api_transport("example-token")
    status, payload = request(
        "PATCH",
        "/repos/Blummer92/agent-os/issues/200",
        {"state": "closed", "state_reason": "completed"},
    )
    assert (status, payload) == (200, {"state": "closed"})
    assert seen[0] == (
        "client",
        {"GITHUB_TOKEN": "example-token"},
        "agent-os-closure-dispatch",
    )
    assert seen[1][1:3] == (
        "PATCH",
        "/repos/Blummer92/agent-os/issues/200",
    )
    assert seen[1][3]["max_attempts"] == 1
    assert seen[1][3]["input_payload"] == {
        "state": "closed",
        "state_reason": "completed",
    }


def test_canonical_github_transport_preserves_error_classification(monkeypatch):
    from scripts.agent_os_issue_acceptance import github_closure_dispatch as module
    from scripts.agent_os_github_issue_provider.request import (
        GitHubRequestAttempt,
        GitHubRequestError,
    )

    monkeypatch.setattr(module, "build_token_client", lambda *args, **kwargs: object())
    request = module.github_api_transport("example-token")

    def fail(kind, status):
        def perform(*args, **kwargs):
            raise GitHubRequestError(
                kind,
                status=status,
                attempts=(GitHubRequestAttempt(1, kind),),
            )
        monkeypatch.setattr(module, "request_json", perform)

    fail("http-error", 403)
    assert request("GET", "/repos/Blummer92/agent-os/issues/200", None) == (403, {})
    fail("http-error", 503)
    with pytest.raises(ClosureWriteUncertain):
        GitHubClosureWriter(request).close_issue(
            REPO, 200, state_reason="completed"
        )
    fail("transport-unavailable", None)
    with pytest.raises(ClosureWriteUncertain):
        GitHubClosureWriter(request).close_issue(
            REPO, 200, state_reason="completed"
        )
    fail("internal-error", None)
    with pytest.raises(RuntimeError, match="github-transport-failed:internal-error"):
        request("GET", "/repos/Blummer92/agent-os/issues/200", None)


def merge_observation(issue=200):
    from scripts.agent_os_issue_acceptance.merge_authorization import (
        MERGE_EXECUTION_OBSERVATION_SCHEMA_VERSION,
        MergeExecutionObservation,
    )
    return MergeExecutionObservation(
        schema_version=MERGE_EXECUTION_OBSERVATION_SCHEMA_VERSION,
        observation_id="",
        authorization_id="merge-authorization:" + "a" * 64,
        authorization_revision="merge-authorization-revision:" + "b" * 64,
        repository=REPO,
        pull_request_number=500,
        observed_head_sha="c" * 40,
        observed_base_identity="d" * 40,
        observed_merge_method="squash",
        observed_merge_commit_sha="e" * 40,
        observed_actor_id="repository-owner",
        observed_at="2026-10-26T18:00:00Z",
        audit_location="https://github.com/Blummer92/agent-os/pull/500",
        linked_issue_closure_observed=False,
    )


def post_merge_fake(issue=200, *, merged=True, body=None, head=None):
    fake = FakeGitHub()
    fake.add(issue)
    observation = merge_observation(issue)
    original = fake.__call__

    def transport(method, path, payload):
        if method == "GET" and path == f"/repos/{REPO}/pulls/500":
            return 200, {
                "number": 500,
                "state": "closed" if merged else "open",
                "draft": False,
                "merged": merged,
                "merged_at": "2026-10-26T18:00:00Z" if merged else None,
                "merge_commit_sha": "e" * 40,
                "head": {"sha": head or "c" * 40, "repo": {"full_name": REPO}},
                "base": {"ref": "main", "sha": "d" * 40, "repo": {"full_name": REPO}},
                "title": "Closure integration",
                "body": body if body is not None else f"Fixes #{issue}",
            }
        return original(method, path, payload)

    return fake, observation, transport


def post_merge_request_obj(issue, **overrides):
    return request_obj(issue, pull_request_number=500, **overrides)


def test_verified_merge_observation_consumed_by_existing_closure_batch():
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )
    fake, observation, transport = post_merge_fake()
    result = run_post_merge_closure_dispatch(
        observation, (post_merge_request_obj(200),), transport
    )
    assert result[0]["status"] == "closed-verified"
    assert result[0]["merge_observation_id"] == observation.observation_id
    assert result[0]["merge_commit_sha"] == observation.observed_merge_commit_sha
    assert len(fake.patch_calls) == 1


@pytest.mark.parametrize(
    ("merged", "body", "head"),
    [
        (False, None, None),
        (True, "Fixes #201", None),
        (True, "Unlinked pull request", None),
        (True, None, "f" * 40),
        (True, "Fixes #200 and #201", None),
    ],
)
def test_post_merge_refuses_unverified_merge_or_lineage(merged, body, head):
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )
    fake, observation, transport = post_merge_fake(
        merged=merged, body=body, head=head
    )
    with pytest.raises(ValueError, match="merge-observation"):
        run_post_merge_closure_dispatch(
            observation, (post_merge_request_obj(200),), transport
        )
    assert fake.patch_calls == []


def test_verified_merge_does_not_bypass_independent_closure_admission():
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )
    fake, observation, transport = post_merge_fake()
    outcomes = run_post_merge_closure_dispatch(
        observation,
        (post_merge_request_obj(200, decision_recorded=False),),
        transport,
    )
    assert outcomes[0]["status"] == "blocked"
    assert fake.patch_calls == []


def test_nonclosing_declared_linkage_requires_exact_issue():
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )
    fake, observation, transport = post_merge_fake(
        body="Part of #200\n\nNon-closing: #200"
    )
    result = run_post_merge_closure_dispatch(
        observation, (post_merge_request_obj(200),), transport
    )
    assert result[0]["status"] == "closed-verified"
    assert len(fake.patch_calls) == 1


def test_post_merge_observation_rejects_wrong_issue_manifest():
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )
    fake, observation, transport = post_merge_fake()
    with pytest.raises(ValueError, match="merge-observation.pr-linkage-ambiguous"):
        run_post_merge_closure_dispatch(
            observation, (request_obj(201),), transport
        )
    assert fake.patch_calls == []


def test_post_merge_rejects_non_tuple_requests():
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )
    fake, observation, transport = post_merge_fake()
    with pytest.raises(TypeError):
        run_post_merge_closure_dispatch(
            observation, [post_merge_request_obj(200)], transport  # type: ignore[arg-type]
        )
    assert fake.patch_calls == []


# ---------------------------------------------------------------------------
# 2026-10-29 finish campaign (Workstream A): post-merge identity guards
# isolated through run_post_merge_closure_dispatch.
#
# The pre-existing post_merge_fake() PR readback carries NO "merged_by"
# key, so the optional actor check in _verify_post_merge_observation was
# never exercised, and merge-commit-SHA / base-identity / PR-number
# mismatches had no post-merge test at all. Each case below mutates exactly
# one identity binding while every other binding stays valid, and asserts
# both the refusal and zero simulated writes (patch_calls == []).
# ---------------------------------------------------------------------------


def _post_merge_with_pr_overrides(**overrides):
    """Wrap post_merge_fake() so the PR readback differs in one field."""
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )

    fake, observation, transport = post_merge_fake()
    original = transport

    def wrapped(method, path, payload):
        status, raw = original(method, path, payload)
        if method == "GET" and path == f"/repos/{REPO}/pulls/500" and type(raw) is dict:
            raw = dict(raw)
            for key, value in overrides.items():
                if key == "base":
                    raw["base"] = value
                else:
                    raw[key] = value
        return status, raw

    return fake, observation, wrapped, run_post_merge_closure_dispatch


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"merged_by": {"login": "someone-else"}}, "merge-observation.actor-mismatch"),
        ({"merge_commit_sha": "f" * 40}, "merge-observation.pr-not-verified-merged"),
        ({"number": 501}, "merge-observation.pr-not-verified-merged"),
        (
            {"base": {"ref": "release", "repo": {"full_name": REPO}}},
            "merge-observation.pr-identity-mismatch",
        ),
        (
            {"base": {"ref": "main", "repo": {"full_name": "Other/repo"}}},
            "merge-observation.pr-identity-mismatch",
        ),
    ],
)
def test_post_merge_identity_mismatch_refuses_without_write(overrides, error):
    fake, observation, transport, run = _post_merge_with_pr_overrides(**overrides)
    with pytest.raises(ValueError, match=error):
        run(observation, (post_merge_request_obj(200),), transport)
    assert fake.patch_calls == []


def test_post_merge_matching_actor_still_closes_verified():
    fake, observation, transport, run = _post_merge_with_pr_overrides(
        merged_by={"login": "repository-owner"}
    )
    result = run(observation, (post_merge_request_obj(200),), transport)
    assert result[0]["status"] == "closed-verified"
    assert len(fake.patch_calls) == 1


def test_post_merge_decision_repository_mismatch_refuses_without_write():
    fake, observation, transport, run = _post_merge_with_pr_overrides()
    with pytest.raises(ValueError, match="merge-observation.repository-mismatch"):
        run(observation, (post_merge_request_obj(200, repository="Other/repo"),), transport)
    assert fake.patch_calls == []


def test_post_merge_incomplete_satisfaction_blocks_without_write():
    fake, observation, transport, run = _post_merge_with_pr_overrides()
    outcomes = run(
        observation,
        (post_merge_request_obj(200, satisfaction=satisfaction(200, complete=False)),),
        transport,
    )
    assert outcomes[0]["status"] == "blocked"
    assert "closure.satisfaction-incomplete" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


def test_post_merge_failed_qa_blocks_without_write():
    fake, observation, transport, run = _post_merge_with_pr_overrides()
    outcomes = run(
        observation, (post_merge_request_obj(200, verdict="fail"),), transport
    )
    assert outcomes[0]["status"] == "blocked"
    assert "closure.acceptance-not-passed" in outcomes[0]["reason_codes"]
    assert fake.patch_calls == []


# ------------------------------- merged-PR bound snapshot (#4254, ADV-2 kept)
def merged_pr_fake(issue=200, **pull_changes):
    fake = FakeGitHub()
    fake.add(issue)
    original = fake.__call__
    pull = {
        "number": 500, "state": "closed", "merged": True,
        "merge_commit_sha": "e" * 40,
        "head": {"sha": "c" * 40, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "sha": "d" * 40, "repo": {"full_name": REPO}},
        "title": "Closure integration",
        "body": f"Part of #{issue}\n\nNon-closing: #{issue}",
    }
    pull.update(pull_changes)
    reads = []

    def transport(method, path, payload):
        if method == "GET" and path == f"/repos/{REPO}/pulls/500":
            reads.append(path)
            return 200, pull
        return original(method, path, payload)

    return fake, transport, reads


def test_head_bound_qa_closes_only_against_githubs_merged_head():
    fake, transport, reads = merged_pr_fake()
    bound = request_obj(200, acceptance_issue_number=200,
                        acceptance_validated_head_sha="c" * 40)
    # Issue-only reader: ADV-2 still refuses a head-bound record.
    refused = run_closure_dispatch((bound,), transport)
    assert refused[0]["status"] == "blocked" and fake.patch_calls == []
    # A decision that does not name the merged PR is a different target.
    unbound = run_closure_dispatch((bound,), transport, merged_pull_request_number=500)
    assert unbound[0]["status"] == "blocked" and fake.patch_calls == []
    from dataclasses import replace
    pr_bound = replace(bound, decision=replace(bound.decision, pull_request_number=500))
    closed = run_closure_dispatch((pr_bound,), transport, merged_pull_request_number=500)
    assert closed[0]["status"] == "closed-verified"
    assert len(fake.patch_calls) == 1 and len(reads) >= 2  # plan read and fresh pre-write read


def test_post_merge_dispatch_binds_qa_to_exact_observed_merged_head():
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        run_post_merge_closure_dispatch,
    )

    fake, observation, transport = post_merge_fake()
    bound = post_merge_request_obj(
        200, acceptance_issue_number=200, acceptance_validated_head_sha="c" * 40)
    passed = run_post_merge_closure_dispatch(observation, (bound,), transport)
    assert passed[0]["status"] == "closed-verified"
    assert len(fake.patch_calls) == 1

    other, observation, transport = post_merge_fake()
    stale = post_merge_request_obj(
        200, acceptance_issue_number=200, acceptance_validated_head_sha="f" * 40)
    denied = run_post_merge_closure_dispatch(observation, (stale,), transport)
    assert denied[0]["status"] == "blocked"
    assert "closure.acceptance-head-mismatch" in denied[0]["reason_codes"]
    assert other.patch_calls == []


@pytest.mark.parametrize("bad_number", [501, True, "500", None])
def test_requested_merged_pr_must_match_github_response_identity(bad_number):
    fake, transport, _ = merged_pr_fake(number=bad_number)
    with pytest.raises(ValueError, match="merged-pr-snapshot.pr-identity-mismatch"):
        GitHubClosureReader(
            transport, merged_pull_request_number=500).read_issue_snapshot(REPO, 200)
    assert fake.patch_calls == []


def test_merged_head_mismatch_still_blocks_head_bound_qa():
    fake, transport, _ = merged_pr_fake()
    from dataclasses import replace
    stale = request_obj(200, acceptance_issue_number=200,
                        acceptance_validated_head_sha="f" * 40)
    stale = replace(stale, decision=replace(stale.decision, pull_request_number=500))
    outcome = run_closure_dispatch((stale,), transport, merged_pull_request_number=500)
    assert outcome[0]["status"] == "blocked" and fake.patch_calls == []
    assert "closure.acceptance-head-mismatch" in outcome[0]["reason_codes"]


def test_merged_snapshot_carries_github_facts_not_caller_facts():
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        merged_pr_lifecycle_snapshot,
    )
    _, transport, _ = merged_pr_fake()
    issue_only = GitHubClosureReader(transport).read_issue_snapshot(REPO, 200)
    snapshot = GitHubClosureReader(
        transport, merged_pull_request_number=500).read_issue_snapshot(REPO, 200)
    assert (snapshot.pull_request_number, snapshot.source_head, snapshot.base_head) == (
        500, "c" * 40, "d" * 40)
    assert snapshot.merged is True and snapshot.review_state == "unknown"
    assert snapshot.observed_revision == issue_only.observed_revision
    assert merged_pr_lifecycle_snapshot(
        issue_only, transport("GET", f"/repos/{REPO}/pulls/500", None)[1],
        repository=REPO) == snapshot


@pytest.mark.parametrize("change", [
    {"state": "open", "merged": False},
    {"merged": False},
    {"merge_commit_sha": None},
    {"base": {"ref": "release", "sha": "d" * 40, "repo": {"full_name": REPO}}},
    {"base": {"ref": "main", "sha": "d" * 40, "repo": {"full_name": "fork/agent-os"}}},
    {"head": {"sha": "c" * 40, "repo": {"full_name": "fork/agent-os"}}},
    {"head": {"sha": "c" * 40, "repo": None}},
    {"body": "Part of #201\n\nNon-closing: #201"},
    {"body": "Part of #200"},
    {"body": "Fixes #200 and #201"},
    {"body": None},
])
def test_merged_snapshot_refuses_unverified_merge_or_lineage(change):
    fake, transport, _ = merged_pr_fake(**change)
    with pytest.raises(ValueError):
        GitHubClosureReader(transport, merged_pull_request_number=500).read_issue_snapshot(REPO, 200)
    bound = request_obj(200, acceptance_issue_number=200,
                        acceptance_validated_head_sha="c" * 40)
    outcome = run_closure_dispatch((bound,), transport, merged_pull_request_number=500)
    assert outcome[0]["status"] != "closed-verified" and fake.patch_calls == []


@pytest.mark.parametrize("number", [0, -1, "500", True])
def test_merged_binding_requires_positive_pr_number(number):
    with pytest.raises(ValueError):
        GitHubClosureReader(lambda *_: (200, {}), merged_pull_request_number=number)


@pytest.mark.parametrize("field,bad", [
    ("head", None), ("head", "z" * 40), ("head", "A" * 40),
    ("base", None), ("base", "z" * 40), ("base", "short"),
    ("merge_commit_sha", "z" * 40),
])
def test_merged_snapshot_refuses_missing_or_invalid_sha_fields(field, bad):
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import (
        merged_pr_lifecycle_snapshot,
    )
    fake, transport, _ = merged_pr_fake()
    issue_only = GitHubClosureReader(transport).read_issue_snapshot(REPO, 200)
    pull = {
        "number": 500, "state": "closed", "merged": True,
        "merge_commit_sha": "e" * 40,
        "title": "Related #200", "body": "Related #200",
        "head": {"sha": "c" * 40, "repo": {"full_name": REPO}},
        "base": {"sha": "b" * 40, "ref": "main", "repo": {"full_name": REPO}},
    }
    if field in ("head", "base"):
        pull[field]["sha"] = bad
    else:
        pull[field] = bad
    with pytest.raises(ValueError, match="merged-pr-snapshot.pr-not-verified-merged"):
        merged_pr_lifecycle_snapshot(issue_only, pull, repository=REPO)



def _run_head_binding_scenario(scenario, request_overrides=None):
    from scripts.agent_os_issue_acceptance.github_closure_dispatch import run_post_merge_closure_dispatch

    fake, observation, transport = post_merge_fake()
    issue_path = f"/repos/{REPO}/issues/200"
    pr_path = f"/repos/{REPO}/pulls/500"
    seen = []
    pr_reads = 0
    if scenario == "stale-issue":
        fake.drift_on_first_read.add(200)

    def observed_transport(method, path, payload):
        nonlocal pr_reads
        seen.append((method, path))
        status, result = transport(method, path, payload)
        if (method, path) == ("GET", pr_path):
            pr_reads += 1
            if scenario == "missing-head" and pr_reads == 1:
                result = {**result, "head": {}}
            if scenario == "wrong-head" and pr_reads == 1:
                result = {**result, "head": {"sha": "f" * 40}}
            if scenario == "stale-head" and pr_reads == 2:
                result = {**result, "head": {"sha": "f" * 40}}
            if scenario == "stale-linkage" and pr_reads == 2:
                result = {**result, "body": "Part of #201"}
            if scenario == "pr-read-unavailable" and pr_reads == 2:
                return 503, {}
        return status, result

    data = {"acceptance_issue_number": 200,
            "acceptance_validated_head_sha": "c" * 40, **(request_overrides or {})}
    return fake, observation, observed_transport, post_merge_request_obj(200, **data), seen, run_post_merge_closure_dispatch


def test_post_merge_head_bound_acceptance_reverified_before_existing_fake_writer():
    fake, observation, transport, request, seen, run = _run_head_binding_scenario("stable")
    result, = run(observation, (request,), transport)
    issue_path = f"/repos/{REPO}/issues/200"
    pr_path = f"/repos/{REPO}/pulls/500"
    assert result["status"] == "closed-verified"
    assert result["readback_verified"] is True
    assert result["merge_observation_id"] == observation.observation_id
    assert result["receipt_id"]
    # Current-main bound readers may reacquire the merged PR more than twice.
    # Require the exact initial independent reads and absolutely no mutation
    # before the final pre-write gate; extra GETs strengthen currentness.
    assert seen[:4] == [("GET", pr_path), ("GET", issue_path),
                        ("GET", pr_path), ("GET", issue_path)]
    assert seen.count(("GET", pr_path)) >= 2
    assert all(method == "GET" for method, _ in seen[:seen.index(("PATCH", issue_path))])
    assert fake.patch_calls == [("PATCH", issue_path, {"state": "closed", "state_reason": "completed"})]


@pytest.mark.parametrize("scenario", ["missing-head", "wrong-head"])
def test_post_merge_head_binding_requires_initial_canonical_observed_head(scenario):
    fake, observation, transport, request, seen, run = _run_head_binding_scenario(scenario)
    with pytest.raises(ValueError, match="^merge-observation.pr-identity-mismatch$"):
        run(observation, (request,), transport)
    assert seen == [("GET", f"/repos/{REPO}/pulls/500")]
    assert fake.patch_calls == fake.delete_calls == fake.post_calls == []


@pytest.mark.parametrize(("scenario", "overrides", "expected"), [
    ("stale-head", {}, "closure.evidence-unavailable"),
    ("stale-linkage", {}, "closure.evidence-unavailable"),
    ("pr-read-unavailable", {}, "closure.evidence-unavailable"),
    ("stale-issue", {}, "closure.verification-failed-stale-or-drifted"),
    ("wrong-qa-head", {"acceptance_validated_head_sha": "f" * 40}, "closure.acceptance-head-mismatch"),
    ("wrong-qa-issue", {"acceptance_issue_number": 201}, "closure.acceptance-issue-mismatch"),
    ("unrecorded-decision", {"decision_recorded": False}, "closure.authorization-not-recorded"),
    ("failed-qa", {"verdict": "fail"}, "closure.acceptance-not-passed"),
])
def test_post_merge_head_binding_does_not_expand_admission(scenario, overrides, expected):
    fake, observation, transport, request, seen, run = _run_head_binding_scenario(scenario, overrides)
    result, = run(observation, (request,), transport)
    assert result["status"] == "blocked"
    assert result["readback_verified"] is False
    assert expected in result["reason_codes"]
    assert all(method == "GET" for method, _ in seen)
    assert fake.patch_calls == fake.delete_calls == fake.post_calls == []


def test_generic_issue_only_reader_does_not_invent_a_head_for_head_bound_qa():
    fake, _, transport, request, seen, _ = _run_head_binding_scenario("ordinary-issue-only")
    result, = run_closure_dispatch((request,), transport)
    assert result["status"] == "blocked"
    assert result["reason_codes"] == ["closure.acceptance-head-unverifiable"]
    assert seen == [("GET", f"/repos/{REPO}/issues/200")]
    assert fake.patch_calls == fake.delete_calls == fake.post_calls == []


def test_post_merge_unbound_legacy_qa_rechecks_merged_pr_and_closes_once():
    fake, observation, transport, request, seen, run = _run_head_binding_scenario(
        "legacy-unbound", {"acceptance_validated_head_sha": None}
    )
    result, = run(observation, (request,), transport)
    assert result["status"] == "closed-verified"
    assert seen.count(("GET", f"/repos/{REPO}/pulls/500")) >= 2
    assert len(fake.patch_calls) == 1
