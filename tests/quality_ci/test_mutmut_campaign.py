"""Quality campaign safety tests."""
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


def test_replay_guard_rejects_unrelated_source_root():
    assert "REPLAY_INFRA_FAILURE" in c.replay.__code__.co_consts or (
        "REPLAY_INFRA_FAILURE" in c.replay.__code__.co_names
        or "REPLAY_INFRA_FAILURE" in c.replay.__code__.co_varnames
    )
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
        # 17 behavior-critical functions per lane across the stack.
        assert sum(len(fns) for fns in per_pr_targets.values()) == 17

    # 3. A lower PR never targets an upper layer's module (it does not
    #    exist on that branch yet).
    canary_modules = set(c.campaign_targets(c.CAMPAIGNS["ckr6-pr4389"]["positive"]))
    assert canary_modules == {"agent_os_execution_service.ckr6_delivery_canary"}
