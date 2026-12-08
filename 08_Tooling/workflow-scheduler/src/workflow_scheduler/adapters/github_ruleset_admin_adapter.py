"""Finite GitHub ruleset administration adapter for GH-ADMIN1 (#1893).

This is intentionally not a generic GitHub administration client.  It exposes
one operation for one repository/ruleset/consumer combination and reuses the
repository's existing GITHUB_TOKEN/GH_TOKEN credential convention.  Possessing
that credential does not grant protected-setting authorization; the caller must
still supply the separately-authorized #1883 request identity.

The live mutation shape is fixed: one GET of Protect main, at most one PUT that
preserves the observed ruleset and appends the canonical aggregate-validation
required-status-check rule, then one immediate GET read-back.  There is no
caller-supplied URL, HTTP method, arbitrary rule payload, retry, or fallback.

Transport mechanics (client construction, request execution, credential
discovery) are owned by the canonical Agent OS GitHub gateway
(scripts.agent_os_github_issue_provider).  This adapter keeps only its domain
policy: the fixed operation shape, prestate/currentness binding, and
terminal-failure contract.  Tests may inject the historical callable seam;
production uses the shared canonical request boundary.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from scripts.agent_os_github_issue_provider.auth import build_token_client
from scripts.agent_os_github_issue_provider.request import (
    GitHubRequestError,
    request_json,
)
from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.models import Task

GITHUB_API_BASE = "https://api.github.com"
REPOSITORY = "Blummer92/agent-os"
RULESET_ID = 19123362
RULESET_NAME = "Protect main"
AUTHORIZATION_ISSUE = 1883
REQUIRED_CONTEXT = "agent-os/authoritative-aggregate"
REQUIRED_INTEGRATION_ID = 15368
_API_VERSION = "2026-03-10"
ACTIVATE_MAIN_PROTECTION = "activate_main_protection_19123362"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GIT_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class MainProtectionActivation:
    """Exact target is fixed by the adapter, never selected by the request."""

    decision_id: str
    prestate_sha256: str
    main_sha: str
    candidate_pr: int
    candidate_sha: str


@dataclass(frozen=True)
class ProtectedMainActivationRuntime:
    """Composition ports owned by the protected GitHub Service Agent.

    Grant verification authenticates the currently admitted exact owner
    decision, not a task field or the Notion grant. The exclusive change window
    must exclude out-of-band ruleset edits and fence the bound main ref,
    candidate head and aggregate evidence until readback, not just serialize
    this process. GitHub's update contract offers no documented atomic
    precondition for these observations. claim_once is a durable no-retry
    reservation, including after an indeterminate API response.
    """

    grant_is_current: Callable[[MainProtectionActivation], bool]
    aggregate_is_verified: Callable[[MainProtectionActivation, str, int], bool]
    exclusive_change_window: Callable[[], AbstractContextManager[None]]
    claim_once: Callable[[MainProtectionActivation], bool]



class GitHubRulesetAdminAdapterError(RuntimeError):
    """Controlled terminal failure; mutation failures are never retryable."""


JsonGet = Callable[[str, Dict[str, str], float], Any]
JsonPut = Callable[[str, Dict[str, str], Dict[str, Any], float], Any]


def _translate_request_error(error: GitHubRequestError) -> GitHubRulesetAdminAdapterError:
    """Map the canonical transport failure onto the adapter's terminal contract.

    Mutation failures are never retryable: every transport failure is a
    controlled terminal failure, exactly as the bespoke urllib layer produced.
    """
    kind = error.kind
    if kind == "http-error" and error.status is not None:
        return GitHubRulesetAdminAdapterError(f"GitHub API returned HTTP {error.status}")
    if kind == "rate-limited":
        return GitHubRulesetAdminAdapterError("GitHub API rate-limited the request")
    if kind == "transport-unavailable":
        return GitHubRulesetAdminAdapterError("GitHub API transport failed")
    return GitHubRulesetAdminAdapterError("GitHub API returned an invalid response")


def mutation_prestate_sha256(payload: object) -> str:
    """Digest only fields the mutation must preserve/currentness-bind."""
    if not isinstance(payload, dict):
        raise GitHubRulesetAdminAdapterError("ruleset response must be an object")
    material = {
        "id": payload.get("id"),
        "name": payload.get("name"),
        "target": payload.get("target"),
        "enforcement": payload.get("enforcement"),
        "conditions": payload.get("conditions"),
        "rules": payload.get("rules"),
        "bypass_actors": payload.get("bypass_actors"),
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def required_status_rule() -> Dict[str, Any]:
    return {
        "type": "required_status_checks",
        "parameters": {
            "required_status_checks": [
                {"context": REQUIRED_CONTEXT, "integration_id": REQUIRED_INTEGRATION_ID}
            ],
            "strict_required_status_checks_policy": True,
            "do_not_enforce_on_create": False,
        },
    }


class GitHubRulesetAdminAdapter(TaskAdapter):
    """Fixed required-check and guarded enforcement operations for Protect main."""

    def __init__(
        self,
        token: Optional[str] = None,
        http_get: Optional[JsonGet] = None,
        http_put: Optional[JsonPut] = None,
        timeout: float = 10.0,
        *,
        activation_runtime: ProtectedMainActivationRuntime | None = None,
    ) -> None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("timeout must be a finite positive number")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        self.token = token if token is not None else (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
        self._explicit_activation_token = type(token) is str and bool(token.strip())
        self._http_get = http_get or self._canonical_get
        self._http_put = http_put or self._canonical_put
        self.timeout = timeout
        self._activation_runtime = activation_runtime

    def _client(self):
        """Build the production client through the canonical Agent OS boundary.

        Mirrors the PR comment/label adapters (#2507/#3331): client
        construction is owned by
        scripts.agent_os_github_issue_provider.auth.build_token_client.
        A missing token fails closed here as a domain adapter error instead of
        issuing an unauthenticated request.
        """
        environment = dict(os.environ)
        if self.token is not None:
            environment["GITHUB_TOKEN"] = self.token
        try:
            return build_token_client(
                environment, user_agent="workflow-scheduler/github-ruleset-admin"
            )
        except RuntimeError as exc:
            raise GitHubRulesetAdminAdapterError(str(exc)) from exc

    def _canonical_path(self, url: str) -> str:
        """Restrict the canonical request to the adapter's fixed endpoint."""
        prefix = GITHUB_API_BASE
        if not url.startswith(prefix):
            raise GitHubRulesetAdminAdapterError("ruleset request left the fixed API base")
        return url[len(prefix):]

    def _canonical_request(
        self, method: str, url: str, headers: Dict[str, str], body: Dict[str, Any] | None
    ) -> Any:
        # max_attempts=1: writes must never be retried blindly, so the domain
        # layer classifies uncertain mutation outcomes itself (via read-back).
        try:
            return request_json(
                self._client(),
                method,
                self._canonical_path(url),
                input_payload=body,
                headers=headers,
                max_attempts=1,
            ).payload
        except GitHubRequestError as exc:
            raise _translate_request_error(exc) from exc

    def _canonical_get(self, url: str, headers: Dict[str, str], timeout: float) -> Any:
        """Default GET seam behind the canonical gateway.

        The timeout parameter is part of the historical injectable-seam
        contract; the canonical request boundary applies its own bounded
        requester defaults.
        """
        return self._canonical_request("GET", url, headers, None)

    def _canonical_put(
        self, url: str, headers: Dict[str, str], body: Dict[str, Any], timeout: float
    ) -> Any:
        """Default PUT seam behind the canonical gateway (single attempt)."""
        return self._canonical_request("PUT", url, headers, body)

    def execute(self, task: Task) -> Dict[str, Any]:
        try:
            payload = task.payload or {}
            if payload.get("action") == ACTIVATE_MAIN_PROTECTION:
                return self._activate_main_protection(payload)
            return self._apply(payload)
        except GitHubRulesetAdminAdapterError as exc:
            return {"status": "failure", "message": str(exc)}

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": _API_VERSION,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    @staticmethod
    def _require_exact(payload: Dict[str, Any], field: str, expected: object) -> None:
        if payload.get(field) != expected:
            raise GitHubRulesetAdminAdapterError(f"{field} must equal the fixed authorized value")

    def _validate_request(self, payload: Dict[str, Any]) -> str:
        self._require_exact(payload, "action", "apply_1883_required_validation_gate")
        self._require_exact(payload, "repository_full_name", REPOSITORY)
        self._require_exact(payload, "ruleset_id", RULESET_ID)
        self._require_exact(payload, "authorization_issue", AUTHORIZATION_ISSUE)
        expected = payload.get("expected_prestate_sha256")
        if type(expected) is not str or len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
            raise GitHubRulesetAdminAdapterError("expected_prestate_sha256 must be 64 lowercase hex characters")
        extra = set(payload) - {
            "action", "repository_full_name", "ruleset_id", "authorization_issue", "expected_prestate_sha256"
        }
        if extra:
            raise GitHubRulesetAdminAdapterError(f"unsupported request fields: {sorted(extra)}")
        return expected

    @staticmethod
    def _validate_prestate(current: Any) -> Dict[str, Any]:
        if not isinstance(current, dict):
            raise GitHubRulesetAdminAdapterError("ruleset response must be an object")
        fixed = {
            "id": RULESET_ID,
            "name": RULESET_NAME,
            "target": "branch",
            "source_type": "Repository",
            "source": REPOSITORY,
            "enforcement": "active",
        }
        for key, expected in fixed.items():
            if current.get(key) != expected:
                raise GitHubRulesetAdminAdapterError(f"ruleset {key} does not match the fixed target")
        conditions = current.get("conditions")
        rules = current.get("rules")
        bypass = current.get("bypass_actors")
        if not isinstance(conditions, dict) or not isinstance(rules, list) or not isinstance(bypass, list):
            raise GitHubRulesetAdminAdapterError("ruleset preservation fields are malformed")
        required = [rule for rule in rules if isinstance(rule, dict) and rule.get("type") == "required_status_checks"]
        if required:
            if len(required) == 1 and required[0] == required_status_rule():
                return current
            raise GitHubRulesetAdminAdapterError("ruleset already has a conflicting required_status_checks rule")
        return current

    @staticmethod
    def _put_body(current: Dict[str, Any]) -> Dict[str, Any]:
        rules = list(current["rules"])
        rules.append(required_status_rule())
        return {
            "name": current["name"],
            "target": current["target"],
            "enforcement": current["enforcement"],
            "bypass_actors": current["bypass_actors"],
            "conditions": current["conditions"],
            "rules": rules,
        }

    @staticmethod
    def _verify_readback(before: Dict[str, Any], after: Any) -> Dict[str, Any]:
        if not isinstance(after, dict):
            raise GitHubRulesetAdminAdapterError("ruleset read-back must be an object")
        for field in ("id", "name", "target", "source_type", "source", "enforcement", "conditions", "bypass_actors"):
            if after.get(field) != before.get(field):
                raise GitHubRulesetAdminAdapterError(f"ruleset read-back changed preserved field: {field}")
        expected_rules = list(before["rules"])
        if not any(isinstance(rule, dict) and rule.get("type") == "required_status_checks" for rule in expected_rules):
            expected_rules.append(required_status_rule())
        if after.get("rules") != expected_rules:
            raise GitHubRulesetAdminAdapterError("ruleset read-back did not converge to the exact authorized rules")
        return after

    def _apply(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        expected_digest = self._validate_request(payload)
        url = f"{GITHUB_API_BASE}/repos/{REPOSITORY}/rulesets/{RULESET_ID}"
        headers = self._headers()
        current = self._validate_prestate(self._http_get(url, headers, self.timeout))
        observed_digest = mutation_prestate_sha256(current)
        if observed_digest != expected_digest:
            raise GitHubRulesetAdminAdapterError("ruleset pre-state moved; mutation refused")

        already_converged = any(
            isinstance(rule, dict) and rule.get("type") == "required_status_checks"
            for rule in current["rules"]
        )
        mutation_attempted = False
        if not already_converged:
            mutation_attempted = True
            response = self._http_put(url, headers, self._put_body(current), self.timeout)
            if not isinstance(response, dict):
                raise GitHubRulesetAdminAdapterError("ruleset mutation response must be an object")

        readback = self._verify_readback(current, self._http_get(url, headers, self.timeout))
        return {
            "status": "success",
            "message": "Protect main required validation rule converged",
            "output": {
                "repository": REPOSITORY,
                "ruleset_id": RULESET_ID,
                "authorization_issue": AUTHORIZATION_ISSUE,
                "required_context": REQUIRED_CONTEXT,
                "integration_id": REQUIRED_INTEGRATION_ID,
                "prestate_sha256": observed_digest,
                "mutation_attempted": mutation_attempted,
                "readback_sha256": mutation_prestate_sha256(readback),
                "credential_source": "environment-managed",
                "credential_value_exposed": False,
            },
        }

    @staticmethod
    def _activation_request(payload: dict) -> MainProtectionActivation:
        if (set(payload) != {"action", "repository_full_name", "ruleset_id",
                            "decision_id", "expected_prestate_sha256", "expected_main_sha",
                            "candidate_pr", "candidate_sha"}
                or payload["repository_full_name"] != REPOSITORY
                or type(payload["ruleset_id"]) is not int or payload["ruleset_id"] != RULESET_ID
                or type(payload["decision_id"]) is not str
                or re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", payload["decision_id"]) is None
                or type(payload["expected_prestate_sha256"]) is not str
                or _SHA256.fullmatch(payload["expected_prestate_sha256"]) is None
                or type(payload["expected_main_sha"]) is not str
                or _GIT_SHA.fullmatch(payload["expected_main_sha"]) is None
                or type(payload["candidate_pr"]) is not int or not 1 <= payload["candidate_pr"] <= 9_999_999
                or type(payload["candidate_sha"]) is not str
                or _GIT_SHA.fullmatch(payload["candidate_sha"]) is None):
            raise GitHubRulesetAdminAdapterError("activation request is not bound to the fixed target")
        return MainProtectionActivation(
            payload["decision_id"], payload["expected_prestate_sha256"], payload["expected_main_sha"],
            payload["candidate_pr"], payload["candidate_sha"],
        )

    @staticmethod
    def _activation_prestate(raw: Any) -> dict:
        fixed = {
            "id": RULESET_ID, "name": RULESET_NAME, "target": "branch", "source": REPOSITORY,
            "source_type": "Repository",
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "bypass_actors": [],
        }
        if (type(raw) is not dict or any(raw.get(k) != v for k, v in fixed.items())
                or raw.get("enforcement") not in ("active", "disabled")):
            raise GitHubRulesetAdminAdapterError("unexpected ruleset identity, scope, or bypass")
        rules = raw.get("rules")
        if (type(rules) is not list or any(type(rule) is not dict for rule in rules)
                or sorted(str(rule.get("type")) for rule in rules) != [
                    "deletion", "non_fast_forward", "pull_request", "required_status_checks",
                ]):
            raise GitHubRulesetAdminAdapterError("unexpected main protection rules")
        required = next(r for r in rules if r["type"] == "required_status_checks")
        params = required.get("parameters")
        if params != {
            "required_status_checks": [{"context": REQUIRED_CONTEXT, "integration_id": REQUIRED_INTEGRATION_ID}],
            "strict_required_status_checks_policy": False,
            "do_not_enforce_on_create": False,
        }:
            raise GitHubRulesetAdminAdapterError("required authoritative aggregate is not configured")
        return deepcopy(raw)

    def _activate_main_protection(self, payload: dict) -> dict:
        request = self._activation_request(payload)
        runtime = self._activation_runtime
        if runtime is None or not self._explicit_activation_token:
            raise GitHubRulesetAdminAdapterError("protected activation runtime or explicit admin credential unavailable")
        repo_url = f"{GITHUB_API_BASE}/repos/{REPOSITORY}"
        ruleset_url = f"{repo_url}/rulesets/{RULESET_ID}"
        headers = self._headers()
        attempted = False
        response_received = False

        def get(url):
            return self._http_get(url, headers, self.timeout)

        def verify_main():
            repo = get(repo_url)
            branch = get(f"{repo_url}/branches/main")
            if (repo.get("full_name") != REPOSITORY or repo.get("default_branch") != "main"
                    or branch.get("name") != "main" or branch.get("commit", {}).get("sha") != request.main_sha):
                raise GitHubRulesetAdminAdapterError("default branch or approved main head changed")
            return branch

        def require_grant():
            if runtime.grant_is_current(request) is not True:
                raise GitHubRulesetAdminAdapterError("protected activation grant is not current")

        def require_aggregate():
            # The check is for the candidate PR, not the tip of main. Main
            # push validation deliberately cannot publish this PR status.
            candidate = get(f"{repo_url}/pulls/{request.candidate_pr}")
            base, head = candidate.get("base", {}), candidate.get("head", {})
            if (candidate.get("number") != request.candidate_pr or candidate.get("state") != "open"
                    or base.get("ref") != "main" or base.get("sha") != request.main_sha
                    or head.get("sha") != request.candidate_sha
                    or any((ref.get("repo") or {}).get("full_name") != REPOSITORY for ref in (base, head))
                    or runtime.aggregate_is_verified(request, REQUIRED_CONTEXT, REQUIRED_INTEGRATION_ID) is not True):
                raise GitHubRulesetAdminAdapterError("exact-head authoritative aggregate is not verified")

        def verify_effective(expected):
            readback = self._activation_prestate(get(ruleset_url))
            if mutation_prestate_sha256(readback) != mutation_prestate_sha256(expected):
                raise GitHubRulesetAdminAdapterError("activation readback differs from the expected enforcement-only change")
            branch = verify_main()
            effective = get(f"{repo_url}/rules/branches/main")
            if branch.get("protected") is not True or type(effective) is not list:
                raise GitHubRulesetAdminAdapterError("effective main protection is not verified")
            active_rules = [
                {field: rule[field] for field in ("type", "parameters") if field in rule}
                for rule in effective if type(rule) is dict and rule.get("ruleset_id") == RULESET_ID
                and rule.get("ruleset_source") == REPOSITORY and rule.get("ruleset_source_type") == "Repository"
            ]
            canonical = lambda rules: sorted(json.dumps(rule, sort_keys=True) for rule in rules)
            if canonical(active_rules) != canonical(expected["rules"]):
                raise GitHubRulesetAdminAdapterError("rules from the target ruleset are not all effective")
            return readback

        try:
            with runtime.exclusive_change_window():
                require_grant()
                verify_main()
                before = self._activation_prestate(get(ruleset_url))
                prior = {**before, "enforcement": "disabled"}
                if mutation_prestate_sha256(prior) != request.prestate_sha256:
                    raise GitHubRulesetAdminAdapterError("ruleset pre-state moved; activation refused")
                require_aggregate()
                expected = {**before, "enforcement": "active"}
                if before["enforcement"] == "disabled":
                    if runtime.claim_once(request) is not True:
                        raise GitHubRulesetAdminAdapterError("activation is already claimed or unavailable")
                    verify_main()
                    require_aggregate()
                    require_grant()
                    if mutation_prestate_sha256(self._activation_prestate(get(ruleset_url))) != request.prestate_sha256:
                        raise GitHubRulesetAdminAdapterError("ruleset pre-state moved; activation refused")
                    attempted = True
                    try:
                        self._http_put(ruleset_url, headers, {"enforcement": "active"}, self.timeout)
                        response_received = True
                    except Exception:
                        # The provider may have accepted the write. Only GET
                        # reconciliation is allowed after a failed response.
                        pass
                readback = verify_effective(expected)
                require_aggregate()
                require_grant()
                return {
                    "status": "success",
                    "message": "Effective Protect main enforcement verified",
                    "output": {
                        "repository": REPOSITORY, "ruleset_id": RULESET_ID, "main_sha": request.main_sha,
                        "decision_id": request.decision_id, "candidate_pr": request.candidate_pr,
                        "candidate_sha": request.candidate_sha, "required_context": REQUIRED_CONTEXT,
                        "integration_id": REQUIRED_INTEGRATION_ID,
                        "prestate_sha256": request.prestate_sha256,
                        "readback_sha256": mutation_prestate_sha256(readback),
                        "mutation_attempted": attempted, "mutation_success_response_observed": response_received,
                        "effective_protection_verified": True,
                    },
                }
        except Exception as exc:
            if attempted:
                return {"status": "uncertain", "message": "Activation requires read-only reconciliation; do not retry",
                        "output": {"mutation_attempted": True, "mutation_success_response_observed": response_received,
                                   "effective_protection_verified": False}}
            if isinstance(exc, GitHubRulesetAdminAdapterError):
                raise
            raise GitHubRulesetAdminAdapterError("protected activation prerequisite unavailable") from None

    # The protected direct caller owns the uncertain-result contract. Do not
    # register activation on generic Scheduler dispatch or the legacy command.
    ACTIONS = {"apply_1883_required_validation_gate"}
