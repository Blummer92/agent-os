"""Fail-closed enforcement-only operation over a mocked GitHub gateway."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import copy

import pytest

from workflow_scheduler.adapters.github_ruleset_admin_adapter import (
    REPOSITORY,
    RULESET_ID,
    mutation_prestate_sha256,
)
from workflow_scheduler.adapters.github_ruleset_enforcement_adapter import (
    GitHubRulesetEnforcementAdapter,
    VerifiedEnforcementAuthorization,
)
from workflow_scheduler.models import Task, TaskMode, TaskStatus


def prestate():
    return {
        "id": RULESET_ID, "name": "Protect main",
        "source": REPOSITORY, "source_type": "Repository",
        "target": "branch", "enforcement": "disabled",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"}, {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": False,
                "do_not_enforce_on_create": False,
                "required_status_checks": [{
                    "context": "agent-os/authoritative-aggregate",
                    "integration_id": 15368,
                }],
            }},
        ],
    }


def task(current):
    return Task(
        id="ruleset-enforcement",
        workflow_id="protected-admin-19123362",
        type="github-ruleset-enforcement",
        owner="GitHub Service Agent",
        action="activate_protect_main_enforcement",
        idempotency_key="ruleset-enforcement-19123362",
        mode=TaskMode.PRODUCTION,
        production_ready=True,
        status=TaskStatus.RUNNING,
        lease_lock=datetime.now(timezone.utc),
        payload={
            "action": "activate_protect_main_enforcement",
            "repository": REPOSITORY,
            "ruleset_id": RULESET_ID,
            "expected_prestate_sha256": mutation_prestate_sha256(current),
            "authorization_id": "authorized:19123362",
        },
    )


def grant(current):
    return VerifiedEnforcementAuthorization(
        authorization_id="authorized:19123362",
        repository=REPOSITORY,
        ruleset_id=RULESET_ID,
        prestate_sha256=mutation_prestate_sha256(current),
        operation="activate_protect_main_enforcement",
    )


class Transport:
    def __init__(self, state):
        self.current = copy.deepcopy(state)
        self.puts = []
        self.gets = 0
        self.raise_after_put = False

    def get(self, *_):
        self.gets += 1
        return copy.deepcopy(self.current)

    def put(self, _url, _headers, body, _timeout):
        self.puts.append(copy.deepcopy(body))
        self.current.update(copy.deepcopy(body))
        if self.raise_after_put:
            raise OSError("lost mutation reply")
        return copy.deepcopy(self.current)


def adapter(state, transport, *, authorization=None, effective=True):
    bound = grant(state) if authorization is None else authorization
    return GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: bound,
        verify_effective_protection=lambda *_: effective,
        token="fake-test-token",
        http_get=transport.get, http_put=transport.put,
    )


def test_authorized_exact_transition_preserves_all_rules_and_verifies_effective_protection():
    state = prestate()
    transport = Transport(state)
    outcome = adapter(state, transport).execute(task(state))
    assert outcome["status"] == "success"
    assert outcome["output"]["effective_protection_verified"] is True
    assert outcome["output"]["ruleset_readback_verified"] is True
    assert transport.gets == 2 and len(transport.puts) == 1
    assert transport.puts[0]["enforcement"] == "active"
    for field in ("rules", "conditions", "bypass_actors", "name", "target"):
        assert transport.puts[0][field] == state[field]


def test_missing_authorization_is_zero_mutation():
    state = prestate()
    transport = Transport(state)
    outcome = adapter(state, transport, authorization=False).execute(task(state))
    assert outcome["status"] == "failure"
    assert transport.gets == 0 and transport.puts == []


def test_moved_prestate_is_zero_mutation():
    state = prestate()
    transport = Transport(state)
    transport.current["rules"].append({"type": "creation"})
    outcome = adapter(state, transport).execute(task(state))
    assert outcome["status"] == "failure"
    assert len(transport.puts) == 0


def test_effective_protection_failure_is_not_success():
    state = prestate()
    transport = Transport(state)
    outcome = adapter(state, transport, effective=False).execute(task(state))
    assert outcome["status"] == "failure"
    assert "effective" in outcome["message"]


def test_unknown_put_reply_reconciles_exact_readback_without_repeating_put():
    state = prestate()
    transport = Transport(state)
    transport.raise_after_put = True
    outcome = adapter(state, transport).execute(task(state))
    assert outcome["status"] == "success"
    assert len(transport.puts) == 1 and transport.gets == 2


def test_unknown_put_reply_without_convergence_is_failure():
    state = prestate()
    transport = Transport(state)
    transport.raise_after_put = True
    def no_write(*_):
        raise OSError("no mutation observed")
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: grant(state),
        verify_effective_protection=lambda *_: True,
        token="fake-test-token",
        http_get=transport.get, http_put=no_write,
    )
    outcome = a.execute(task(state))
    assert outcome["status"] == "failure"
    assert "readback" in outcome["message"]


@pytest.mark.parametrize("change", [
    {"mode": TaskMode.DRAFT},
    {"production_ready": False},
    {"status": TaskStatus.DRAFT},
    {"lease_lock": None},
    {"owner": "untrusted"},
])
def test_missing_production_claim_prevents_network(change):
    state = prestate()
    calls = []
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: calls.append("authorization") or grant(state),
        verify_effective_protection=lambda *_: calls.append("verification") or True,
        token="fake-test-token",
        http_get=lambda *_: calls.append("get"),
        http_put=lambda *_: calls.append("put"),
    )
    current = task(state)
    current = replace(current, **change)
    outcome = a.execute(current)
    assert outcome["status"] == "failure"
    assert calls == []


def test_bad_rules_or_bypass_are_rejected():
    state = prestate()
    for mutate in (
        lambda x: x.update(bypass_actors=[{"actor_type": "OrganizationRole"}]),
        lambda x: x["rules"][-1]["parameters"].update(required_status_checks=[]),
        lambda x: x["conditions"]["ref_name"].update(include=["refs/heads/other"]),
    ):
        modified = copy.deepcopy(state)
        mutate(modified)
        transport = Transport(modified)
        outcome = adapter(modified, transport).execute(task(modified))
        assert outcome["status"] == "failure"
        assert transport.puts == []
