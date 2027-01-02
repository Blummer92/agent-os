"""Quality campaign safety tests."""
import ast
import json
from pathlib import Path
import types
import xml.etree.ElementTree as ET
import pytest
from scripts.quality_ci import mutmut_campaign as c

def test_lanes_have_independent_real_targets():
    assert set(c.LANES) == {"positive", "negative"}
    assert c.LANES["positive"]["source"] != c.LANES["negative"]["source"]
    for cohort in c.LANES.values():
        assert cohort["tests"] and cohort["functions"] and c.patterns(cohort)
        assert all(pattern.endswith("__mutmut_*") for pattern in c.patterns(cohort))

def test_real_kills_and_survivors_only_in_target():
    result, survived = c.classify_results([
        "m.x_a__mutmut_1: killed", "m.x_a__mutmut_2: survived",
        "other.x_a__mutmut_1: killed"], ["m.x_a__mutmut_*"])
    assert result == {"killed": 1, "survived": 1}
    assert survived == ["m.x_a__mutmut_2"]

@pytest.mark.parametrize("data", [
    [], ["m.x_a__mutmut_1: survived"],
    ["m.x_a__mutmut_1: killed", "m.x_a__mutmut_2: not checked"],
])
def test_incomplete_or_not_killed_campaign_fails_closed(data):
    with pytest.raises(ValueError):
        c.classify_results(data, ["m.x_a__mutmut_*"])

def test_junit_inventory_must_be_identical(tmp_path):
    root = ET.Element("testsuite")
    ET.SubElement(root, "testcase", classname="example", name="test_me")
    ET.ElementTree(root).write(tmp_path / "canonical.xml")
    ET.ElementTree(root).write(tmp_path / "isolated.xml")
    assert c.verify_baselines(tmp_path) == 1
    ET.SubElement(next(root.iter("testcase")), "skipped")
    ET.ElementTree(root).write(tmp_path / "isolated.xml")
    with pytest.raises(ValueError, match="differ"):
        c.verify_baselines(tmp_path)


@pytest.mark.parametrize("state", [
    "skipped", "not checked", "no tests", "suspicious", "timeout", "segfault",
    "check was interrupted by user", "unexpected state",
])
def test_unverified_target_state_refuses_campaign_even_with_a_kill(state):
    with pytest.raises(ValueError, match="unverified state"):
        c.classify_results([
            "m.x_a__mutmut_1: killed", f"m.x_a__mutmut_2: {state}",
        ], ["m.x_a__mutmut_*"])


def test_duplicate_target_result_refuses_campaign():
    with pytest.raises(ValueError, match="duplicate target result"):
        c.classify_results([
            "m.x_a__mutmut_1: killed", "m.x_a__mutmut_1: survived",
        ], ["m.x_a__mutmut_*"])


def test_kill_outside_target_does_not_prove_campaign():
    with pytest.raises(ValueError, match="No mutants generated"):
        c.classify_results(["other.x_a__mutmut_1: killed"], ["m.x_a__mutmut_*"])



def test_4347_campaign_extends_existing_harness_without_replacing_pilot():
    config = c.CAMPAIGNS["ckr6-selection"]
    assert set(config) == {"positive", "negative"}
    positive = config["positive"]
    assert len(c.campaign_targets(positive)) == 2
    assert "agent_os_execution_service.ckr6_github_bridge.x__admission_card__mutmut_*" in c.patterns(positive)
    assert "agent_os_execution_service.ckr6_card_evidence.x_build_projection__mutmut_*" in c.patterns(positive)
    assert all(path.startswith(c.SERVICE + "/tests/") for path in positive["tests"])
    assert set(c.CAMPAIGNS["pilot"]) == set(c.LANES)


def test_multi_target_manifest_requires_real_functions():
    import copy
    config = copy.deepcopy(c.CAMPAIGNS["ckr6-selection"]["positive"])
    config["targets"]["agent_os_execution_service.ckr6_github_bridge"] = []
    with pytest.raises(ValueError, match="target manifest"):
        c.patterns(config)


def test_replay_guard_rejects_unrelated_source_root(monkeypatch, tmp_path):
    """Exercise the real guard rather than inspecting a refactored code constant."""
    namespace = {}
    exec(c.REPLAY_GUARD, namespace)
    module_name = "agent_os_execution_service.ckr6_github_bridge"
    fake_module = types.SimpleNamespace(
        __file__=str(tmp_path / "outside" / "ckr6_github_bridge.py")
    )
    namespace["importlib"] = types.SimpleNamespace(
        import_module=lambda name: fake_module
    )
    monkeypatch.setenv("QA_REPLAY_ROOTS", str(tmp_path / "scratch"))
    monkeypatch.setenv("QA_MUTMUT_TARGETS_JSON", json.dumps({module_name: []}))
    with pytest.raises(pytest.UsageError, match="Replay imported checkout outside scratch"):
        namespace["pytest_sessionstart"](object())
    assert "GITHUB_WORKSPACE" not in c.REPLAY_GUARD


def test_consolidated_review_targets_have_mutation_and_independent_replay_coverage():
    """Prevent silently omitting a newly merged behavior from mutation tests."""
    path = c.SERVICE + "/tests/test_ckr6_p2_consolidation.py"
    for lane in ("positive", "negative"):
        config = c.CAMPAIGNS["ckr6-selection"][lane]
        assert path in config["tests"]
        assert path in config["replay_tests"]
        assert set(config["replay_tests"]).issubset(set(config["tests"]))
    negative = c.CAMPAIGNS["ckr6-selection"]["negative"]
    assert "projection_is_current" in negative["targets"][
        "agent_os_execution_service.ckr6_card_evidence"
    ]


def test_4351_mutation_lanes_cover_every_modified_behavior_owner():
    """Guard the PR-specific mutation plan against silently dropping v9 seams."""
    core = c.CAMPAIGNS["ckr6-4351"]
    extended = c.CAMPAIGNS["ckr6-4351-extended"]
    assert set(core) == set(extended) == {"positive", "negative"}
    combined = {}
    for campaign in (core, extended):
        for lane in ("positive", "negative"):
            cfg = campaign[lane]
            assert cfg["tests"]
            assert all(pattern.endswith("__mutmut_*") for pattern in c.patterns(cfg))
            assert set(cfg.get("replay_tests", cfg["tests"])).issubset(set(cfg["tests"]))
            for module, functions in c.campaign_targets(cfg).items():
                combined.setdefault(module, set()).update(functions)

    service = "agent_os_execution_service."
    assert {
        "public_guidance_approvals", "_guidance_fields",
        "_validate_public_guidance", "public_guidance_is_approved",
        "_notion_source_link", "render_public_verification",
        "render_public_guidance", "seal_source_projection",
        "verify_source_projection", "validate_projection",
        "build_projection", "render_locations",
    } <= combined[service + "ckr6_card_evidence"]
    assert {
        "_admission_card", "_card_result_body",
        "parse_ckr6_result_comment", "_require_public_guidance_postback_approval",
    } <= combined[service + "ckr6_github_bridge"]
    assert "review_lesson_application" in combined[service + "ckr6_application_review"]


def test_lesson_delivery_per_pr_campaigns_scope_to_own_layer():
    """Each stack PR mutates only its own layer; together they equal cumulative."""
    # 1. Every stack PR has its own campaign with both lanes.
    expected_prs = [4389, 4393, 4394, 4395, 4397]
    for pr_number in expected_prs:
        assert set(c.CAMPAIGNS[f"ckr6-pr{pr_number}"]) == {"positive", "negative"}

    # 2. Per-PR targets and tests union to exactly the cumulative campaign,
    #    lane by lane: nothing dropped, nothing added.
    for lane in ("positive", "negative"):
        per_pr_targets = {}
        per_pr_tests = []
        for pr_number in expected_prs:
            config = c.CAMPAIGNS[f"ckr6-pr{pr_number}"][lane]
            for module, functions in c.campaign_targets(config).items():
                per_pr_targets.setdefault(module, []).extend(functions)
            per_pr_tests.extend(
                test for test in config["tests"] if test not in per_pr_tests
            )
        cumulative = c.CAMPAIGNS["ckr6-lesson-delivery"][lane]
        assert per_pr_targets == c.campaign_targets(cumulative), (
            f"{lane}: per-PR targets {per_pr_targets} != "
            f"cumulative {c.campaign_targets(cumulative)}"
        )
        assert per_pr_tests == cumulative["tests"], (
            f"{lane}: per-PR tests {per_pr_tests} != cumulative {cumulative['tests']}"
        )

    # 3. A lower PR never targets an upper layer's module (it does not
    #    exist on that branch yet).
    canary_modules = set()
    for lane in ("positive", "negative"):
        canary_modules.update(c.campaign_targets(c.CAMPAIGNS["ckr6-pr4389"][lane]))
    assert canary_modules == {
        "agent_os_execution_service.ckr6_delivery_canary",
        "agent_os_execution_service.ckr6_worker_process",
        "agent_os_execution_service.ckr6_refused",
    }


