"""Pre-register 10 distinct diagnostic regressions: five CI-review, five coding-failure.

Seven come from exact-head red/green 100-task qualification; three are
independently checked additional CI-review mutants. These are development
tests, never an untouched CKR6 effectiveness holdout. No provider calls.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from qualify100 import ROOT, pytest_report

# Existing test cases and mutants NOT used for Coder 1's index 4
# or Coder 2's index 7, so all 10 are additional tasks relative to
# the earlier original Coder 1 and Coder 2 sessions.
EXISTING_INDICES = (5, 6, 8, 9, 11, 13, 14)
SOURCE = ("08_Tooling/agent-memory-context-manager/src/"
          "agent_memory_context_manager/ci_review_learning.py")
TEST = "08_Tooling/agent-memory-context-manager/tests/test_ci_review_learning.py"

# Each anchored exactly once in current production source. No visible
# regression body is supplied to the model. All targets requalified
# baseline-green / mutant-red in the checked-out source-owned runner.
CUSTOM = (
    (
        "noise-is-not-a-lesson",
        "if outcome.signal in _NOISE:",
        "in", "not in",
        "test_expected_failure_and_transient_environment_are_noise",
        "Expected test failures and transient environment signals are noise, "
        "not reusable CKR5 learning candidates."
    ),
    (
        "property-counterexample-requires-durable-regression",
        "if outcome.signal is LearningSignal.PROPERTY_COUNTEREXAMPLE and not outcome.permanent_regression_ref:",
        "is", "is not",
        "test_property_counterexample_requires_permanent_regression_evidence",
        "A property counterexample needs permanent regression evidence before "
        "it can yield a reusable learning candidate."
    ),
    (
        "structured-review-type-safety",
        "if type(outcome) is not StructuredLearningOutcome:",
        "is not", "is",
        "test_substantive_review_finding_reaches_ckr5_without_redefining_finding_semantics",
        "A substantive qualified review finding must be normalized into "
        "a bounded lesson observation rather than rejected."
    ),
)

# Public issue text describes a contract but never gives the original
# mutation token, exact fix, or withheld target assertions.
REQUIREMENTS = {
    "test_escaped_regression_reaches_existing_ckr5":
        "A proved escaped regression with bounded authoritative evidence should "
        "become a reusable CKR5 candidate, not get discarded.",
    "test_combined_hints_over_ckr5_budget_fail_closed":
        "A combined future-hint and affected-path reference overflow must "
        "fail closed before constructing an observation.",
    "test_stale_source_evidence_cannot_surface":
        "A stale lesson source cannot be projected as a current CKR2 coding candidate.",
    "test_no_future_use_hints_does_not_surface":
        "A lesson without future-use guidance should not be surfaced as a candidate.",
    "test_reusable_failure_creates_deterministic_candidate":
        "A qualified reusable failure should produce its deterministic proposal.",
    "test_materially_different_guardrail_stays_distinct":
        "Materially distinct guardrails must not be conflated as one lesson identity.",
    "test_multiline_raw_log_like_detail_is_rejected":
        "Reject raw-log-like multiline details rather than treating them as "
        "bounded structured lesson evidence.",
}


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def custom_candidate(spec: tuple, head: str) -> dict:
    label, anchor, before, after, case, issue = spec
    source = ROOT / SOURCE
    text = source.read_text(encoding="utf-8")
    if text.count(anchor) != 1 or anchor.count(before) < 1:
        raise ValueError("custom-anchor-not-unique:" + label)
    at = text.index(anchor) + anchor.index(before)
    if text[at:at + len(before)] != before:
        raise ValueError("custom-mutation-not-matched")
    mutated = text[:at] + after + text[at + len(before):]
    compile(mutated, str(source), "exec")
    with TemporaryDirectory(prefix="coder12-qualification-") as tmp:
        with_source = Path(tmp)
        baseline, _ = pytest_report(TEST, with_source / "baseline.xml", timeout=95)
        if baseline != "green":
            raise ValueError("custom-baseline-not-green:" + label)
        # The shared module harness runs pytest -x. An earlier, unrelated
        # failure can mask this custom target. Qualify the *exact* target
        # independently, then also require the complete module to go red.
        target = f"{TEST}::{case}"
        try:
            source.write_text(mutated, encoding="utf-8")
            status, failures = pytest_report(
                target, with_source / "target-mutated.xml", timeout=95)
            full_status, _ = pytest_report(
                TEST, with_source / "full-mutated.xml", timeout=95)
        finally:
            source.write_text(text, encoding="utf-8")
        if status != "red" or not any(f[1].split("[")[0] == case for f in failures):
            raise ValueError("custom-mutant-not-red-on-target:" + label
                             + "; status=" + status
                             + "; failures=" + repr(failures))
        if full_status != "red":
            raise ValueError("custom-mutant-full-module-not-red:" + label
                             + "; status=" + full_status)
    mutation = {
        "byte_offset": at, "original": before, "replacement": after,
        "kind": "custom-contract", "function": "normalize_learning_outcome",
        "line": text[:at].count("\n") + 1,
    }
    return {
        "task_id": "ckr4-coder12-" + digest(label + digest(mutated))[:20],
        "category": "lesson-memory",
        "source_file": SOURCE,
        "test_file": TEST,
        "test_case": "tests.test_ci_review_learning::" + case,
        "source_sha256": digest(text),
        "mutated_sha256": digest(mutated),
        "mutation": mutation,
        "task_prompt": issue + " Repair only the production source; "
                       "preserve other existing invariants.",
        "source": "custom-red-green",
        "development_only": True,
    }


def select(qualified: dict, head: str) -> dict:
    if (qualified.get("schema") != "agent-os-ckr4-100-qualification/v1"
            or qualified.get("status") != "qualified"
            or qualified.get("source_sha") != head
            or len(qualified.get("tasks", [])) != 100
            or qualified.get("model_calls") != 0):
        raise ValueError("not-an-exact-head-qualified-corpus")
    tasks = []
    for i in EXISTING_INDICES:
        task = dict(qualified["tasks"][i])
        case = task["test_case"].split("::")[-1]
        if case not in REQUIREMENTS:
            raise ValueError("unspecified-behavior-contract:" + case)
        task["task_prompt"] = REQUIREMENTS[case]
        task["source"] = "100-case-exact-head-qualified"
        task["development_only"] = True
        tasks.append(task)
    tasks += [custom_candidate(spec, head) for spec in CUSTOM]
    tasks.sort(key=lambda x: (0 if x["source_file"].endswith("ci_review_learning.py") else 1,
                              x["test_case"]))
    if (len(tasks) != 10
            or len({t["task_id"] for t in tasks}) != 10
            or len({t["test_case"] for t in tasks}) != 10
            or len({t["mutated_sha256"] for t in tasks}) != 10
            or sum(t["source_file"].endswith("ci_review_learning.py") for t in tasks) != 5
            or sum(t["source_file"].endswith("coding_failure_learning.py") for t in tasks) != 5):
        raise ValueError("not-ten-unique-frozen-bug-cases")
    for t in tasks:
        if t["source_file"] not in (SOURCE, SOURCE.replace(
            "ci_review_learning.py", "coding_failure_learning.py")):
            raise ValueError("unexpected-production-module")
    return {
        "schema": "agent-os-ckr4-coder12-diagnostic10/v1",
        "source_sha": head, "status": "qualified-development-only",
        "tasks": tasks, "distinct_hidden_cases": 10,
        "protocols": ["direct", "json", "native"],
        "dev_cases_reclassified_from_90_case_future_pool": list(EXISTING_INDICES),
        "untouched_100_case_future_pool_size": 83,
        "removed_from_confirmatory_pool": True,
        "real_lesson_delivery": False, "provider_api_spend_authorized": False,
        "prior_coder12_tasks_reused": False,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--qualification", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--expected-sha", required=True)
    a = p.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                   cwd=ROOT, text=True).strip()
    if head != a.expected_sha:
        raise SystemExit("exact-head-mismatch")
    report = select(json.loads(a.qualification.read_text()), head)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "status": report["status"], "tasks": len(report["tasks"]),
        "ci_review": 5, "coding_failure": 5, "protocols": report["protocols"],
        "model_calls": 0, "payer_usd": 0,
    }, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
