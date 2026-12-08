"""Separate, non-default protected-main enforcement-only administration action.

The existing GH-ADMIN1 adapter cannot change disabled -> active. This action
requires a trusted host's independently admitted authorization on the exact
ruleset prestate. No issue prose, token possession or task flag grants approval.

Only the enforcement property may change. On an uncertain HTTP response the
adapter never retries and never claims effective protection without GET readback.
This action is intentionally NOT registered in the generic Scheduler CLI.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Any

from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.models import Task, TaskMode, TaskStatus

from .github_ruleset_admin_adapter import (
    GITHUB_API_BASE, REPOSITORY, RULESET_ID, RULESET_NAME,
    REQUIRED_CONTEXT, REQUIRED_INTEGRATION_ID,
    GitHubRulesetAdminAdapter, GitHubRulesetAdminAdapterError,
    mutation_prestate_sha256,
)

_ACTION = "activate_protect_main_enforcement"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class VerifiedEnforcementAuthorization:
    """Evidence from an independent protected administrator admission source.

    Construction is not proof. The injected trusted reader MUST authenticate
    source identity, scope, revocation and currentness before returning this.
    """
    authorization_id: str
    repository: str
    ruleset_id: int
    prestate_sha256: str
    operation: str


class GitHubRulesetEnforcementAdapter(TaskAdapter):
    """One exact ruleset transition, with zero implicit authority or retry."""

    simulation_only = False

    def __init__(
        self,
        *,
        read_authorization: Callable[[str], VerifiedEnforcementAuthorization | None],
        verify_effective_protection: Callable[[str, int], bool],
        token: str | None = None,
        http_get=None,
        http_put=None,
    ):
        if not callable(read_authorization):
            raise TypeError("trusted independent authorization reader required")
        if not callable(verify_effective_protection):
            raise TypeError("independent effective-protection verifier required")
        self._read_authorization = read_authorization
        self._verify_effective_protection = verify_effective_protection
        self._transport = GitHubRulesetAdminAdapter(
            token=token, http_get=http_get, http_put=http_put,
        )

    @staticmethod
    def _require_prestate(value: Any) -> dict:
        if type(value) is not dict:
            raise GitHubRulesetAdminAdapterError("ruleset-prestate-invalid")
        expected = {
            "id": RULESET_ID,
            "name": RULESET_NAME,
            "source": REPOSITORY,
            "source_type": "Repository",
            "target": "branch",
            "enforcement": "disabled",
        }
        if any(value.get(k) != v for k, v in expected.items()):
            raise GitHubRulesetAdminAdapterError("ruleset-not-exact-disabled-target")
        if value.get("bypass_actors") != []:
            raise GitHubRulesetAdminAdapterError("ruleset-has-bypass-actors")
        if value.get("conditions") != {
            "ref_name": {"exclude": [], "include": ["~DEFAULT_BRANCH"]}
        }:
            raise GitHubRulesetAdminAdapterError("ruleset-branch-target-unverified")
        rules = value.get("rules")
        if type(rules) is not list or len(rules) < 1:
            raise GitHubRulesetAdminAdapterError("ruleset-rules-invalid")
        required = [
            rule for rule in rules
            if type(rule) is dict and rule.get("type") == "required_status_checks"
        ]
        rule_types = [rule.get("type") for rule in rules if type(rule) is dict]
        if (len(rule_types) != len(rules)
                or len(set(rule_types)) != len(rule_types)
                or set(rule_types) != {
                    "deletion", "non_fast_forward", "pull_request", "required_status_checks"
                }):
            raise GitHubRulesetAdminAdapterError("ruleset-protection-rules-unverified")
        if len(required) != 1:
            raise GitHubRulesetAdminAdapterError("ruleset-required-check-unverified")
        params = required[0].get("parameters")
        if type(params) is not dict or params.get("required_status_checks") != [
            {"context": REQUIRED_CONTEXT, "integration_id": REQUIRED_INTEGRATION_ID}
        ]:
            raise GitHubRulesetAdminAdapterError("ruleset-required-check-unverified")
        return value

    @staticmethod
    def _request(task: Task) -> tuple[str, str]:
        if type(task) is not Task or type(task.payload) is not dict:
            raise GitHubRulesetAdminAdapterError("enforcement-request-invalid")
        payload = task.payload
        if set(payload) != {
            "action", "repository", "ruleset_id",
            "expected_prestate_sha256", "authorization_id",
        } or payload.get("action") != _ACTION or payload.get("repository") != REPOSITORY or (
            type(payload.get("ruleset_id")) is not int or payload["ruleset_id"] != RULESET_ID
        ):
            raise GitHubRulesetAdminAdapterError("enforcement-request-invalid")
        digest, authorization_id = payload["expected_prestate_sha256"], payload["authorization_id"]
        if type(digest) is not str or _SHA256.fullmatch(digest) is None:
            raise GitHubRulesetAdminAdapterError("enforcement-digest-invalid")
        if type(authorization_id) is not str or not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,128}", authorization_id
        ):
            raise GitHubRulesetAdminAdapterError("enforcement-authorization-id-invalid")
        if task.action != _ACTION or (
            task.id != "ruleset-enforcement"
            or task.workflow_id != "protected-admin-19123362"
            or task.idempotency_key != "ruleset-enforcement-19123362"
        ):
            raise GitHubRulesetAdminAdapterError("enforcement-task-identity-mismatch")
        if (
            task.mode is not TaskMode.PRODUCTION
            or task.production_ready is not True
            or task.status is not TaskStatus.RUNNING
            or task.lease_lock is None
            or task.owner != "GitHub Service Agent"
        ):
            raise GitHubRulesetAdminAdapterError("enforcement-production-claim-required")
        return digest, authorization_id

    def execute(self, task: Task) -> dict:
        try:
            digest, auth_id = self._request(task)
            try:
                grant = self._read_authorization(auth_id)
            except Exception:
                raise GitHubRulesetAdminAdapterError("enforcement-authorization-unavailable") from None
            if type(grant) is not VerifiedEnforcementAuthorization or (
                grant.authorization_id != auth_id or grant.repository != REPOSITORY
                or grant.ruleset_id != RULESET_ID or grant.prestate_sha256 != digest
                or grant.operation != _ACTION
            ):
                raise GitHubRulesetAdminAdapterError("enforcement-authorization-not-admitted")
            url = f"{GITHUB_API_BASE}/repos/{REPOSITORY}/rulesets/{RULESET_ID}"
            headers = self._transport._headers()
            before = self._require_prestate(
                self._transport._http_get(url, headers, self._transport.timeout)
            )
            if mutation_prestate_sha256(before) != digest:
                raise GitHubRulesetAdminAdapterError("enforcement-prestate-moved")
            # A second admission check is required immediately before the PUT;
            # revocation or scope drift between GET and mutation blocks.
            try:
                renewed = self._read_authorization(auth_id)
            except Exception:
                raise GitHubRulesetAdminAdapterError("enforcement-authorization-unavailable") from None
            if renewed != grant:
                raise GitHubRulesetAdminAdapterError("enforcement-authorization-moved")
            body = {
                "name": before["name"], "target": before["target"],
                "enforcement": "active", "conditions": before["conditions"],
                "rules": before["rules"], "bypass_actors": before["bypass_actors"],
            }
            try:
                self._transport._http_put(url, headers, body, self._transport.timeout)
            except Exception:
                # A lost reply may have followed a successful mutation. Read
                # back, but do not automatically repeat the operation.
                pass
            after = self._transport._http_get(url, headers, self._transport.timeout)
            if type(after) is not dict or any(
                after.get(k) != before.get(k)
                for k in (
                    "id", "name", "target", "source_type", "source",
                    "conditions", "rules", "bypass_actors",
                )
            ) or after.get("enforcement") != "active":
                raise GitHubRulesetAdminAdapterError("enforcement-readback-unconfirmed")
            try:
                effective = self._verify_effective_protection(REPOSITORY, RULESET_ID)
            except Exception:
                effective = False
            if effective is not True:
                raise GitHubRulesetAdminAdapterError("enforcement-effective-protection-unconfirmed")
            return {
                "status": "success",
                "message": "Exact Protect main enforcement and effective protection verified",
                "output": {
                    "ruleset_id": RULESET_ID,
                    "authorization_id": auth_id,
                    "before": digest,
                    "after_enforcement": "active",
                    "ruleset_readback_verified": True,
                    "effective_protection_verified": True,
                },
            }
        except GitHubRulesetAdminAdapterError as exc:
            return {"status": "failure", "message": str(exc)}