# The modules each stack PR introduces. Every top-level function and
# class method in these modules must be mutation-targeted exactly once
# across the layer's two lanes (see the AST test below).
LESSON_DELIVERY_LAYER_MODULES = {
    4389: ["ckr6_delivery_canary", "ckr6_worker_process", "ckr6_refused"],
    4393: ["ckr6_startup_caller"],
    4394: [
        "ckr6_guidance_coding_session", "ckr6_text_normalize",
        "coding_worker_claude_adapter",
    ],
    4395: ["ckr6_applied_evidence"],
    4397: ["ckr6_session_diagnostics"],
}


def _ast_function_and_method_names(module_short_name):
    """Top-level defs plus class methods ("Class.method") of one module.

    Nested functions are excluded on purpose: mutmut mutates them under
    the enclosing top-level function's name.
    """
    repo_root = Path(__file__).resolve().parents[2]
    source = (
        repo_root / c.SERVICE / "src" / c.PACKAGE
        / f"{module_short_name}.py"
    )
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
        elif isinstance(node, ast.ClassDef):
            names.extend(
                f"{node.name}.{item.name}"
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
    return names


def test_lesson_delivery_targets_every_layer_function_and_method_exactly_once():
    """Exhaustive coverage: union of both lanes == AST, no duplicates."""
    for pr_number, module_short_names in LESSON_DELIVERY_LAYER_MODULES.items():
        # 1. Expected: every function/method the layer modules define.
        expected_by_module = {
            f"{c.PACKAGE}.{short}": _ast_function_and_method_names(short)
            for short in module_short_names
        }

        # 2. Actual: the layer's targets across positive + negative.
        actual_by_module = {}
        for lane in ("positive", "negative"):
            layer = c.LESSON_DELIVERY_LAYERS[pr_number][lane]
            for module, functions in c.campaign_targets(layer).items():
                actual_by_module.setdefault(module, []).extend(functions)

        # 3. Same modules, and per module the same names exactly once:
        #    a missing name is unmutated behavior, a duplicate wastes a
        #    lane slot, an extra name targets nothing real.
        assert set(actual_by_module) == set(expected_by_module), (
            f"PR {pr_number}: targeted modules {sorted(actual_by_module)} "
            f"!= layer modules {sorted(expected_by_module)}"
        )
        for module, expected_names in expected_by_module.items():
            actual_names = actual_by_module[module]
            assert sorted(actual_names) == sorted(expected_names), (
                f"PR {pr_number} {module}: missing="
                f"{sorted(set(expected_names) - set(actual_names))} "
                f"extra={sorted(set(actual_names) - set(expected_names))} "
                f"duplicated="
                f"{sorted(n for n in set(actual_names) if actual_names.count(n) > 1)}"
            )

    # Entry points are targeted even where layer tests may not cover
    # them yet; their survivors are intended next-CI signal.
    for pr_number, module in (
        (4389, "ckr6_delivery_canary"),
        (4393, "ckr6_startup_caller"),
    ):
        targeted = [
            fn
            for lane in ("positive", "negative")
            for fn in c.LESSON_DELIVERY_LAYERS[pr_number][lane]["targets"][
                f"{c.PACKAGE}.{module}"
            ]
        ]
        assert targeted.count("main") == 1

    # build_applied_evidence is partitioned once (positive), not both.
    applied = [
        fn
        for lane in ("positive", "negative")
        for functions in c.LESSON_DELIVERY_LAYERS[4395][lane]["targets"].values()
        for fn in functions
    ]
    assert applied.count("build_applied_evidence") == 1


def test_method_targets_use_mutmut_class_pattern_and_classify():
    """Method mutants are xǁClassǁmethod__mutmut_<n>, functions x_<fn>."""
    module = "agent_os_execution_service.ckr6_applied_evidence"
    config = {"targets": {module: [
        "AppliedEvidenceRecord.as_dict", "build_applied_evidence",
    ]}}
    expected_patterns = [
        module + ".xǁAppliedEvidenceRecordǁas_dict__mutmut_*",
        module + ".x_build_applied_evidence__mutmut_*",
    ]
    assert c.patterns(config) == expected_patterns

    # classify_results matches the ǁ pattern and its missing-pattern
    # check is satisfied by a method mutant result.
    counts, findings = c.classify_results([
        module + ".xǁAppliedEvidenceRecordǁas_dict__mutmut_1: killed",
        module + ".x_build_applied_evidence__mutmut_1: survived",
    ], expected_patterns)
    assert counts == {"killed": 1, "survived": 1}
    assert findings == [module + ".x_build_applied_evidence__mutmut_1"]

    # A method target with no generated mutants still fails closed.
    with pytest.raises(ValueError, match="No mutants generated"):
        c.classify_results([
            module + ".x_build_applied_evidence__mutmut_1: killed",
        ], expected_patterns)


def test_import_guard_accepts_method_orig_on_module_or_class():
    """The guard must not false-fail wherever mutmut parks __mutmut_orig."""
    namespace = {}
    exec(c.IMPORT_GUARD, namespace)
    instrumented = namespace["_instrumented"]
    full = "xǁAppliedEvidenceRecordǁas_dict__mutmut_orig"

    # 1. Original parked on the module under the full ǁ name.
    module = types.SimpleNamespace(**{full: object()})
    assert instrumented(module, "AppliedEvidenceRecord.as_dict")

    # 2. Original parked on the class (full or class-local spelling).
    for attr in (full, "xǁas_dict__mutmut_orig", "x_as_dict__mutmut_orig"):
        cls = type("AppliedEvidenceRecord", (), {attr: object()})
        module = types.SimpleNamespace(AppliedEvidenceRecord=cls)
        assert instrumented(module, "AppliedEvidenceRecord.as_dict"), attr

    # 3. No instrumentation anywhere: refused, method and function alike.
    bare = types.SimpleNamespace(
        AppliedEvidenceRecord=type("AppliedEvidenceRecord", (), {}),
    )
    assert not instrumented(bare, "AppliedEvidenceRecord.as_dict")
    assert not instrumented(bare, "build_applied_evidence")
    assert instrumented(
        types.SimpleNamespace(x_build_applied_evidence__mutmut_orig=object()),
        "build_applied_evidence",
    )


def test_pr4374_campaign_is_registered_with_disjoint_existing_targets():
    """The #4374 lanes live in the shared table, not inline in a workflow."""
    import ast
    from pathlib import Path

    campaign = c.CAMPAIGNS["ckr6-pr4374"]
    assert set(campaign) == {"positive", "negative"}
    seen = set()
    root = Path(__file__).resolve().parents[2]
    for lane in ("positive", "negative"):
        config = campaign[lane]
        for test in config["tests"]:
            assert (root / test).is_file(), test
        for module, functions in c.campaign_targets(config).items():
            source = root / c.SERVICE / c.module_source(module)
            tree = ast.parse(source.read_text(encoding="utf-8"))
            defined = {node.name for node in tree.body
                       if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
            defined |= {f"{node.name}.{item.name}" for node in tree.body
                        if isinstance(node, ast.ClassDef) for item in node.body
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
            for function in functions:
                assert function in defined, (module, function)
                assert (module, function) not in seen, (module, function)
                seen.add((module, function))
def test_4379_campaigns_cover_the_intake_path_once_and_are_canonical():
    """PR #4379's lanes live in the shared table and never overlap."""
    seen = {}
    for name in ("ckr6-pr4379", "ckr6-pr4379-extended"):
        campaign = c.CAMPAIGNS[name]
        assert set(campaign) == {"positive", "negative"}
        for lane, cfg in campaign.items():
            assert cfg["tests"] and cfg["intent"]
            assert all(p.endswith("__mutmut_*") for p in c.patterns(cfg))
            for module, functions in c.campaign_targets(cfg).items():
                for function in functions:
                    assert (module, function) not in seen, (module, function)
                    seen[(module, function)] = (name, lane)
    service = "agent_os_execution_service.ckr6_production.autonomous_service"
    cli = "agent_os_execution_service.ckr6_production.autonomous_cli"
    assert {
        (cli, "_reconcile_owner_intake"), (cli, "_reconcile_command"),
        (service, "Ckr6AutonomyService.reconcile_owner_intake"),
        (service, "Ckr6AutonomyService.register"),
        (service, "Ckr6AutonomyService.reconcile_registered_pr"),
        (service, "Ckr6AutonomyService.reconcile"),
    } <= set(seen)


# Diagnostic targets: broad whole-function campaigns that stay mutated,
# reported and replayed in CI without gating. Focused targets keep
# their exact historical semantics; a lane with no diagnostic targets
# is unchanged.
_DIAGNOSTIC_CONFIG = {
    "targets": {c.PACKAGE + ".alpha": ["focused_fn"]},
    "diagnostic_targets": {c.PACKAGE + ".beta": ["broad_fn"]},
    "tests": [c.SERVICE + "/tests/test_alpha.py"],
    "intent": "focused gates, diagnostic is classified",
}


def test_diagnostic_targets_split_from_focused_patterns():
    config = json.loads(json.dumps(_DIAGNOSTIC_CONFIG))
    assert c.campaign_targets(config) == config["targets"]
    assert c.diagnostic_targets(config) == config["diagnostic_targets"]
    assert c.patterns(config) == [
        c.PACKAGE + ".alpha.x_focused_fn__mutmut_*"]
    assert c.diagnostic_patterns(config) == [
        c.PACKAGE + ".beta.x_broad_fn__mutmut_*"]
    assert c.all_patterns(config) == c.patterns(config) + c.diagnostic_patterns(config)
    assert c.all_campaign_targets(config) == {
        c.PACKAGE + ".alpha": ["focused_fn"],
        c.PACKAGE + ".beta": ["broad_fn"],
    }
    # Same module, different function: allowed, merged for mutation.
    config["diagnostic_targets"] = {c.PACKAGE + ".alpha": ["Other.method"]}
    assert c.all_campaign_targets(config) == {
        c.PACKAGE + ".alpha": ["focused_fn", "Other.method"]}


def test_no_diagnostic_targets_leaves_lane_unchanged():
    for campaign in c.CAMPAIGNS.values():
        for config in campaign.values():
            if "diagnostic_targets" in config:
                continue
            assert c.diagnostic_targets(config) == {}
            assert c.diagnostic_patterns(config) == []
            assert c.all_patterns(config) == c.patterns(config)
            assert c.all_campaign_targets(config) == c.campaign_targets(config)


@pytest.mark.parametrize("diagnostic", [
    {},  # present but empty: a dropped diagnostic campaign, not a clean lane
    {c.PACKAGE + ".beta": []},
    {c.PACKAGE + ".beta": ["too.deep.qualname"]},
    {c.PACKAGE + ".beta": ["not-an-identifier"]},
    {"other_package.beta": ["broad_fn"]},
    None,
    ["broad_fn"],
])
def test_invalid_diagnostic_manifest_is_rejected(diagnostic):
    config = json.loads(json.dumps(_DIAGNOSTIC_CONFIG))
    config["diagnostic_targets"] = diagnostic
    with pytest.raises(ValueError, match="diagnostic target manifest"):
        c.diagnostic_targets(config)
    # Every focused consumer validates the diagnostic manifest too.
    with pytest.raises(ValueError, match="diagnostic target manifest"):
        c.patterns(config)


def test_focused_diagnostic_overlap_is_rejected():
    config = json.loads(json.dumps(_DIAGNOSTIC_CONFIG))
    config["diagnostic_targets"] = {c.PACKAGE + ".alpha": ["focused_fn"]}
    with pytest.raises(ValueError, match="overlap"):
        c.campaign_targets(config)
    with pytest.raises(ValueError, match="overlap"):
        c.all_patterns(config)


def _diagnostic_scratch(tmp_path):
    scratch = tmp_path / "scratch"
    for module in ("alpha", "beta"):
        source = scratch / "src" / c.PACKAGE / f"{module}.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("def focused_fn():\n    return 1\n", encoding="utf-8")
        service_source = (
            scratch / c.SERVICE / "src" / c.PACKAGE / f"{module}.py")
        service_source.parent.mkdir(parents=True, exist_ok=True)
        service_source.write_text(source.read_text(encoding="utf-8"),
                                  encoding="utf-8")
    test = scratch / c.SERVICE / "tests" / "test_alpha.py"
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_text("def test_alpha():\n    assert True\n", encoding="utf-8")
    (scratch / "pyproject.toml").write_text("[project]\nname='x'\n",
                                            encoding="utf-8")
    return scratch


def test_prepare_mutates_focused_and_diagnostic_targets(tmp_path, monkeypatch):
    scratch = _diagnostic_scratch(tmp_path)
    evidence = tmp_path / "evidence"
    monkeypatch.setitem(c.CAMPAIGNS, "test-diagnostic", {
        "positive": json.loads(json.dumps(_DIAGNOSTIC_CONFIG)),
        "negative": json.loads(json.dumps(_DIAGNOSTIC_CONFIG)),
    })
    c.prepare("positive", scratch, evidence, campaign="test-diagnostic")

    # targets.txt feeds mutmut directly: plain patterns, both scopes.
    assert (evidence / "targets.txt").read_text().splitlines() == [
        c.PACKAGE + ".alpha.x_focused_fn__mutmut_*",
        c.PACKAGE + ".beta.x_broad_fn__mutmut_*",
    ]
    selection = json.loads((evidence / "selection.json").read_text())
    assert selection["targets"] == _DIAGNOSTIC_CONFIG["targets"]
    assert selection["diagnostic_targets"] == _DIAGNOSTIC_CONFIG["diagnostic_targets"]
    pyproject = (scratch / "pyproject.toml").read_text()
    assert 'only_mutate = ["src/' + c.PACKAGE + '/alpha.py", "src/' \
        + c.PACKAGE + '/beta.py"]' in pyproject
    # The import guard proves diagnostic instrumentation too, even
    # though the workflow env carries only the focused manifest.
    guard = (scratch / "src" / "qa_mutation_import_guard.py").read_text()
    assert 'DIAGNOSTIC_TARGETS = {"' + c.PACKAGE + '.beta": ["broad_fn"]}' in guard


def _fake_report_run(results):
    def run(command, **kwargs):
        if command[:2] == ["mutmut", "results"]:
            return types.SimpleNamespace(returncode=0, stdout=results, stderr="")
        if command[:2] == ["mutmut", "export-cicd-stats"]:
            # Mimic the exporter as well as the textual inventory. The report
            # intentionally rejects missing or truncated generated statistics.
            statuses = [
                line.strip().partition(": ")[2]
                for line in results.splitlines() if "__mutmut_" in line
            ]
            stats_file = Path("mutants/mutmut-cicd-stats.json")
            stats_file.parent.mkdir(parents=True, exist_ok=True)
            stats_file.write_text(json.dumps({
                "total": len(statuses),
                "killed": statuses.count("killed"),
                "survived": statuses.count("survived"),
            }), encoding="utf-8")
        if command[:2] == ["mutmut", "show"]:
            return types.SimpleNamespace(
                returncode=0, stdout=f"diff for {command[2]}\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def test_report_classifies_focused_and_diagnostic_separately(tmp_path, monkeypatch):
    (tmp_path / "selection.json").write_text(
        json.dumps(_DIAGNOSTIC_CONFIG), encoding="utf-8")
    alpha = c.PACKAGE + ".alpha.x_focused_fn__mutmut_"
    beta = c.PACKAGE + ".beta.x_broad_fn__mutmut_"
    results = "\n".join([
        f"    {alpha}1: killed",
        f"    {alpha}2: survived",
        f"    {beta}1: killed",
        f"    {beta}2: survived",
        f"    {beta}3: survived",
        "    other.x_unscoped__mutmut_1: not checked",
    ]) + "\n"
    monkeypatch.setattr(c.subprocess, "run", _fake_report_run(results))
    monkeypatch.chdir(tmp_path)
    c.report(tmp_path)

    summary = json.loads((tmp_path / "summary.json").read_text())
    # Existing fields keep focused semantics.
    assert summary["states"] == {"killed": 1, "survived": 1}
    assert summary["findings"] == [alpha + "2"]
    assert summary["reported_target_results"] == 2
    assert summary["modules"] == [c.PACKAGE + ".alpha"]
    assert summary["diagnostic_states"] == {"killed": 1, "survived": 2}
    assert summary["diagnostic_findings"] == [beta + "2", beta + "3"]
    assert summary["diagnostic_reported_target_results"] == 3
    assert summary["diagnostic_modules"] == [c.PACKAGE + ".beta"]
    assert "not harmless" in summary["classification"]

    diffs = (tmp_path / "finding-diffs.txt").read_text()
    assert f"=== focused: {alpha}2 ===" in diffs
    assert f"=== diagnostic: {beta}2 ===" in diffs
    sectioned = (tmp_path / "results.txt").read_text()
    assert sectioned.index("# focused targets") \
        < sectioned.index(alpha + "1") \
        < sectioned.index("# diagnostic targets") \
        < sectioned.index(beta + "1") \
        < sectioned.index("# other targets")


def test_report_without_diagnostic_targets_is_unchanged(tmp_path, monkeypatch):
    config = {key: value for key, value in _DIAGNOSTIC_CONFIG.items()
              if key != "diagnostic_targets"}
    (tmp_path / "selection.json").write_text(json.dumps(config), encoding="utf-8")
    alpha = c.PACKAGE + ".alpha.x_focused_fn__mutmut_"
    results = f"    {alpha}1: killed\n    {alpha}2: survived\n"
    monkeypatch.setattr(c.subprocess, "run", _fake_report_run(results))
    monkeypatch.chdir(tmp_path)
    c.report(tmp_path)

    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["states"] == {"killed": 1, "survived": 1}
    assert not any(key.startswith("diagnostic") for key in summary)
    assert "classification" not in summary
    assert (tmp_path / "results.txt").read_text() == results
    assert f"=== {alpha}2 ===" in (tmp_path / "finding-diffs.txt").read_text()


def _replay_fixture(tmp_path, findings, diagnostic_findings):
    scratch = _diagnostic_scratch(tmp_path)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "selection.json").write_text(
        json.dumps(_DIAGNOSTIC_CONFIG), encoding="utf-8")
    (evidence / "summary.json").write_text(json.dumps({
        "findings": findings,
        "diagnostic_findings": diagnostic_findings,
    }), encoding="utf-8")

    def run(command, **kwargs):
        if command[:2] == ["mutmut", "apply"]:
            module = "alpha" if ".alpha." in command[2] else "beta"
            target = scratch / "src" / c.PACKAGE / f"{module}.py"
            target.write_text("# mutant applied\n", encoding="utf-8")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        # Baseline and every mutant run pass: direct survivors.
        return types.SimpleNamespace(returncode=0, stdout="ok", stderr="")
    return scratch, evidence, run


def test_replay_gates_focused_only_and_records_diagnostic(tmp_path, monkeypatch):
    alpha = c.PACKAGE + ".alpha.x_focused_fn__mutmut_2"
    beta = c.PACKAGE + ".beta.x_broad_fn__mutmut_2"
    scratch, evidence, run = _replay_fixture(tmp_path, [alpha], [beta])
    monkeypatch.setattr(c.subprocess, "run", run)
    with pytest.raises(ValueError, match="1 scoped survivors"):
        c.replay(evidence, scratch)
    record = json.loads((evidence / "direct-survivor-replay.json").read_text())
    assert [(row["name"], row["scope"], row["status"]) for row in record["results"]] == [
        (alpha, "focused", "DIRECT_SURVIVED"),
        (beta, "diagnostic", "DIRECT_SURVIVED"),
    ]
    assert record["diagnostic_survivors"] == [beta]
    assert "not harmless" in record["classification"]


def test_replay_diagnostic_survivors_never_raise(tmp_path, monkeypatch):
    beta = c.PACKAGE + ".beta.x_broad_fn__mutmut_2"
    scratch, evidence, run = _replay_fixture(tmp_path, [], [beta])
    monkeypatch.setattr(c.subprocess, "run", run)
    c.replay(evidence, scratch)  # recorded, not gating
    record = json.loads((evidence / "direct-survivor-replay.json").read_text())
    assert record["diagnostic_survivors"] == [beta]
    assert record["results"][0]["status"] == "DIRECT_SURVIVED"


def test_pr4441_focused_gate_and_diagnostic_campaigns_are_exact():
    """Corrected behavior gates; broad spawn/verify stay diagnostic."""
    campaign = c.CAMPAIGNS["ckr6-pr4441"]
    host = c.PACKAGE + ".ckr6_production.host"
    journal = c.PACKAGE + ".ckr6_production.journal"
    positive, negative = campaign["positive"], campaign["negative"]
    assert c.campaign_targets(positive) == {
        c.PACKAGE + ".ckr6_task_start": ["_assessed_no_match", "_no_relevant_signal"],
        host: ["TrustedCoderHost.preflight_verdict"],
        c.PACKAGE + ".ckr6_actions_prewrite": ["prewrite_decision"],
        c.PACKAGE + ".ckr6_mutation_gate": ["recheck_mutation_boundary"],
        journal: ["FileTaskRequestJournal.release_startup_worker"],
    }
    assert c.campaign_targets(negative) == {
        host: ["TrustedCoderHost._require_preflight",
               "TrustedCoderHost._verify_current",
               "TrustedCoderHost._record_learning"],
        c.PACKAGE + ".ckr6_actions_prewrite": ["prewrite_decision"],
        c.PACKAGE + ".ckr6_mutation_gate": ["recheck_mutation_boundary"],
        journal: ["FileTaskRequestJournal.release_startup_worker"],
    }
    assert c.diagnostic_targets(positive) == {
        host: ["TrustedCoderHost.spawn_worker"]}
    assert c.diagnostic_targets(negative) == {
        host: ["TrustedCoderHost.spawn_worker"],
        c.PACKAGE + ".ckr6_producer_verification": ["verify_producer"],
    }
    for config in (positive, negative):
        assert c.SERVICE + "/tests/test_ckr6_mutation_gate.py" in config["tests"]
        # Exact-source replay cannot run under mutmut instrumentation;
        # it is covered by focused QA/baseline, never the lane baseline.
        assert c.SERVICE + "/tests/test_ckr6_prewrite_mutation_replay.py" \
            not in config["tests"]
        assert "diagnostic" in config["intent"]


def test_pr4453_both_mutmut_lanes_cover_verified_retrieval_seams_without_gaps():
    """All targeted mutations are real, disjoint, and fail on survivors."""
    campaign = c.CAMPAIGNS["ckr6-pr4453"]
    module = c.PACKAGE + ".ckr6_github_bridge"
    assert set(campaign) == {"positive", "negative"}
    positive = c.campaign_targets(campaign["positive"])[module]
    negative = c.campaign_targets(campaign["negative"])[module]
    expected_positive = [
        "retrieval_diagnostics_projection", "_record_diagnostics",
        "_execute_with_read_route", "write_retrieval_diagnostics_summary",
        "write_retrieval_diagnostics_artifact",
    ]
    expected_negative = [
        "_exportable_retrieval_diagnostics", "_verified_issue_start_pr_context",
        "main",
    ]
    evidence_module = c.PACKAGE + ".ckr6_card_evidence"
    expected_evidence = [
        "build_issue_scope_projection", "_changed_review_targets",
        "_changed_definitions",
    ]
    assert positive == expected_positive
    assert negative == expected_negative
    assert c.campaign_targets(campaign["negative"])[evidence_module] == expected_evidence
    assert set(positive).isdisjoint(negative)
    for selected_module, functions in (
        (module, positive + negative),
        (evidence_module, expected_evidence),
    ):
        assert len(functions) == len(set(functions)), "Mutation targets duplicated"
        assert set(functions) <= set(_ast_function_and_method_names(
            selected_module.rsplit(".", 1)[-1]
        ))
    for lane in ("positive", "negative"):
        config = campaign[lane]
        assert c.diagnostic_targets(config) == {}
        assert config["verify_killed"] is True
        assert config["tests"]
        assert all(Path(path).is_file() for path in config["tests"])
        assert len(c.patterns(config)) == sum(map(len, c.campaign_targets(config).values()))
        assert all(pattern.endswith("__mutmut_*") for pattern in c.patterns(config))
        assert "test_ckr6_retrieval_diagnostics.py" in " ".join(config["tests"])
        with pytest.raises(ValueError, match="unverified state"):
            c.classify_results([
                c.patterns(config)[0].replace("*", "1") + ": killed",
                c.patterns(config)[0].replace("*", "2") + ": skipped",
            ], c.patterns(config))


@pytest.mark.parametrize("code,log,xml,expected", [
    (0, "", '<testsuite><testcase name="ok"/></testsuite>', "DIRECT_SURVIVED"),
    (1, "FAILED test_case", '<testsuite><testcase name="x"><failure/></testcase></testsuite>', "DIRECT_TEST_FAILURE"),
    (1, "INTERNALERROR", '<testsuite><testcase name="x"><failure/></testcase></testsuite>', "REPLAY_INFRA_FAILURE"),
    (2, "collection failed", '<testsuite><testcase name="x"><error/></testcase></testsuite>', "REPLAY_INFRA_FAILURE"),
    (1, "FAILED test_case", '<testsuite><testcase name="x"><error/></testcase></testsuite>', "REPLAY_INFRA_FAILURE"),
    (1, "failure without junit", None, "REPLAY_INFRA_FAILURE"),
])
def test_4453_direct_kill_proof_requires_junit_failure(tmp_path, code, log, xml, expected):
    path = tmp_path / "mutation.xml"
    if xml is not None:
        path.write_text(xml)
    assert c._classify_direct_pytest(code, log, path) == expected


def test_4453_mutation_scope_includes_read_count_cli_and_ast_provenance():
    campaign = c.CAMPAIGNS["ckr6-pr4453"]
    positive = campaign["positive"]
    negative = campaign["negative"]
    bridge = "agent_os_execution_service.ckr6_github_bridge"
    card = "agent_os_execution_service.ckr6_card_evidence"
    assert {"_execute_with_read_route", "write_retrieval_diagnostics_summary",
            "write_retrieval_diagnostics_artifact"} <= set(positive["targets"][bridge])
    assert "main" in negative["targets"][bridge]
    assert {"build_issue_scope_projection", "_changed_review_targets",
            "_changed_definitions"} <= set(negative["targets"][card])
    assert positive["verify_killed"] is True
    assert negative["verify_killed"] is True
    assert set(positive["tests"]) and set(negative["tests"])
    for lane in campaign.values():
        assert lane.get("replay_pytest_args") == [
            "-k", "not test_workflow_installs_repository_local_agent_os_runtime_graph_before_ckr6"
        ]


def test_4455_verified_kills_are_not_reclassified_as_survivors():
    """The final focused-survivor gate must exclude independently verified kills.

    A zero-survivor run with hundreds of successful assertion-kill replays
    must not fail merely because each replay produced a result row.
    """
    from pathlib import Path
    source = Path(c.__file__).read_text(encoding="utf-8")
    assert 'row.get("classification") != "kill"' in source
    assert 'row_scope = {"scope": scope} if (diagnostic or scope == "kill") else {}' in source
    assert 'confirmed != len(audited_kills)' in source

def test_phase2_pr4454_history_campaign_exhaustively_mutates_every_function():
    """Two disjoint, wholly gating lanes partition the new module by AST."""
    module = c.PR_HISTORY_MODULE
    source = (Path(__file__).resolve().parents[2] / c.PR_HISTORY_SERVICE
              / "src/agent_memory_context_manager/pr_history_index.py")
    tree = ast.parse(source.read_text(encoding="utf-8"))
    expected = {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    campaign = c.CAMPAIGNS["pr-history-4454"]
    assert set(campaign) == {"positive", "negative"}
    seen = set()
    for lane in ("positive", "negative"):
        config = campaign[lane]
        assert c.campaign_targets(config) == {module: config["targets"][module]}
        assert c.diagnostic_targets(config) == {}
        assert config["tests"] == [
            "tests/quality_ci/test_pr_history_index_mutation.py",
        ]
        assert (Path(__file__).resolve().parents[2] / config["tests"][0]).is_file()
        functions = config["targets"][module]
        assert len(functions) == len(set(functions))
        assert not (seen & set(functions))
        seen.update(functions)
        assert len(c.patterns(config)) == len(functions)
    assert seen == expected, (sorted(seen - expected), sorted(expected - seen))


def test_phase2_pr4454_mutation_gate_rejects_survivors_and_unverified_status():
    cfg = c.CAMPAIGNS["pr-history-4454"]["positive"]
    first = c.patterns(cfg)[0]
    killed = first.replace("*", "1")
    survived = first.replace("*", "2")
    # The harness must never silently classify surviving mutants as success.
    counts, findings = c.classify_results(
        [killed + ": killed", survived + ": survived"],
        [first],
    )
    assert counts == {"killed": 1, "survived": 1}
    assert findings == [survived]
    for message in ("skipped", "timeout", "no tests found"):
        with pytest.raises(ValueError, match="unverified state"):
            c.classify_results([killed + ": killed", survived + ": " + message], [first])



def test_generated_mutant_inventory_rejects_truncation_duplicates_and_unknown_states():
    import pytest
    from scripts.quality_ci import mutmut_campaign as campaign

    prefix = "agent_memory_context_manager.semantic_discovery_shadow.x__validate_hint__mutmut_"
    valid = [prefix + "1: killed", prefix + "2: not checked"]
    assert campaign.verify_complete_mutant_inventory(valid, {"total": 2, "killed": 1}) == 2
    for invalid, stats in (
        (valid[:1], {"total": 2}),
        (valid + [valid[0]], {"total": 3}),
        ([prefix + "1: suspiciously green"], {"total": 1}),
        (valid, {"total": 0}),
        (valid, {"total": 2, "killed": 3}),
    ):
        with pytest.raises(ValueError, match="Campaign incomplete"):
            campaign.verify_complete_mutant_inventory(invalid, stats)


def test_pr4466_mutation_scope_exhausts_private_handoff_module():
    module = c.PACKAGE + '.ckr6_private_github_handoff'
    source = (Path(__file__).resolve().parents[2] / c.SERVICE
              / 'src/agent_os_execution_service/ckr6_private_github_handoff.py')
    parsed = ast.parse(source.read_text(encoding='utf-8'))
    expected = {node.name for node in parsed.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    campaign = c.CAMPAIGNS['ckr6-pr4466']
    assert set(campaign) == {'positive', 'negative'}
    found = set()
    for lane in ('positive', 'negative'):
        config = campaign[lane]
        assert c.diagnostic_targets(config) == {}
        assert c.campaign_targets(config) == {module: config['targets'][module]}
        funcs = config['targets'][module]
        assert len(funcs) == len(set(funcs))
        assert not set(funcs) & found
        found.update(funcs)
        assert len(c.patterns(config)) == len(funcs)
    # F6: functions added to this module by PR #4467 are gated by the
    # ckr6-pr4467 lanes (or explicitly excluded there with a reason);
    # completeness is over the union, so no function escapes either gate.
    for lane in ('positive', 'negative'):
        for name in c.CAMPAIGNS['ckr6-pr4467'][lane]['targets'].get(module, []):
            if '.' not in name:
                found.add(name)
    for name in c.PR4467_MUTATION_EXCLUSIONS.get(module, {}):
        if '.' not in name:
            found.add(name)
    assert found == expected, (sorted(found - expected), sorted(expected - found))


def test_incomplete_mutation_triage_preserves_survivors_and_timeouts(tmp_path, monkeypatch):
    """A failed gate must still emit complete, correctly scoped evidence."""
    alpha = c.PACKAGE + ".alpha.x_focused_fn__mutmut_"
    beta = c.PACKAGE + ".beta.x_broad_fn__mutmut_"
    lines = [
        f"{alpha}1: killed",
        f"{alpha}2: survived",
        f"{alpha}3: timeout",
        f"{alpha}4: not checked",
        f"{beta}1: survived",
        f"{beta}2: skipped",
        "other.x_unscoped__mutmut_1: not checked",
    ]
    seen = []
    def fake_show(command, **kwargs):
        assert command[:2] == ["mutmut", "show"]
        seen.append(command[2])
        return types.SimpleNamespace(stdout=f"diff for {command[2]}\n")
    monkeypatch.setattr(c.subprocess, "run", fake_show)
    c.capture_mutation_triage(tmp_path, lines, _DIAGNOSTIC_CONFIG)
    result = json.loads((tmp_path / "mutation-triage.json").read_text())
    assert result["focused_survivors"] == [alpha + "2"]
    assert result["diagnostic_survivors"] == [beta + "1"]
    assert result["unverified"] == [
        {"scope": "focused", "mutant": alpha + "3", "state": "timeout"},
        {"scope": "focused", "mutant": alpha + "4", "state": "not checked"},
        {"scope": "diagnostic", "mutant": beta + "2", "state": "skipped"},
    ]
    assert seen == [alpha + "2", beta + "1"]
    diffs = (tmp_path / "finding-diffs.txt").read_text()
    assert f"=== focused: {alpha}2 ===" in diffs
    assert f"=== diagnostic: {beta}1 ===" in diffs
    with pytest.raises(ValueError, match="unverified state"):
        c.classify_results(lines, c.patterns(_DIAGNOSTIC_CONFIG))


def test_incomplete_report_emits_triage_without_success_summary(tmp_path, monkeypatch):
    config = {key: value for key, value in _DIAGNOSTIC_CONFIG.items()
              if key != "diagnostic_targets"}
    (tmp_path / "selection.json").write_text(json.dumps(config))
    alpha = c.PACKAGE + ".alpha.x_focused_fn__mutmut_"
    results = f"{alpha}1: killed\n{alpha}2: survived\n{alpha}3: timeout\n"
    monkeypatch.setattr(c.subprocess, "run", _fake_report_run(results))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="unverified state"):
        c.report(tmp_path)
    triage = json.loads((tmp_path / "mutation-triage.json").read_text())
    assert triage["focused_survivors"] == [alpha + "2"]
    assert triage["unverified"] == [
        {"scope": "focused", "mutant": alpha + "3", "state": "timeout"}]
    assert not (tmp_path / "summary.json").exists()
    assert f"=== {alpha}2 ===" in (tmp_path / "finding-diffs.txt").read_text()


def _ast_functions(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
        elif isinstance(node, ast.ClassDef):
            names.extend(
                f"{node.name}.{item.name}" for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)))
    return names


def _lane_targets(campaign):
    targets = {}
    for lane in c.CAMPAIGNS[campaign].values():
        for module, functions in c.campaign_targets(lane).items():
            targets.setdefault(module, []).extend(functions)
    return targets


def test_pr4478_signed_receipt_mutation_scope_is_complete():
    """CI positive/negative lanes exhaustively partition actual new functions."""
    root = Path(__file__).resolve().parents[2]
    module = c.PACKAGE + ".ckr6_signed_receipt_transport"
    targets = _lane_targets("ckr6-pr4478")
    assert set(targets) == {module}
    funcs = targets[module]
    actual = _ast_functions(
        root / c.SERVICE / "src/agent_os_execution_service/ckr6_signed_receipt_transport.py"
    )
    assert len(funcs) == len(set(funcs))
    assert set(funcs) == set(actual), (
        sorted(set(actual) - set(funcs)), sorted(set(funcs) - set(actual))
    )
    cohort = c.CAMPAIGNS["ckr6-pr4478"]
    assert set(cohort) == {"positive", "negative"}
    assert set(cohort["positive"]["targets"][module]).isdisjoint(
        cohort["negative"]["targets"][module]
    )
    for lane in cohort.values():
        assert lane["tests"] == [
            c.SERVICE + "/tests/test_ckr6_signed_receipt_transport.py"
        ]
        assert c.patterns(lane)


def test_pr4467_mutation_scope_is_complete():
    """F6: every function in scope is targeted or explicitly excluded.

    A new function in a scope module fails this test until it is assigned
    to a lane or added to PR4467_MUTATION_EXCLUSIONS with a reason; a
    stale exclusion (function gone, or also targeted) also fails.
    """
    root = Path(__file__).resolve().parents[2]
    targets = _lane_targets("ckr6-pr4467")
    for module, relative in c.PR4467_SCOPE_MODULES.items():
        functions = _ast_functions(root / relative)
        targeted = targets.get(module, [])
        excluded = c.PR4467_MUTATION_EXCLUSIONS.get(module, {})
        assert len(targeted) == len(set(targeted)), module
        assert not set(targeted) & set(excluded), module
        assert set(functions) == set(targeted) | set(excluded), (
            module,
            sorted(set(functions) - set(targeted) - set(excluded)),
            sorted((set(targeted) | set(excluded)) - set(functions)),
        )
        assert all(isinstance(reason, str) and reason.strip()
                   for reason in excluded.values())
    # No scope module may be dropped from the registry silently.
    assert set(targets) <= set(c.PR4467_SCOPE_MODULES)
    for lane in c.CAMPAIGNS["ckr6-pr4467"].values():
        assert lane["verify_killed"] is True


def test_independent_ckr6_boundary_and_provenance_scopes():
    criterion = c.CAMPAIGNS["ckr6-criterion-boundary"]
    receipt = c.CAMPAIGNS["ckr6-receipt-provenance"]
    assert set(criterion) == set(receipt) == {"positive", "negative"}
    assert c.campaign_targets(criterion["positive"]) == {
        "agent_os_execution_service.ckr6_production.autonomous_producer":
            ["_criterion_hint_groups"],
    }
    assert c.campaign_targets(criterion["negative"]) == {
        "agent_memory_context_manager.coding_knowledge_selection": ["_hint_tokens"],
    }
    assert c.campaign_targets(receipt["positive"]) == {
        "agent_os_execution_service.ckr6_producer_verification": ["verify_producer"],
    }
    assert c.campaign_targets(receipt["negative"]) == {
        "scripts.agent_os_architecture_receipts": ["receipt_for_run"],
    }
    for campaign in (criterion, receipt):
        for lane in campaign.values():
            assert lane["verify_killed"] is True
            assert not c.diagnostic_targets(lane)



def test_architecture_receipt_mutmut_uses_actual_root_scripts_package(tmp_path):
    import tomllib

    root = tmp_path / "checkout"
    (root / "src").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "tests").mkdir()
    (root / "scripts/agent_os_architecture_receipts.py").write_text(
        "def receipt_for_run(run):\n    return run\n", encoding="utf-8"
    )
    (root / "tests/test_agent_os_architecture_receipts.py").write_text(
        "def test_receipt(): assert True\n", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text('[project]\nname = "scope-check"\nversion = "0.0.1"\n')
    evidence = tmp_path / "evidence"
    c.prepare("negative", root, evidence, campaign="ckr6-receipt-provenance")
    data = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["mutmut"]
    assert data["source_paths"] == ["src/", "scripts/"]
    assert data["only_mutate"] == ["scripts/agent_os_architecture_receipts.py"]
    assert "scripts" not in data["also_copy"]
    assert c.module_source("scripts.agent_os_architecture_receipts") == (
        "scripts/agent_os_architecture_receipts.py"
    )
    assert "not module_name.startswith(\"scripts.\")" in c.IMPORT_GUARD
    assert (root / "src/qa_mutation_import_guard.py").is_file()


def test_production_selector_scope_targets_canonical_layers():
    campaign = c.CAMPAIGNS["ckr6-production-selector"]
    assert set(campaign) == {"positive", "negative"}
    targets = _lane_targets("ckr6-production-selector")
    assert set(targets) == {
        "agent_memory_context_manager.coding_knowledge_selection",
        "agent_memory_context_manager.lesson_retrieval_orchestrator",
        "agent_os_execution_service.issue_start_lesson_preflight",
    }
    for lane in campaign.values():
        assert lane["verify_killed"] is True
        assert not c.diagnostic_targets(lane)


def test_semantic_phase5_mutation_scope_is_complete():
    """F6/F7: both semantic modules are fully targeted, no exclusions."""
    root = Path(__file__).resolve().parents[2]
    targets = _lane_targets("semantic-phase5-shadow")
    assert set(targets) == set(c.SEMANTIC_PHASE5_SCOPE_MODULES)
    for module, relative in c.SEMANTIC_PHASE5_SCOPE_MODULES.items():
        functions = _ast_functions(root / relative)
        assert sorted(targets[module]) == sorted(functions), module


def _shard_evidence(tmp_path, lane="positive", shards=4, head="a" * 40):
    """Simulated complete sharded evidence for the ckr6-pr4467 lane."""
    config = dict(c.CAMPAIGNS["ckr6-pr4467"][lane])
    config["campaign"] = "ckr6-pr4467"
    config["targets"] = c.campaign_targets(config)
    directories = []
    for shard in range(shards):
        directory = tmp_path / f"shard-{shard}"
        directory.mkdir()
        (directory / "selection.json").write_text(json.dumps(config))
        c.apply_shard(directory, shard, shards)
        killed = shard + 2
        rows = [{"name": f"m.x_fn__mutmut_{shard}_{i}",
                 "classification": "kill", "status": "DIRECT_TEST_FAILURE",
                 "exit_code": 1} for i in range(killed)]
        (directory / "summary.json").write_text(json.dumps({
            "head": head, "lane": lane, "campaign": "ckr6-pr4467",
            "states": {"killed": killed}, "findings": [],
            "reported_target_results": killed,
            "independently_verified_assertion_kills": killed,
            "independent_kill_replay_total": killed}))
        (directory / "direct-survivor-replay.json").write_text(json.dumps({
            "head": head, "lane": lane, "campaign": "ckr6-pr4467",
            "results": rows}))
        directories.append(directory)
    return directories


def test_shard_selection_partitions_lane_targets_exactly():
    for lane in ("positive", "negative"):
        config = dict(c.CAMPAIGNS["ckr6-pr4467"][lane])
        config["targets"] = c.campaign_targets(config)
        union = {}
        for shard in range(4):
            trimmed = c.shard_selection(config, shard, 4)
            assert c.campaign_targets(trimmed)
            for module, functions in c.campaign_targets(trimmed).items():
                assert not set(functions) & set(union.get(module, []))
                union.setdefault(module, []).extend(functions)
        assert {m: sorted(f) for m, f in union.items()} == {
            m: sorted(f) for m, f in c.campaign_targets(config).items()}
    with pytest.raises(ValueError, match="Invalid mutation shard"):
        c.shard_selection(config, 4, 4)


def test_merge_shards_accepts_complete_exact_head_evidence(tmp_path):
    directories = _shard_evidence(tmp_path)
    merged = c.merge_shards(directories, expected_head="a" * 40,
                            lane="positive", campaign="ckr6-pr4467", shards=4)
    assert merged == {
        "head": "a" * 40, "lane": "positive", "campaign": "ckr6-pr4467",
        "shards": 4, "states": {"killed": 14},
        "reported_target_results": 14,
        "independently_verified_assertion_kills": 14,
        "unique_kill_rows": 14}


@pytest.mark.parametrize("damage", [
    "missing-shard", "duplicate-shard", "survivor", "duplicate-row",
    "head-mismatch", "unverified-row", "dropped-target", "empty-name-row",
    "nonkill-row", "within-shard-duplicate-row",
])
def test_merge_shards_fails_closed_on_incomplete_evidence(tmp_path, damage):
    directories = _shard_evidence(tmp_path)
    if damage == "missing-shard":
        directories = directories[:3]
    elif damage == "duplicate-shard":
        (directories[3] / "shard.json").write_text(
            json.dumps({"shard": 0, "shards": 4}))
    elif damage == "survivor":
        summary = json.loads((directories[0] / "summary.json").read_text())
        summary["states"] = {"killed": 2, "survived": 1}
        (directories[0] / "summary.json").write_text(json.dumps(summary))
    elif damage == "duplicate-row":
        replay = json.loads(
            (directories[1] / "direct-survivor-replay.json").read_text())
        replay["results"][0]["name"] = "m.x_fn__mutmut_0_0"
        (directories[1] / "direct-survivor-replay.json").write_text(
            json.dumps(replay))
    elif damage == "head-mismatch":
        summary = json.loads((directories[2] / "summary.json").read_text())
        summary["head"] = "b" * 40
        (directories[2] / "summary.json").write_text(json.dumps(summary))
    elif damage == "unverified-row":
        replay = json.loads(
            (directories[0] / "direct-survivor-replay.json").read_text())
        replay["results"][0]["status"] = "DIRECT_SURVIVED"
        (directories[0] / "direct-survivor-replay.json").write_text(
            json.dumps(replay))
    elif damage in ("empty-name-row", "nonkill-row", "within-shard-duplicate-row"):
        replay = json.loads(
            (directories[0] / "direct-survivor-replay.json").read_text())
        if damage == "empty-name-row":
            replay["results"][0]["name"] = ""
        elif damage == "nonkill-row":
            replay["results"][0]["classification"] = "survived"
        else:
            replay["results"][1]["name"] = replay["results"][0]["name"]
        (directories[0] / "direct-survivor-replay.json").write_text(
            json.dumps(replay))
    elif damage == "dropped-target":
        trimmed = json.loads((directories[0] / "selection.json").read_text())
        module = sorted(trimmed["targets"])[0]
        trimmed["targets"][module] = trimmed["targets"][module][1:]
        if not trimmed["targets"][module]:
            del trimmed["targets"][module]
        (directories[0] / "selection.json").write_text(json.dumps(trimmed))
    expected = {
        "missing-shard": "Mutation shard merge: incomplete shard set",
        "duplicate-shard": "Mutation shard merge: duplicate or invalid shard",
        "survivor": "Mutation shard merge: incomplete kill evidence",
        "duplicate-row": "Mutation shard merge: unverified or duplicate kill row",
        "head-mismatch": "Mutation shard merge: head/lane/campaign mismatch",
        "unverified-row": "Mutation shard merge: unverified or duplicate kill row",
        "dropped-target": "Mutation shard merge: shard selection mismatch",
        "empty-name-row": "Mutation shard merge: unverified or duplicate kill row",
        "nonkill-row": "Mutation shard merge: unverified or duplicate kill row",
        "within-shard-duplicate-row": "Mutation shard merge: unverified or duplicate kill row",
    }[damage]
    with pytest.raises(ValueError) as refused:
        c.merge_shards(directories, expected_head="a" * 40, lane="positive",
                       campaign="ckr6-pr4467", shards=4)
    assert str(refused.value) == expected


def _survivor_inventory(tmp_path):
    config = dict(c.CAMPAIGNS["ckr6-pr4467"]["negative"])
    config["campaign"] = "ckr6-pr4467"
    config["targets"] = c.campaign_targets(config)
    module, functions = sorted(config["targets"].items())[0]
    pattern = c._target_patterns({module: [functions[0]]})[0]
    names = [pattern.replace("*", str(i)) for i in (1, 2, 3, 4)]
    record = {"campaign": "ckr6-pr4467", "source_head": "b" * 40,
              "lanes": {"negative": {
                  "survivors": names,
                  "equivalents": {names[3]: "unreachable branch"}}}}
    inventory = tmp_path / "survivors.json"
    inventory.write_text(json.dumps(record))
    directories = []
    for shard in range(2):
        directory = tmp_path / f"survivor-shard-{shard}"
        directory.mkdir()
        (directory / "selection.json").write_text(json.dumps(config))
        c.apply_survivors(directory, inventory, "negative", shard, 2)
        shard_names = [n for i, n in enumerate(sorted(names)) if i % 2 == shard]
        killed = [n for n in shard_names if n != names[3]]
        survived = [n for n in shard_names if n == names[3]]
        (directory / "summary.json").write_text(json.dumps({
            "head": "a" * 40, "lane": "negative", "campaign": "ckr6-pr4467",
            "states": {"killed": len(killed),
                       **({"survived": len(survived)} if survived else {})},
            "findings": survived,
            "reported_target_results": len(shard_names),
            "independently_verified_assertion_kills": len(killed),
            "independent_kill_replay_total": len(killed)}))
        (directory / "direct-survivor-replay.json").write_text(json.dumps({
            "head": "a" * 40, "lane": "negative", "campaign": "ckr6-pr4467",
            "results": [{"name": n, "classification": "kill",
                         "status": "DIRECT_TEST_FAILURE", "exit_code": 1}
                        for n in killed]}))
        directories.append(directory)
    return inventory, directories, names


def test_survivor_targeting_partitions_exact_mutants(tmp_path):
    inventory, directories, names = _survivor_inventory(tmp_path)
    targeted = []
    for directory in directories:
        targeted += (directory / "targets.txt").read_text().splitlines()
    assert sorted(targeted) == sorted(names)
    merged = c.merge_survivors(
        directories, expected_head="a" * 40, lane="negative",
        campaign="ckr6-pr4467", shards=2, survivors_file=inventory)
    assert merged["targeted"] == 4 and merged["killed"] == 3
    assert merged["survived_equivalent"] == 1
    assert merged["unclassified_survivors"] == 0


@pytest.mark.parametrize("damage,expected", [
    ("missing-shard", "Survivor merge: incomplete shard set"),
    ("duplicate-shard", "Survivor merge: duplicate or invalid shard"),
    ("selection", "Survivor merge: shard selection mismatch"),
    ("head-mismatch", "Survivor merge: head/lane/campaign mismatch"),
    ("unverified-row", "Survivor merge: unverified or duplicate kill row"),
    ("within-shard-duplicate-row", "Survivor merge: unverified or duplicate kill row"),
])
def test_survivor_merge_fails_closed_with_exact_refusal(tmp_path, damage, expected):
    inventory, directories, _names = _survivor_inventory(tmp_path)
    if damage == "missing-shard":
        directories = directories[:1]
    elif damage == "duplicate-shard":
        (directories[1] / "shard.json").write_text(json.dumps({"shard": 0, "shards": 2}))
    elif damage == "selection":
        selection = json.loads((directories[0] / "survivor-selection.json").read_text())
        selection["names"] = []
        (directories[0] / "survivor-selection.json").write_text(json.dumps(selection))
    elif damage == "head-mismatch":
        summary = json.loads((directories[0] / "summary.json").read_text())
        summary["head"] = "b" * 40
        (directories[0] / "summary.json").write_text(json.dumps(summary))
    else:
        replay = json.loads((directories[0] / "direct-survivor-replay.json").read_text())
        if damage == "within-shard-duplicate-row":
            replay["results"][1] = dict(replay["results"][0])
        else:
            replay["results"][0]["status"] = "DIRECT_SURVIVED"
        (directories[0] / "direct-survivor-replay.json").write_text(json.dumps(replay))
    with pytest.raises(ValueError) as refused:
        c.merge_survivors(
            directories, expected_head="a" * 40, lane="negative",
            campaign="ckr6-pr4467", shards=2, survivors_file=inventory)
    assert str(refused.value) == expected


def test_survivor_merge_refuses_unclassified_survivor(tmp_path):
    inventory, directories, names = _survivor_inventory(tmp_path)
    record = json.loads(inventory.read_text())
    record["lanes"]["negative"]["equivalents"] = {}
    inventory.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="unclassified survivors"):
        c.merge_survivors(
            directories, expected_head="a" * 40, lane="negative",
            campaign="ckr6-pr4467", shards=2, survivors_file=inventory)


def test_run_campaign_binds_service_package_and_campaign(monkeypatch):
    calls = []
    monkeypatch.setattr(c, "main", lambda: calls.append("main"))
    monkeypatch.setattr(c, "SERVICE", "original-service")
    monkeypatch.setattr(c, "PACKAGE", "original_package")
    campaign = {"positive": {}, "negative": {}}
    monkeypatch.delitem(c.CAMPAIGNS, "test-run-campaign", raising=False)
    c.run_campaign("svc", "pkg", "test-run-campaign", campaign)
    assert (c.SERVICE, c.PACKAGE) == ("svc", "pkg")
    assert c.CAMPAIGNS["test-run-campaign"] is campaign
    assert calls == ["main"]
    del c.CAMPAIGNS["test-run-campaign"]


def test_prepare_restores_root_scripts_layout_from_src(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    source = scratch / "src/scripts/agent_os_issue_labels/pr_branch_refresh_host.py"
    source.parent.mkdir(parents=True)
    source.write_text("def fn():\n    return 1\n", encoding="utf-8")
    test = scratch / "tests/test_mod.py"
    test.parent.mkdir(parents=True)
    test.write_text("def test_fn():\n    assert True\n", encoding="utf-8")
    (scratch / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    lane = {"targets": {"scripts.agent_os_issue_labels.pr_branch_refresh_host": ["fn"]},
            "tests": ["tests/test_mod.py"], "intent": "layout"}
    monkeypatch.setattr(c, "PACKAGE", "scripts.agent_os_issue_labels")
    monkeypatch.setitem(c.CAMPAIGNS, "test-root-scripts",
                        {"positive": lane, "negative": lane})
    c.prepare("negative", scratch, tmp_path / "evidence",
              campaign="test-root-scripts")
    assert (scratch / "scripts/agent_os_issue_labels/pr_branch_refresh_host.py").is_file()
    assert not (scratch / "src/scripts").exists()
    pyproject = (scratch / "pyproject.toml").read_text()
    assert 'only_mutate = ["scripts/agent_os_issue_labels/pr_branch_refresh_host.py"]' in pyproject
    assert '"scripts/"' in pyproject


@pytest.mark.parametrize("layout", [
    "both", "broken-root", "broken-nested", "nested-symlink", "root-symlink",
])
def test_prepare_refuses_ambiguous_scripts_layout(tmp_path, monkeypatch, layout):
    scratch = tmp_path / "scratch"
    rel = "agent_os_issue_labels/pr_branch_refresh_host.py"
    nested = scratch / "src/scripts" / rel
    root = scratch / "scripts" / rel
    outside = tmp_path / "outside" / rel
    if layout in ("both", "broken-root"):
        nested.parent.mkdir(parents=True)
        nested.write_text("def fn():\n    return 1\n", encoding="utf-8")
    if layout in ("both", "broken-nested"):
        root.parent.mkdir(parents=True)
        root.write_text("def fn():\n    return 1\n", encoding="utf-8")
    if layout in ("nested-symlink", "root-symlink"):
        outside.parent.mkdir(parents=True)
        outside.write_text("def fn():\n    return 1\n", encoding="utf-8")
    (scratch / "src").mkdir(parents=True, exist_ok=True)
    if layout == "broken-root":
        (scratch / "scripts").symlink_to(tmp_path / "missing")
    elif layout == "broken-nested":
        (scratch / "src/scripts").symlink_to(tmp_path / "missing")
    elif layout == "nested-symlink":
        (scratch / "src/scripts").symlink_to(tmp_path / "outside")
    elif layout == "root-symlink":
        (scratch / "scripts").symlink_to(tmp_path / "outside")
    test = scratch / "tests/test_mod.py"
    test.parent.mkdir(parents=True)
    test.write_text("def test_fn():\n    assert True\n", encoding="utf-8")
    (scratch / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    lane = {"targets": {"scripts.agent_os_issue_labels.pr_branch_refresh_host": ["fn"]},
            "tests": ["tests/test_mod.py"], "intent": "layout"}
    monkeypatch.setattr(c, "PACKAGE", "scripts.agent_os_issue_labels")
    monkeypatch.setitem(c.CAMPAIGNS, "test-root-scripts",
                        {"positive": lane, "negative": lane})
    with pytest.raises(ValueError, match="scripts layout"):
        c.prepare("negative", scratch, tmp_path / "evidence",
                  campaign="test-root-scripts")
    assert "[tool.mutmut]" not in (scratch / "pyproject.toml").read_text()
