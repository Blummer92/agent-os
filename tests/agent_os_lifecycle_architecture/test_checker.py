"""Positive, negative and mutation tests for the lifecycle architecture checker.

Each mutation starts from a fixture that passes cleanly, breaks exactly one
fact, and asserts the specific finding. A checker that cannot fail would make
the architecture package decorative, so these are the tests that matter.
"""

from __future__ import annotations

import collections
import copy
import json
import subprocess
from pathlib import Path

import pytest

from scripts.agent_os_lifecycle_architecture import astindex as A
from scripts.agent_os_lifecycle_architecture.check import (
    DEFAULT_PACKAGE,
    MODEL_FILE,
    VIEWS_FILE,
    Checker,
    check_compiled_model,
    write_package,
)
from scripts.agent_os_lifecycle_architecture.render import kind_of

from . import fixture as F

REAL_PACKAGE = Path(__file__).resolve().parents[2] / DEFAULT_PACKAGE


@pytest.fixture()
def tree(tmp_path: Path) -> tuple[Path, Path]:
    return F.build(tmp_path)


def edge(manifest: dict, edge_id: str) -> dict:
    return next(e for e in manifest["edges"] if e["id"] == edge_id)


def node(manifest: dict, node_id: str) -> dict:
    return next(n for n in manifest["nodes"] if n["id"] == node_id)


# ------------------------------------------------------------------ positive
def test_clean_fixture_has_no_findings(tree):
    repo, package = tree
    assert F.run(repo, package) == []


def test_fixture_covers_every_classification(tree):
    _, package = tree
    manifest, _ = F.load(package)
    assert {e["classification"] for e in manifest["edges"]} == set(
        manifest["classifications"]
    )


def test_write_refreshes_moved_lines_without_touching_classification(tree):
    repo, package = tree
    source = repo / "pkg" / "mod_a.py"
    source.write_text("# a new leading comment\n" + source.read_text())
    before, _ = F.load(package)
    assert "SYMBOL_STALE_LINE" in F.codes(F.run(repo, package), "warn")
    notes = write_package(repo, package)
    assert notes
    after, _ = F.load(package)
    assert [e["classification"] for e in after["edges"]] == [
        e["classification"] for e in before["edges"]
    ]
    assert F.run(repo, package) == []


def test_compiled_model_cross_check_accepts_a_faithful_export(tree):
    _, package = tree
    manifest, _ = F.load(package)
    assert check_compiled_model(manifest, compiled_for(manifest)) == []


def compiled_for(manifest: dict) -> dict:
    relations = {}
    for e in manifest["edges"]:
        relations[f"hash{e['id']}"] = {
            "kind": kind_of(e["classification"]),
            "source": {"model": e["from"]},
            "target": {"model": e["to"]},
            "metadata": {"edge_id": e["id"], "classification": e["classification"]},
        }
    return {
        "relations": relations,
        "elements": {n["id"]: {} for n in manifest["nodes"]},
        "views": {v: {} for v in manifest["views"]},
    }


# ------------------------------------------------------------------ source mutations
def test_removed_symbol_is_an_error(tree):
    repo, package = tree
    path = repo / "pkg" / "mod_a.py"
    path.write_text(
        path.read_text()
        .replace("def entry", "def entry_renamed")
        .replace("entry()", "entry_renamed()")
    )
    assert "SYMBOL_MISSING" in F.codes(F.run(repo, package), "error")


def test_changed_signature_is_an_error(tree):
    repo, package = tree
    path = repo / "pkg" / "mod_a.py"
    path.write_text(
        path.read_text().replace("def helper():", "def helper(extra=None):")
    )
    assert "SYMBOL_SIGNATURE_CHANGED" in F.codes(F.run(repo, package), "error")


def test_signature_change_needs_explicit_rebaseline(tree):
    repo, package = tree
    path = repo / "pkg" / "mod_a.py"
    path.write_text(
        path.read_text().replace("def helper():", "def helper(extra=None):")
    )
    with pytest.raises(SystemExit):
        write_package(repo, package)
    assert F.load(package)[0]["symbols"][1]["signature"] == "def helper()"


