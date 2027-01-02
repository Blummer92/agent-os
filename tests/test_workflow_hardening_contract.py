"""Workflow regression tests for ingress, queues, and sanitized Notion receipts."""
import json
import re
import yaml
from pathlib import Path
from scripts.agent_os_notion_lessons_write.sanitize_receipt import sanitize

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / ".github" / "workflows"
COMMANDS = (
    "agent-os-governed-invocation.yml", "agent-os-notion-lessons-write.yml",
    "agent-os-notion-read.yml", "agent-os-ckr6.yml",
    "agent-os-ckr6-prewrite.yml", "agent-os-ckr6-autonomous-producer.yml",
)

def _workflow(name):
    return yaml.safe_load((FLOW / name).read_text(encoding="utf-8"))


def test_command_workflows_have_extended_queues():
    """All operational queue declarations must survive YAML parsing."""
    for name in COMMANDS:
        document = _workflow(name)
        queue_scopes = []
        if "concurrency" in document:
            queue_scopes.append(document["concurrency"])
        queue_scopes.extend(
            job["concurrency"] for job in document["jobs"].values()
            if "concurrency" in job
        )
        assert queue_scopes, name
        for scope in queue_scopes:
            assert scope["queue"] == "max", name
            assert scope["cancel-in-progress"] is False, name


def test_governed_ingress_queue_is_after_eligibility():
    document = _workflow("agent-os-governed-invocation.yml")
    # Ineligible comments must not compete for the bounded command lane.
    assert "concurrency" not in document
    ingress = document["jobs"]["ingress"]
    assert ingress["concurrency"]["queue"] == "max"
    assert ingress["concurrency"]["cancel-in-progress"] is False
    assert "startsWith(github.event.comment.body, '/agent-os ')" in ingress["if"]


