"""Source and lane partition qualification for the PR #4435 writer campaign."""
import ast
from pathlib import Path

import pytest

from scripts.quality_ci import scheduler_4435_writers_mutmut as campaign


@pytest.fixture(autouse=True)
def _bound_harness(monkeypatch):
    monkeypatch.setattr(campaign.canonical, "SERVICE", campaign.SERVICE)
    monkeypatch.setattr(campaign.canonical, "PACKAGE", campaign.PACKAGE)


def test_writer_mutation_targets_are_disjoint_and_cover_the_changed_writers():
    expected = {
        "SQLiteRepository.record_coding_worker_guidance_launch",
        "SQLiteRepository.authorize_coding_worker_provider_dispatch",
        "SQLiteRepository.recover_stranded_coding_worker_claim",
        # Reserved claims without a receipt, and the holder proof both share.
        "SQLiteRepository.quarantine_unreceipted_coding_worker_claim",
        "SQLiteRepository._claim_of_terminated_holder",
        "SQLiteRepository._audit_claim_blocked",
        "SQLiteRepository.update_claimed_task",
        "SQLiteRepository._validate_transition_audits",
        "SQLiteRepository.coding_worker_provider_dispatch_authorized",
        "SQLiteRepository.read_unconfirmed_coding_worker_claim",
        "SQLiteRepository.has_unconfirmed_execution_claim",
        "SQLiteRepository.abort_unlaunched_coding_worker_claim",
        "SQLiteRepository.update_task",
        "SQLiteRepository.release_execution_claim",
        # PR #4437 QA Q-06: folded in from the inert #4431 lane, plus the
        # claim writer that now binds the holder cgroup (Q-02).
        "SQLiteRepository.reserve_coding_worker_launch",
        "SQLiteRepository.settle_unconfirmed_execution",
        "SQLiteRepository.try_claim_execution",
        # Q-07: decision and workflow cancel now commit with their audit.
        "SQLiteRepository.try_decide_pending_approval",
        "SQLiteRepository.update_workflow",
    }
    selected = [
        item
        for lane in campaign.CAMPAIGN.values()
        for item in campaign.canonical.campaign_targets(lane)[campaign.MODULE]
    ]
    assert set(selected) == expected
    assert len(selected) == len(set(selected))


def test_targets_are_plain_methods_mutmut_can_instrument():
    root = Path(__file__).resolve().parents[2]
    source = root / campaign.SERVICE / "src/workflow_scheduler/repository/sqlite_repository.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "SQLiteRepository")
    methods = {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}
    for lane in campaign.CAMPAIGN.values():
        for name in campaign.canonical.campaign_targets(lane)[campaign.MODULE]:
            method = methods[name.rsplit(".", 1)[-1]]
            # Decorated functions are not instrumented by mutmut 3.
            assert method.decorator_list == []
        assert len(set(lane["tests"])) == len(lane["tests"])
        assert all((root / test).is_file() for test in lane["tests"])


def test_importing_the_campaign_leaves_the_canonical_harness_alone():
    import importlib
    import sys

    canonical = sys.modules["scripts.quality_ci.mutmut_campaign"]
    module = importlib.reload(campaign)
    assert canonical.CAMPAIGNS.get(module.CAMPAIGN_NAME) is not module.CAMPAIGN