def test_rebaseline_accepts_a_reviewed_signature_change_and_moves_the_pin(tree):
    repo, package = tree
    path = repo / "pkg" / "mod_a.py"
    path.write_text(
        path.read_text().replace("def helper():", "def helper(extra=None):")
    )
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "user.name=t",
    ]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "fixture"], check=True)
    head = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    notes = write_package(repo, package, rebaseline=True)
    manifest, _ = F.load(package)
    assert manifest["baseline"]["commit_sha"] == head and f"baseline -> {head}" in notes
    assert "def helper(extra=None)" in manifest["symbols"][1]["signature"]


def test_moved_line_is_a_warning_and_an_error_when_strict(tree):
    repo, package = tree
    path = repo / "pkg" / "mod_a.py"
    path.write_text("\n\n" + path.read_text())
    assert "SYMBOL_STALE_LINE" in F.codes(F.run(repo, package), "warn")
    assert F.codes(F.run(repo, package), "error") == set()
    assert "SYMBOL_STALE_LINE" in F.codes(F.run(repo, package, strict=True), "error")


def test_removed_call_site_is_an_error(tree):
    repo, package = tree
    path = repo / "pkg" / "mod_a.py"
    path.write_text(path.read_text().replace("    return helper()\n", "    return 1\n"))
    assert "CALL_SITE_MISSING" in F.codes(F.run(repo, package), "error")


def test_test_only_symbol_gaining_a_production_caller_is_an_error(tree):
    repo, package = tree
    (repo / "pkg" / "wiring.py").write_text(
        "from pkg.mod_a import target_in_tests\n\n\ndef boot():\n    return target_in_tests()\n"
    )
    assert "NOREF_VIOLATED" in F.codes(F.run(repo, package), "error")


def test_proposed_symbol_landing_on_main_is_an_error(tree):
    repo, package = tree
    (repo / "pkg" / "landed.py").write_text("def proposed_thing():\n    return 3\n")
    assert "ABSENT_VIOLATED" in F.codes(F.run(repo, package), "error")


def test_missing_edge_whose_file_appears_is_an_error(tree):
    repo, package = tree
    (repo / "pkg" / "missing_join.py").write_text("X = 1\n")
    assert "FILE_ABSENT_VIOLATED" in F.codes(F.run(repo, package), "error")


def test_workflow_text_removed_is_an_error(tree):
    repo, package = tree
    path = repo / ".github" / "workflows" / "wf.yml"
    path.write_text(path.read_text().replace("python -m pkg.mod_a", "echo nothing"))
    assert "TEXT_MISSING" in F.codes(F.run(repo, package), "error")


def test_call_inside_tests_cannot_back_a_static_claim(tree):
    repo, package = tree

    def change(manifest, _):
        edge(manifest, "E001")["evidence"] = [
            {
                "type": "call_site",
                "path": "pkg/tests/test_a.py",
                "caller": "test_target",
                "callee": "target_in_tests",
                "line": 5,
            }
        ]

    F.mutate(package, change)
    assert "CALL_SITE_TEST_PATH" in F.codes(F.run(repo, package), "error")


def test_test_ref_that_does_not_call_its_target_is_an_error(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda m, _: edge(m, "E003")["evidence"][0].update({"calls": "never_called"}),
    )
    assert "TEST_REF_NO_CALL" in F.codes(F.run(repo, package), "error")


def test_test_ref_pointing_at_production_code_is_an_error(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda m, _: edge(m, "E003")["evidence"][0].update(
            {"path": "pkg/mod_a.py", "test": "entry"}
        ),
    )
    assert "TEST_REF_PATH" in F.codes(F.run(repo, package), "error")


