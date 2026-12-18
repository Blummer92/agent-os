"""PR #4424 exact-head positive/negative campaign scope qualification."""
import ast
from pathlib import Path

from scripts.quality_ci import scheduler_claim_mutmut as campaign


def test_exactly_one_changed_helper_mutated_in_both_lanes():
    assert set(campaign.CAMPAIGN) == {"positive", "negative"}
    for lane, config in campaign.CAMPAIGN.items():
        assert campaign.canonical.campaign_targets(config) == {
            campaign.MODULE: [campaign.TARGET],
        }, lane
        assert campaign.canonical.patterns(config) == [
            campaign.MODULE + ".x__holds_original_execution_claim__mutmut_*"
        ]
        assert all(test.startswith(campaign.SERVICE + "/tests/") for test in config["tests"])
        assert len(config["tests"]) == len(set(config["tests"]))
        assert config["intent"]
        assert campaign.SERVICE + "/tests/test_executor_lease_contract.py" in config["tests"]


def test_campaign_reuses_existing_scheduler_test_file_not_parallel_fixtures():
    repo = Path(__file__).resolve().parents[2]
    tests = repo / campaign.SERVICE / "tests/test_executor_lease_contract.py"
    tree = ast.parse(tests.read_text(encoding="utf-8"))
    found = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert {
        "test_shared_claim_row_preflight_matches_sqlite_rows",
        "test_missing_row_fails_closed_and_does_not_infer_original_claim",
        "test_all_three_protected_writers_reuse_preflight_but_keep_own_cas",
        "test_sqlite_coding_worker_claim_reservation_and_atomic_settlement",
    } <= found


def test_actual_mutmut_function_exists_and_no_new_writer_is_added():
    path = (Path(__file__).resolve().parents[2] / campaign.SERVICE /
            "src/workflow_scheduler/repository/sqlite_repository.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    helpers = [node for node in tree.body if isinstance(node, ast.FunctionDef)
               and node.name == campaign.TARGET]
    assert len(helpers) == 1
    cls = next(x for x in tree.body if isinstance(x, ast.ClassDef)
               and x.name == "SQLiteRepository")
    writer_names = {
        "reserve_coding_worker_launch",
        "record_coding_worker_guidance_launch",
        "settle_unconfirmed_execution",
    }
    for writer in cls.body:
        if isinstance(writer, ast.FunctionDef) and writer.name in writer_names:
            calls = [x for x in ast.walk(writer)
                     if isinstance(x, ast.Call) and isinstance(x.func, ast.Name)
                     and x.func.id == campaign.TARGET]
            assert len(calls) == 1, writer.name
