"""Source and lane partition qualification for the PR4431 writer campaign."""
import ast
from pathlib import Path

from scripts.quality_ci import scheduler_writers_mutmut as campaign


def test_writer_mutation_targets_are_disjoint_and_complete():
    expected = {
        "SQLiteRepository.reserve_coding_worker_launch",
        "SQLiteRepository.record_coding_worker_guidance_launch",
        "SQLiteRepository.settle_unconfirmed_execution",
    }
    selected = [
        item
        for lane in campaign.CAMPAIGN.values()
        for item in campaign.canonical.campaign_targets(lane)[campaign.MODULE]
    ]
    assert set(selected) == expected
    assert len(selected) == len(set(selected))
    assert campaign.CAMPAIGN["positive"]["targets"][campaign.MODULE] != (
        campaign.CAMPAIGN["negative"]["targets"][campaign.MODULE]
    )


def test_all_targets_exist_in_canonical_sqlite_repository():
    root = Path(__file__).resolve().parents[2]
    source = root / campaign.SERVICE / "src/workflow_scheduler/repository/sqlite_repository.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "SQLiteRepository")
    available = {node.name for node in cls.body if isinstance(node, ast.FunctionDef)}
    for lane in campaign.CAMPAIGN.values():
        names = campaign.canonical.campaign_targets(lane)[campaign.MODULE]
        assert {name.rsplit(".", 1)[-1] for name in names} <= available
        assert len(set(lane["tests"])) == len(lane["tests"])
        assert all(test.startswith(campaign.SERVICE + "/tests/")
                   for test in lane["tests"])