# ------------------------------------------------------------------ classification mutations
@pytest.mark.parametrize(
    "edge_id,new_class,expected",
    [
        ("E001", "VERIFIED_RUNTIME", "RULE_RUNTIME"),
        ("E002", "VERIFIED_STATIC", "RULE_STATIC"),
        ("E003", "VERIFIED_STATIC", "RULE_STATIC"),
        ("E004", "TEST_ONLY", "RULE_TEST_ONLY"),
        ("E005", "PROPOSED", "RULE_PROPOSED"),
        ("E001", "MISSING", "RULE_MISSING"),
        ("E001", "UNVERIFIED", "RULE_REASON"),
    ],
)
def test_relabelling_an_edge_without_new_evidence_is_rejected(
    tree, edge_id, new_class, expected
):
    repo, package = tree
    F.mutate(
        package, lambda m, _: edge(m, edge_id).update({"classification": new_class})
    )
    assert expected in F.codes(F.run(repo, package), "error")


def test_verified_runtime_cannot_rest_on_a_local_replay(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda m, _: edge(m, "E002")["evidence"][0].update({"evidence_id": "EV-3"}),
    )
    assert "RUNTIME_NOT_REAL" in F.codes(F.run(repo, package), "error")


def test_verified_runtime_cannot_rest_on_a_not_verified_record(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda m, _: edge(m, "E002")["evidence"][0].update({"evidence_id": "EV-2"}),
    )
    assert "RUNTIME_NOT_REAL" in F.codes(F.run(repo, package), "error")


def test_runtime_claim_citing_an_unknown_record_is_an_error(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda m, _: edge(m, "E002")["evidence"][0].update({"evidence_id": "EV-404"}),
    )
    assert "EVIDENCE_RECORD" in F.codes(F.run(repo, package), "error")


def test_missing_edge_requires_owner_and_next_action(tree):
    repo, package = tree
    F.mutate(package, lambda m, _: edge(m, "E005").pop("owner"))
    assert "RULE_MISSING" in F.codes(F.run(repo, package), "error")
    F.mutate(
        package,
        lambda m, _: (
            edge(m, "E005").update({"owner": "Owner"}),
            edge(m, "E005").pop("next_action"),
        ),
    )
    assert "RULE_MISSING" in F.codes(F.run(repo, package), "error")


def test_missing_edge_needs_an_absence_assertion(tree):
    repo, package = tree
    F.mutate(package, lambda m, _: edge(m, "E005").update({"evidence": []}))
    assert "RULE_MISSING" in F.codes(F.run(repo, package), "error")


def test_unknown_evidence_type_is_an_error(tree):
    repo, package = tree
    F.mutate(
        package, lambda m, _: edge(m, "E001")["evidence"].append({"type": "vibes"})
    )
    assert "EVIDENCE_TYPE" in F.codes(F.run(repo, package), "error")


def test_duplicate_endpoint_pair_is_an_error(tree):
    repo, package = tree

    def change(manifest, _):
        clone = copy.deepcopy(edge(manifest, "E001"))
        clone["id"] = "E099"
        clone["steps"] = []
        manifest["edges"].append(clone)

    F.mutate(package, change)
    assert "DUP_EDGE_PAIR" in F.codes(F.run(repo, package), "error")


def test_production_view_may_not_hold_a_non_verified_edge(tree):
    repo, package = tree
    F.mutate(
        package, lambda m, _: edge(m, "E004")["views"].append("production_architecture")
    )
    assert "VIEW_CLASS" in F.codes(F.run(repo, package), "error")


def test_verified_edge_must_appear_in_the_production_view(tree):
    repo, package = tree
    F.mutate(
        package, lambda m, _: edge(m, "E001")["views"].remove("production_architecture")
    )
    assert "VIEW_CLASS" in F.codes(F.run(repo, package), "error")


def test_step_view_must_be_listed_on_the_edge(tree):
    repo, package = tree
    F.mutate(
        package, lambda m, _: edge(m, "E002")["views"].remove("issue_to_pr_sequence")
    )
    assert "STEP_VIEW" in F.codes(F.run(repo, package), "error")


def test_duplicate_step_order_is_an_error(tree):
    repo, package = tree
    F.mutate(package, lambda m, _: edge(m, "E002")["steps"][0].update({"order": 1}))
    assert "STEP_ORDER" in F.codes(F.run(repo, package), "error")


def test_edge_to_unknown_node_is_an_error(tree):
    repo, package = tree
    F.mutate(package, lambda m, _: edge(m, "E006").update({"to": "ghost"}))
    assert "EDGE_ENDPOINT" in F.codes(F.run(repo, package), "error")