def test_exact_head_full_suite_comparison_preserved_and_pinned():
    """Keep the baseline regression proof restored on main, not a stale deletion.

    The two full suites run as parallel matrix legs (speed trial 2026-12-20);
    the compare job keeps the original check name and exact-ID semantics.
    """
    document = _workflow("agent-os-ckr6-mutation-gate.yml")
    jobs = document["jobs"]
    assert {"ckr6-qa", "execution-service-suite", "execution-service-baseline-diff"} <= set(jobs)
    assert "mutation-gate" not in jobs
    suite = jobs["execution-service-suite"]
    comparison = jobs["execution-service-baseline-diff"]
    assert suite["permissions"] == {"contents": "read"}
    assert comparison["permissions"] == {"contents": "read"}
    assert suite["strategy"]["fail-fast"] is False
    assert suite["strategy"]["matrix"]["revision"] == ["baseline", "candidate"]
    assert suite["strategy"]["matrix"]["shard"] == list(range(8))
    # Compare must run (and go red) even if a suite leg failed, never skip.
    assert comparison["needs"] == "execution-service-suite"
    assert "!cancelled()" in comparison["if"]
    suite_steps = suite["steps"]
    checkouts = [step for step in suite_steps
                 if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert len(checkouts) == 2
    assert checkouts[1]["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    assert checkouts[1]["with"]["persist-credentials"] is False
    assert "github.event.pull_request.base.sha" in checkouts[0]["with"]["ref"]
    assert "github.event.pull_request.head.sha" in checkouts[0]["with"]["ref"]
    assert checkouts[0]["with"]["persist-credentials"] is False
    suite_commands = "\n".join(step.get("run", "") for step in suite_steps)
    assert "Verify comparison fail-closed behavior on exact candidate" in [
        step.get("name") for step in suite_steps]
    # The isolated-worker witness needs os.unshare, which Python 3.11 lacks.
    assert [step["with"]["python-version"] for step in suite_steps
            if "setup-python" in str(step.get("uses", ""))] == ["3.12.16"]
    assert 'hasattr(os, "unshare")' in suite_commands
    assert "test_agent_os_ckr6_compare_junit.py" in suite_commands
    assert "test_agent_os_ckr6_shard_merge.py" in suite_commands
    assert "agent_os_ckr6_shard_files.py" in suite_commands
    uploads = [step for step in suite_steps
               if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    assert "github.event.pull_request.base.sha" in uploads[0]["with"]["name"]
    assert "github.event.pull_request.head.sha" in uploads[0]["with"]["name"]
    steps = comparison["steps"]
    compare_checkouts = [step for step in steps
                         if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert [step["with"]["ref"] for step in compare_checkouts] == [
        "${{ github.event.pull_request.head.sha }}",
    ]
    assert all(step["with"]["persist-credentials"] is False
               for step in compare_checkouts)
    downloads = [step for step in steps
                 if str(step.get("uses", "")).startswith("actions/download-artifact@")]
    assert [step["with"]["pattern"] for step in downloads] == [
        "ckr6-full-suite-baseline-shard*-${{ github.event.pull_request.base.sha }}-${{ github.run_attempt }}",
        "ckr6-full-suite-candidate-shard*-${{ github.event.pull_request.head.sha }}-${{ github.run_attempt }}",
    ]
    commands = "\n".join(step.get("run", "") for step in steps)
    assert 'needs.execution-service-suite.result' in "\n".join(
        str(step.get("run", "")) for step in steps)
    assert "source-sha.txt" in commands
    assert "scripts/agent_os_ckr6_compare_junit.py" in commands
    assert "scripts/agent_os_ckr6_merge_junit.py" in commands
    assert all(re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", step["uses"])
               for step in suite_steps + steps if step.get("uses"))


def test_ingress_seals_transport_with_immutable_no_retry_record():
    steps = _workflow("agent-os-governed-invocation.yml")["jobs"]["ingress"]["steps"]
    names = [step.get("name") for step in steps]
    seal = names.index("Seal bounded transport disposition for reconciliation")
    upload = names.index("Publish bounded ingress evidence")
    assert seal < upload
    assert steps[seal]["if"] == "${{ always() }}"
    script = steps[seal]["run"]
    for field in ("comment_id", "issue_number", "logical_command_key", "run_id",
                  "run_attempt", "transport_disposition", "external_effect_disposition"):
        assert field in script
    assert '"terminal_command_disposition": False' in script
    assert '"retry_authorized": False' in script
    assert "command-reconciliation.json" in script
    assert steps[upload]["with"]["if-no-files-found"] == "error"
    assert "agent-os-ingress/*.json" in steps[upload]["with"]["path"]


def test_reconciliation_is_scheduled_read_only_and_cannot_dispatch():
    """Independent history inspection must not inherit command-writer authority."""
    flow = _workflow("agent-os-command-reconciliation.yml")
    assert flow["permissions"] == {
        "actions": "read", "contents": "read", "issues": "read"
    }
    # PyYAML 1.1 maps an unquoted 'on' key to True.
    triggers = flow.get("on", flow.get(True, {}))
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    assert "issue_comment" not in triggers
    assert set(flow["jobs"]) == {"audit"}
    audit = flow["jobs"]["audit"]
    assert "refs/heads/main" in audit["if"]
    assert audit["permissions"] if "permissions" in audit else True
    steps = audit["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.sha }}"
    assert steps[0]["with"]["persist-credentials"] is False
    combined = " ".join(step.get("run", "") for step in steps)
    assert "scripts.agent_os_command_reconciliation_live" in combined
    assert "gh api -X POST" not in combined
    assert "create_dispatch" not in combined
    assert "agent-os/authoritative-aggregate" not in combined
    uploads = [step for step in steps if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    assert uploads[0]["with"]["if-no-files-found"] in ("error", "warn")


def test_critical_actions_use_pinned_commits():
    assert not _unbounded_uses(), _unbounded_uses()


def _unbounded_uses():
    """Parse executable action references, including local composites and reusable jobs."""
    results = []
    candidates = sorted(FLOW.glob("*.yml"))
    candidates.extend(sorted((ROOT / ".github" / "actions").rglob("action.yml")))
    for candidate in candidates:
        document = yaml.safe_load(candidate.read_text(encoding="utf-8"))
        if candidate.name == "action.yml":
            steps = document.get("runs", {}).get("steps", [])
        else:
            steps = []
            for job in document.get("jobs", {}).values():
                steps.extend(job.get("steps", []))
                if "uses" in job:
                    steps.append(job)
        for step in steps:
            ref = step.get("uses")
            if not isinstance(ref, str) or ref.startswith("./") or ref.startswith("docker://"):
                continue
            # Remote actions and reusable workflows must resolve to immutable SHA.
            match = re.fullmatch(r"[^@\s]+@([0-9a-f]{40})", ref)
            if match is None:
                results.append((str(candidate.relative_to(ROOT)), ref))
    return results


def test_all_remote_actions_pinned_to_full_commit_sha():
    assert not _unbounded_uses(), _unbounded_uses()


def test_no_checkout_persists_credentials_in_validation():
    document = _workflow("agent-os-validation.yml")
    for job_name, job in document["jobs"].items():
        for step in job.get("steps", []):
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step.get("with", {}).get("persist-credentials") is False, (
                    job_name, step.get("name"),
                )


def test_notion_upload_and_summary_are_mandatory():
    document = _workflow("agent-os-notion-lessons-write.yml")
    steps = document["jobs"]["lessons_write"]["steps"]
    uploads = [step for step in steps
               if step.get("name") == "Upload sanitized lesson-write diagnostic"]
    summaries = [step for step in steps
                 if step.get("name") == "Publish sanitized result summary"]
    assert len(uploads) == len(summaries) == 1
    upload = uploads[0]
    assert upload["if"] == "${{ always() }}"
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["if-no-files-found"] == "error"
    assert "public-diagnostic.json" in upload["with"]["path"]
    assert summaries[0]["if"] == "${{ always() }}"
    assert "public-diagnostic.json" in summaries[0]["run"]


def test_ingress_rejects_unrelated_comments_up_front():
    text = (FLOW / COMMANDS[0]).read_text(encoding="utf-8")
    assert "startsWith(github.event.comment.body, '/agent-os ')" in text

def test_missing_execution_receipt_is_uncertain(tmp_path):
    (tmp_path / "admission.json").write_text(json.dumps(
        {"status": "admitted", "page_id": "PRIVATE-ID", "request": "PRIVATE-CONTENT"}))
    (tmp_path / "execution-started").touch()
    output = sanitize(tmp_path)
    assert output["status"] == "uncertain"
    assert output["reason_code"] == "execution-incomplete"
    assert output["write_attempts"] is None
    assert output["safe_to_retry"] is False
    assert "PRIVATE" not in str(output)

def test_reason_fields_cannot_exfiltrate_user_supplied_values(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(
        {"status": "persisted", "reason_code": "secret-token", "write_attempts": 4}))
    output = sanitize(tmp_path)
    assert output["writer_reason_code"] == "other"
    assert output["reason_code"] == "write-or-readback-unconfirmed"
    assert output["write_attempts"] == 4  # B-4: multi-attempt evidence preserved, not nulled
    assert output["reconciliation_required"] is True

def test_refresh_observer_uses_read_only_pr_event_and_trusted_main_checkout():
    content = (FLOW / "agent-os-ckr6-hosted-refresh.yml").read_text(encoding="utf-8")
    assert "  pull_request:\n" in content
    assert "  pull_request_target:\n" not in content
    assert "ref: ${{ github.event.pull_request.base.sha }}" in content
    assert "event-not-applicable" in content
    assert "Verify protected base and exact current PR before execution" in content
    assert "vars.AGENT_OS_CKR6_HOSTED_REFRESH_OBSERVE" not in content
    assert "persist-credentials: false" in content
    assert "permissions: {}" in content


def test_notion_diagnostic_classifies_conflict_without_echoing_private_identifiers(tmp_path):
    (tmp_path / "execution-started").touch()
    (tmp_path / "result.json").write_text(json.dumps({
        "status": "conflict", "reason_code": "stale-revision-refused",
        "page_id": "secret-page-id", "revision": "secret-revision", "write_attempts": 0
    }))
    output = sanitize(tmp_path)
    assert output["status"] == "conflict"
    assert output["reason_code"] == "stale-revision-refused"
    assert output["safe_to_retry"] is False
    assert "secret" not in str(output)


def test_paired_receipts_fail_closed(tmp_path):
    root = tmp_path
    (root / "execution-started").touch()
    (root / "result.json").write_text(json.dumps({
        "status": "persisted", "reason_code": "exact-canonical-readback-confirmed",
        "request_id": "v57-ll-031-20261209",
        "write_attempts": 1, "readback_verified": True, "page_id": "PRIVATE-ID",
    }))
    for verification in (
        None,
        {"status": "unverified", "reason_code": "independent-read-unavailable"},
        {"status": "verified-current-state", "persisted_state_verified": False},
    ):
        target = root / "verification.json"
        if verification is None:
            target.unlink(missing_ok=True)
        else:
            target.write_text(json.dumps(verification))
        report = sanitize(root)
        assert report["status"] == "uncertain"
        assert report["persisted_state_verified"] is False
        assert report["readback_verified"] is False
        assert report["safe_to_retry"] is False
        assert "PRIVATE" not in str(report)

    (root / "verification.json").write_text(json.dumps({
        "status": "verified-current-state", "persisted_state_verified": True,
        "read_performed": True, "request_id": "v57-ll-031-20261209",
        "reason_code": "independent-exact-canonical-state-confirmed",
    }))
    report = sanitize(root)
    assert report["status"] == "persisted"
    assert report["readback_verified"] is True
    assert report["persisted_state_verified"] is True
    assert report["write_causality_established"] is False


def test_malformed_final_receipt_is_uncertain(tmp_path):
    (tmp_path / "execution-started").touch()
    (tmp_path / "result.json").write_text('{"unexpected":"private"}')
    report = sanitize(tmp_path)
    assert report["status"] == "uncertain"
    assert report["write_attempts"] is None
    assert report["execution_receipt_present"] is True
    assert report["safe_to_retry"] is False


def test_phase5_campaign_is_not_repeated_or_cancelled_without_a_new_head():
    """Marking a PR ready changes no code: it must not restart a long campaign."""
    flow = _workflow("phase5-positive-negative-mutmut.yml")
    triggers = flow.get("on", flow.get(True, {}))
    assert triggers["pull_request"]["types"] == ["opened", "synchronize", "reopened"]
    scope = flow["concurrency"]
    assert scope["cancel-in-progress"] is True
    # Keyed by PR, so only the superseded head's campaign is replaced.
    assert "github.event.pull_request.number" in scope["group"]
    assert "head.sha" not in scope["group"]
