"""Source-owned public contract probes, independent from the withheld test case.

These 10 short probes are development-only. They show a failing behavioral
example to an agent without exposing the independent grader's full pytest
target. Probe code is fixed in repo, never supplied by the model.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from qualify100 import ROOT

CI_SETUP = """
from agent_memory_context_manager.ci_review_learning import (
    normalize_learning_outcome, LearningSignal, ProducerDisposition)
from agent_memory_context_manager.coding_knowledge_selection import KnowledgeCurrentness
from pathlib import Path
import runpy
fixture = runpy.run_path(str(Path("08_Tooling/agent-memory-context-manager/tests/test_ci_review_learning.py")))
outcome = fixture["outcome"]
"""
FAILURE_SETUP = """
from agent_memory_context_manager import (
    evaluate_coding_failure, FailureKind, LessonDisposition, KnowledgeCurrentness)
from pathlib import Path
import runpy
fixture = runpy.run_path(str(Path("08_Tooling/agent-memory-context-manager/tests/test_coding_failure_learning.py")))
observation = fixture["observation"]
existing_from = fixture["existing_from"]
"""

# Public probes use different examples/branches or data from hidden test cases.
# Test sources remain available only via explicitly sanitized inspection tool.
PROBES = {
    "test_escaped_regression_reaches_existing_ckr5": CI_SETUP + """
a = normalize_learning_outcome(outcome(signal=LearningSignal.SUBSTANTIVE_REVIEW_FINDING))
assert a.disposition is ProducerDisposition.CKR5_CANDIDATE
assert a.observation is not None
""",
    "test_combined_hints_over_ckr5_budget_fail_closed": CI_SETUP + """
a = normalize_learning_outcome(outcome(
    future_use_hints=tuple("topic_" + str(i) for i in range(19)),
    affected_paths=("component.py",)))
assert a.disposition is ProducerDisposition.MANUAL_REVIEW
assert a.observation is None
""",
    "test_expected_failure_and_transient_environment_are_noise": CI_SETUP + """
a = normalize_learning_outcome(outcome(signal=LearningSignal.ORDINARY_PASS))
assert a.disposition is ProducerDisposition.NOT_REUSABLE
""",
    "test_property_counterexample_requires_permanent_regression_evidence": CI_SETUP + """
a = normalize_learning_outcome(outcome(signal=LearningSignal.PROPERTY_COUNTEREXAMPLE))
assert a.disposition is ProducerDisposition.INSUFFICIENT
""",
    "test_substantive_review_finding_reaches_ckr5_without_redefining_finding_semantics": CI_SETUP + """
a = normalize_learning_outcome(outcome(signal=LearningSignal.FLAKY_DIAGNOSIS))
assert a.disposition is ProducerDisposition.CKR5_CANDIDATE
""",
    "test_stale_source_evidence_cannot_surface": FAILURE_SETUP + """
from dataclasses import replace
a = evaluate_coding_failure(observation())
stale = replace(a, proposal=replace(a.proposal, currentness=KnowledgeCurrentness.STALE))
assert stale.to_coding_knowledge_candidate() is None
""",
    "test_no_future_use_hints_does_not_surface": FAILURE_SETUP + """
a = evaluate_coding_failure(observation(future_use_hints=()))
assert a.to_coding_knowledge_candidate() is None
""",
    "test_reusable_failure_creates_deterministic_candidate": FAILURE_SETUP + """
a = evaluate_coding_failure(observation(failure_kind=FailureKind.HUMAN_CORRECTION))
assert a.disposition is LessonDisposition.REUSABLE_NEW
assert a.proposal is not None
""",
    "test_materially_different_guardrail_stays_distinct": FAILURE_SETUP + """
obs = observation()
a = evaluate_coding_failure(obs, (existing_from(obs, guardrail="Scope by project"),))
assert a.disposition is LessonDisposition.REUSABLE_NEW
""",
    "test_multiline_raw_log_like_detail_is_rejected": FAILURE_SETUP + """
try:
    observation(what_happened="Traceback: bogus failure\\ninside test")
except ValueError:
    pass
else:
    raise AssertionError("raw-log multiline input accepted")
""",
}


def public_probe_code(task: dict) -> str:
    case = task["test_case"].split("::")[-1].split("[", 1)[0]
    if case not in PROBES:
        raise ValueError("unknown-public-contract-probe:" + case)
    if task.get("source_file", "").endswith("ci_review_learning.py") != (
        case in {
            "test_escaped_regression_reaches_existing_ckr5",
            "test_combined_hints_over_ckr5_budget_fail_closed",
            "test_expected_failure_and_transient_environment_are_noise",
            "test_property_counterexample_requires_permanent_regression_evidence",
            "test_substantive_review_finding_reaches_ckr5_without_redefining_finding_semantics",
        }
    ):
        raise ValueError("wrong-source-module-probe")
    return PROBES[case]


def run_public_probe(task: dict, checkout: Path, timeout: int = 60) -> tuple[str, str]:
    code = public_probe_code(task)
    env = dict(os.environ)
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "GITHUB_TOKEN", "GH_TOKEN",
                 "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "NOTION_TOKEN"):
        env.pop(name, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        str(checkout / sub) for sub in (
            "src", "08_Tooling/agent-memory-context-manager/src",
            "08_Tooling/reusable-capability-registry/src",
            "08_Tooling/agent-os-execution-service/src",
            "08_Tooling/workflow-scheduler/src",
        )
    )
    try:
        p = subprocess.run([sys.executable, "-c", code],
                           cwd=checkout, env=env, timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, check=False)
    except subprocess.TimeoutExpired:
        return "timeout", "Public contract probe timed out."
    if p.returncode == 0:
        return "green", "Public contract probe PASS."
    if p.returncode == 1 and (
        any(kind in p.stderr for kind in ("AssertionError", "ValueError", "TypeError", "AttributeError"))
    ):
        return "red", ("Public contract probe FAIL. Last diagnostic: "
                       + p.stderr[-1200:])
    return "invalid", ("Public contract probe infrastructure error (not a "
                       "valid repair failure): " + p.stderr[-1000:])