def test_node_with_unknown_status_is_an_error(tree):
    repo, package = tree
    F.mutate(package, lambda m, _: node(m, "a").update({"status": "DEPLOYED"}))
    assert "NODE_STATUS" in F.codes(F.run(repo, package), "error")


def test_deployment_claim_follows_the_same_rules(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda m, _: m["deployment"][0]["instances"][0].update(
            {"status": "VERIFIED_RUNTIME"}
        ),
    )
    assert "RULE_RUNTIME" in F.codes(F.run(repo, package), "error")


def test_vocabulary_cannot_be_widened(tree):
    repo, package = tree
    F.mutate(package, lambda m, _: m["classifications"].append("DEPLOYED"))
    assert "VOCAB" in F.codes(F.run(repo, package), "error")


# ------------------------------------------------------------------ baseline and evidence index
def test_baseline_must_be_a_full_sha(tree):
    repo, package = tree
    F.mutate(package, lambda m, _: m["baseline"].update({"commit_sha": "main"}))
    assert "BASELINE_SHA" in F.codes(F.run(repo, package), "error")


def test_record_from_another_sha_is_rejected(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[0].update({"commit_sha": "f" * 40}))
    assert "RECORD_SHA" in F.codes(F.run(repo, package), "error")


def test_provider_execution_without_a_receipt_is_rejected(tree):
    repo, package = tree
    F.mutate(
        package, lambda _, r: r[0].update({"provenance": "REAL_PROVIDER_EXECUTION"})
    )
    assert "PROVIDER_RECEIPT" in F.codes(F.run(repo, package), "error")


def test_provider_execution_with_a_receipt_is_accepted(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda _, r: r[0].update(
            {
                "provenance": "REAL_PROVIDER_EXECUTION",
                "provider_receipt": {
                    "response_id": "resp_fixture",
                    "provider": "fixture-provider",
                },
            }
        ),
    )
    assert "PROVIDER_RECEIPT" not in F.codes(F.run(repo, package))


def test_provider_receipt_without_a_provider_is_rejected(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda _, r: r[0].update(
            {
                "provenance": "REAL_PROVIDER_EXECUTION",
                "provider_receipt": {"response_id": "resp_fixture"},
            }
        ),
    )
    assert "PROVIDER_RECEIPT" in F.codes(F.run(repo, package), "error")


def test_not_verified_provenance_cannot_be_verified(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[1].update({"verification_status": "VERIFIED"}))
    assert "RECORD_CONTRADICTION" in F.codes(F.run(repo, package), "error")


def test_local_evidence_must_state_limitations(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[2].update({"limitations": []}))
    assert "RECORD_LIMITS" in F.codes(F.run(repo, package), "error")


@pytest.mark.parametrize(
    "field",
    [
        "task_id",
        "execution_id",
        "attempt_number",
        "producer",
        "timestamp",
        "source_reference",
    ],
)
def test_record_requires_every_traceability_field(tree, field):
    repo, package = tree
    F.mutate(package, lambda _, r: r[0].pop(field))
    assert "RECORD_FIELDS" in F.codes(F.run(repo, package), "error")


def test_unknown_provenance_label_is_rejected(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[0].update({"provenance": "TRUST_ME"}))
    assert "RECORD_PROVENANCE" in F.codes(F.run(repo, package), "error")


def test_artifact_tampering_is_detected(tree):
    repo, package = tree
    (package / "evidence" / "ev1.json").write_text('{"tampered": true}\n')
    assert "RECORD_DIGEST" in F.codes(F.run(repo, package), "error")


def test_missing_artifact_is_detected(tree):
    repo, package = tree
    (package / "evidence" / "ev1.json").unlink()
    assert "RECORD_ARTIFACT" in F.codes(F.run(repo, package), "error")


def test_artifact_path_may_not_escape_the_evidence_directory(tree):
    repo, package = tree
    (package / "outside.json").write_text("{}\n")
    F.mutate(package, lambda _, r: r[0].update({"artifact": "../outside.json"}))
    assert "RECORD_ARTIFACT" in F.codes(F.run(repo, package), "error")


