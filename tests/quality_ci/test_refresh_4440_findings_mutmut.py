"""Source and lane partition qualification for the PR #4440 findings campaign."""
import ast
from pathlib import Path

from scripts.quality_ci import refresh_4440_findings_mutmut as campaign

ROOT = Path(__file__).resolve().parents[2]


def _definitions(module):
    tree = ast.parse((ROOT / (module.replace(".", "/") + ".py")).read_text(encoding="utf-8"))
    found = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            found[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    found[node.name + "." + item.name] = item
    return found


def test_lanes_are_disjoint_and_cover_every_finding_fix():
    selected = [
        (module, name)
        for lane in campaign.CAMPAIGN.values()
        for module, names in lane["targets"].items()
        for name in names
    ]
    assert len(selected) == len(set(selected))
    assert set(selected) == {
        (campaign.HOST, "_recorded_decision"), (campaign.HOST, "_submit"),
        (campaign.HOST, "_trigger_after"), (campaign.HOST, "_releases_lane"),
        (campaign.HOST, "_applicable"), (campaign.HOST, "submit_refresh_batch"),
        (campaign.HOST, "_conversation_evidence"), (campaign.HOST, "_bound"),
        (campaign.CHAT, "_resolve_uncertain_trigger"), (campaign.CHAT, "approve_refresh_from_chat"),
        (campaign.CHAT, "_matching_receipts"), (campaign.CHAT, "_reconcile_uncertain_approval"),
        (campaign.MCP, "McpRefreshBinding._repo_id"),
    }


def test_targets_are_undecorated_functions_mutmut_can_instrument():
    for lane in campaign.CAMPAIGN.values():
        assert set(lane) == {"targets", "tests", "intent"}
        for module, names in lane["targets"].items():
            assert module.startswith(campaign.PACKAGE + ".")
            definitions = _definitions(module)
            for name in names:
                node = definitions[name]
                assert 1 <= len(name.split(".")) <= 2
                assert not node.decorator_list or [
                    getattr(d, "id", None) for d in node.decorator_list
                ] == ["staticmethod"]
        assert len(set(lane["tests"])) == len(lane["tests"])
        assert all((ROOT / test).is_file() for test in lane["tests"])


def test_importing_the_campaign_leaves_the_canonical_harness_alone():
    assert campaign.canonical.PACKAGE != campaign.PACKAGE
    assert campaign.CAMPAIGN_NAME not in campaign.canonical.CAMPAIGNS
