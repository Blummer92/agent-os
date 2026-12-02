"""Static contract for the trusted CKR6 lesson-fulfillment workflow.

B152 changes only the workflow's trigger list, which no unit test of ``ckr6_fulfillment_ci`` can observe, so the
contract is checked on the parsed workflow itself. The assertions mirror what the workflow header documents.
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "agent-os-ckr6-lesson-fulfillment.yml"


def _workflow():
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = doc.get("on", doc.get(True))  # YAML 1.1 parses the bare key `on` as the boolean True
    assert isinstance(triggers, dict), "the workflow must declare its triggers"
    return doc, triggers


def test_the_check_is_re_evaluated_for_every_new_pull_request_head_and_link_edit():  # B152
    """The workflow header: a new head re-runs this check on `synchronize`, so old-head proof never carries over."""
    _, triggers = _workflow()
    types = triggers["pull_request"]["types"]
    assert "synchronize" in types, "a pushed commit must re-run the exact-head fulfillment check"
    assert {"opened", "reopened", "edited"} <= set(types)  # a new, reopened or re-linked (edited body) PR too


def test_the_check_is_also_re_evaluated_when_the_validation_evidence_completes():  # adjacent contract
    _, triggers = _workflow()
    run = triggers["workflow_run"]
    assert "completed" in run["types"] and "Agent OS Validation Gate" in run["workflows"]


def test_the_workflow_stays_read_only_and_never_runs_pull_request_head_code():  # adjacent contract (header comment)
    doc, triggers = _workflow()
    assert "pull_request_target" not in triggers
    assert doc["permissions"] == {"actions": "read", "contents": "read", "issues": "read", "pull-requests": "read"}
    steps = doc["jobs"]["lesson-fulfillment"]["steps"]
    checkout, = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["persist-credentials"] is False