def test_unreadable_manifest_stops_the_run(tree):
    repo, package = tree
    (package / "evidence-manifest.json").write_text("{not json")
    assert F.codes(F.run(repo, package)) == {"MANIFEST_UNREADABLE"}


# ------------------------------------------------------------------ rendering drift
def test_hand_edited_generated_model_is_detected(tree):
    repo, package = tree
    path = package / MODEL_FILE
    path.write_text(path.read_text().replace("a calls b", "a does something else"))
    assert "RENDER_DRIFT" in F.codes(F.run(repo, package), "error")


def test_manifest_change_without_regeneration_is_detected(tree):
    repo, package = tree
    F.mutate(
        package, lambda m, _: edge(m, "E001").update({"label": "renamed"}), render=False
    )
    assert "RENDER_DRIFT" in F.codes(F.run(repo, package), "error")


def test_missing_generated_file_is_detected(tree):
    repo, package = tree
    (package / VIEWS_FILE).unlink()
    assert "RENDER_MISSING" in F.codes(F.run(repo, package), "error")


def test_view_declaration_removed_is_detected(tree):
    repo, package = tree
    path = package / VIEWS_FILE
    path.write_text(
        path.read_text().replace("view gap_analysis", "view gap_analysis_renamed")
    )
    codes = F.codes(F.run(repo, package), "error")
    assert {"VIEWS_DECLARED", "RENDER_DRIFT"} <= codes


# ------------------------------------------------------------------ compiled model
def test_compiled_model_tolerates_the_implicit_index_view(tree):
    _, package = tree
    manifest, _ = F.load(package)
    compiled = compiled_for(manifest)
    compiled["views"]["index"] = {}
    assert check_compiled_model(manifest, compiled) == []


def test_compiled_model_missing_an_edge_is_detected(tree):
    _, package = tree
    manifest, _ = F.load(package)
    compiled = compiled_for(manifest)
    del compiled["relations"]["hashE003"]
    assert "COMPILED_EDGE_MISSING" in {
        f.code for f in check_compiled_model(manifest, compiled)
    }


def test_compiled_model_wrong_kind_is_detected(tree):
    _, package = tree
    manifest, _ = F.load(package)
    compiled = compiled_for(manifest)
    compiled["relations"]["hashE001"]["kind"] = "verified_runtime"
    assert "COMPILED_EDGE_KIND" in {
        f.code for f in check_compiled_model(manifest, compiled)
    }


def test_compiled_model_reversed_edge_is_detected(tree):
    _, package = tree
    manifest, _ = F.load(package)
    compiled = compiled_for(manifest)
    rel = compiled["relations"]["hashE001"]
    rel["source"], rel["target"] = rel["target"], rel["source"]
    assert "COMPILED_EDGE_ENDS" in {
        f.code for f in check_compiled_model(manifest, compiled)
    }


def test_compiled_model_extra_edge_and_missing_view_are_detected(tree):
    _, package = tree
    manifest, _ = F.load(package)
    compiled = compiled_for(manifest)
    compiled["relations"]["extra"] = {
        "kind": "verified_static",
        "source": {"model": "a"},
        "target": {"model": "b"},
        "metadata": {"edge_id": "E777"},
    }
    del compiled["views"]["gap_analysis"]
    found = {f.code for f in check_compiled_model(manifest, compiled)}
    assert {"COMPILED_EDGE_EXTRA", "COMPILED_VIEWS"} <= found


