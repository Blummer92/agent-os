"""Exact scope of PR #4546 finding-by-finding mutation qualification."""
import ast
from pathlib import Path

from scripts.quality_ci import pr4546_findings_mutmut as campaign

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "08_Tooling/agent-os-execution-service/src"


def test_all_findings_have_distinct_undecorated_real_functions():
    assert len(campaign.FINDINGS) == 9
    seen = set()
    for finding, config in campaign.FINDINGS.items():
        assert finding.startswith("f")
        assert config["intent"] and config["targets"]
        for module, names in config["targets"].items():
            assert module in {campaign.REPAIR, campaign.HISTORY}
            source = SERVICE / (module.replace(".", "/") + ".py")
            assert source.is_file(), source
            tree = ast.parse(source.read_text(encoding="utf-8"))
            actual = {
                node.name: node
                for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            for name in names:
                assert name in actual, (finding, module, name)
                assert not actual[name].decorator_list
                identity = module, name
                assert identity not in seen, identity
                seen.add(identity)
        assert campaign.CAMPAIGNS[campaign.PREFIX + finding]["positive"]["verify_killed"]
    assert len(seen) == 32


def test_campaigns_have_real_tests_and_do_not_overwrite_canonical_registry():
    for key, value in campaign.CAMPAIGNS.items():
        assert key not in campaign.canonical.CAMPAIGNS
        assert set(value) == {"positive"}
        lane = value["positive"]
        assert set(lane) == {"targets", "tests", "intent", "verify_killed"}
        assert len(lane["tests"]) == len(set(lane["tests"]))
        for test in lane["tests"]:
            assert (ROOT / test).is_file(), test