# ------------------------------------------------------------------ AST index
def test_references_ignore_definitions_strings_and_comments(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text(
        'def target():\n    return 1\n\n# target is mentioned here\nNAME = "target"\n\n\ndef other():\n    return 2\n'
    )
    assert A.references(tmp_path, ("pkg",), "target") == []
    (tmp_path / "pkg" / "m.py").write_text(
        "def target():\n    return 1\n\n\ndef other():\n    return target()\n"
    )
    assert A.references(tmp_path, ("pkg",), "target") == [("pkg/m.py", 6)]


def test_index_notices_files_changed_after_the_first_query(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text("def a():\n    return 1\n")
    assert A.definitions(tmp_path, ("pkg",), "b") == []
    (tmp_path / "pkg" / "m.py").write_text(
        "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
    )
    assert A.definitions(tmp_path, ("pkg",), "b") == [("pkg/m.py", 5)]


def test_callers_report_the_innermost_enclosing_definition(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text(
        "def leaf():\n    return 1\n\n\nclass K:\n    def method(self):\n        def inner():\n            return leaf()\n        return inner()\n\n\nleaf()\n"
    )
    assert A.callers_of(tmp_path, ("pkg",), "leaf") == [
        ("pkg/m.py", "<module>", 12),
        ("pkg/m.py", "K.method.inner", 8),
    ]


def test_aliased_import_call_counts_as_a_call_of_the_original(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "lib.py").write_text("def leaf():\n    return 1\n")
    (tmp_path / "pkg" / "use.py").write_text(
        "from pkg.lib import leaf as renamed\n\n\ndef go():\n    return renamed()\n"
    )
    assert ("pkg/use.py", "go", 5) in A.callers_of(tmp_path, ("pkg",), "leaf")


def test_string_literal_getattr_counts_as_a_use_and_a_call(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "lib.py").write_text("def leaf():\n    return 1\n")
    (tmp_path / "pkg" / "use.py").write_text(
        "import pkg.lib as lib\n\n\ndef go():\n    return getattr(lib, 'leaf')()\n\n\ndef probe():\n    return hasattr(lib, 'leaf')\n"
    )
    assert ("pkg/use.py", "go", 5) in A.callers_of(tmp_path, ("pkg",), "leaf")
    assert {line for _, line in A.references(tmp_path, ("pkg",), "leaf")} >= {5, 9}


def test_computed_getattr_name_stays_invisible_and_is_documented(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "lib.py").write_text("def leaf():\n    return 1\n")
    (tmp_path / "pkg" / "use.py").write_text(
        "import pkg.lib as lib\n\n\ndef go(name):\n    return getattr(lib, name)()\n"
    )
    assert A.callers_of(tmp_path, ("pkg",), "leaf") == []


@pytest.mark.parametrize(
    "rel,expected",
    [
        ("pkg/mod.py", True),
        ("pkg/tests/test_mod.py", False),
        ("pkg/test_mod.py", False),
        ("pkg/conftest.py", False),
        ("pkg/fixtures/data.py", False),
        ("06_Archive/old.py", False),
        ("pkg/sub/mod.py", True),
    ],
)
def test_production_path_classification(rel, expected):
    assert A.is_production_path(rel) is expected


def test_signature_digest_changes_with_the_signature(tmp_path):
    (tmp_path / "m.py").write_text("def f(a, b=1):\n    return a\n")
    first = A.index_symbols(tmp_path, "m.py")["f"]
    (tmp_path / "m.py").write_text("def f(a, b=2):\n    return a\n")
    second = A.index_symbols(tmp_path, "m.py")["f"]
    assert first.signature_sha256 != second.signature_sha256


def test_syntax_error_in_an_unrelated_file_does_not_hide_other_facts(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "broken.py").write_text("def (:\n")
    (tmp_path / "pkg" / "ok.py").write_text(
        "def a():\n    return 1\n\n\ndef b():\n    return a()\n"
    )
    assert A.callers_of(tmp_path, ("pkg",), "a") == [("pkg/ok.py", "b", 6)]


def test_manifest_round_trips_through_json(tree):
    _, package = tree
    manifest, _ = F.load(package)
    assert json.loads(json.dumps(manifest)) == manifest


# ---------------------------------------------------------------- binding, anchors and source restriction


def test_runtime_record_must_list_the_claim_it_supports(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[0].update({"supports": []}))
    assert "EVIDENCE_UNBOUND" in F.codes(F.run(repo, package), "error")


def test_runtime_record_cannot_be_reused_for_another_claim(tree):
    repo, package = tree

    def change(manifest, _):
        edge = next(e for e in manifest["edges"] if e["id"] == "E001")
        edge["classification"] = "VERIFIED_RUNTIME"
        edge["evidence"] = [{"type": "runtime_record", "evidence_id": "EV-1"}]

    F.mutate(package, change)
    assert "EVIDENCE_UNBOUND" in F.codes(F.run(repo, package), "error")


def test_external_ref_must_also_be_bound(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[1].update({"supports": ["node:e"]}))
    assert "EVIDENCE_UNBOUND" in F.codes(F.run(repo, package), "error")


def test_supports_naming_an_unknown_claim_is_an_error(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[0].update({"supports": ["E002", "E999"]}))
    assert "SUPPORTS_UNKNOWN" in F.codes(F.run(repo, package), "error")


def test_call_site_unrelated_to_the_edge_is_rejected(tree):
    repo, package = tree

    def change(manifest, _):
        edge = next(e for e in manifest["edges"] if e["id"] == "E001")
        edge["from"], edge["to"] = (
            "d",
            "e",
        )  # endpoints that own no symbol the call site touches

    F.mutate(package, change, render=False)
    assert "EVIDENCE_NOT_ANCHORED" in F.codes(F.run(repo, package), "error")


def test_call_site_touching_only_the_target_is_accepted(tree):
    repo, package = tree

    def change(manifest, _):
        edge = next(e for e in manifest["edges"] if e["id"] == "E001")
        edge["from"] = "b"  # b owns no symbol, the callee `helper` belongs to c
        edge["to"] = "c"

    F.mutate(package, change, render=False)
    assert "EVIDENCE_NOT_ANCHORED" not in F.codes(F.run(repo, package))


@pytest.mark.parametrize("path", ["README.md", "pkg/tests/test_a.py", "docs/notes.txt"])
def test_text_line_must_come_from_a_source_or_workflow_file(tree, path):
    repo, package = tree
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# python -m pkg.mod_a\n")

    def change(manifest, _):
        node = next(n for n in manifest["nodes"] if n["id"] == "b")
        node["evidence"] = [
            {
                "type": "text_line",
                "path": path,
                "line": 1,
                "contains": "python -m pkg.mod_a",
            }
        ]

    F.mutate(package, change, render=False)
    assert "TEXT_NOT_SOURCE" in F.codes(F.run(repo, package), "error")


def test_text_line_in_a_workflow_is_still_accepted(tree):
    repo, package = tree
    assert "TEXT_NOT_SOURCE" not in F.codes(F.run(repo, package))


def test_not_verified_record_cannot_carry_an_execution_id(tree):
    repo, package = tree
    F.mutate(package, lambda _, r: r[1].update({"execution_id": "actions-run-1"}))
    assert "RECORD_CONTRADICTION" in F.codes(F.run(repo, package), "error")


def test_not_verified_record_cannot_carry_a_receipt(tree):
    repo, package = tree
    F.mutate(
        package,
        lambda _, r: r[1].update(
            {"provider_receipt": {"response_id": "resp", "provider": "p"}}
        ),
    )
    assert "RECORD_CONTRADICTION" in F.codes(F.run(repo, package), "error")


def test_unreachable_baseline_commit_is_an_error_under_git_pin(tree):
    repo, package = tree
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    findings = Checker(repo, package).run(git_pin=True)
    assert "PIN_UNAVAILABLE" in F.codes(findings, "error")


def test_unparsable_cited_file_becomes_a_finding_not_a_crash(tree):
    repo, package = tree
    (repo / "pkg" / "mod_a.py").write_text("def entry(:\n")
    codes = F.codes(F.run(repo, package), "error")
    assert codes & {"PARSE_ERROR", "SYMBOL_MISSING", "CALL_SITE"}


def test_readme_counts_match_the_manifest():
    readme = (REAL_PACKAGE / "README.md").read_text()
    manifest = json.loads((REAL_PACKAGE / "evidence-manifest.json").read_text())
    counts = collections.Counter(e["classification"] for e in manifest["edges"])
    assert f"{len(manifest['edges'])} edges" in readme
    for name, number in counts.items():
        assert (
            f"{number} {name}" in readme
            or f"{name}: {number}" in readme
            or f"| {name} | {number} |" in readme
        ), name
