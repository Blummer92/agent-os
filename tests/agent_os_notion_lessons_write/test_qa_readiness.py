from copy import deepcopy
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path

import pytest
import yaml

from scripts.agent_os_notion_lessons_write.admission import REPOSITORY_ID, WORKFLOW_REF, _get
from scripts.agent_os_notion_lessons_write.catalog import PROTECTED_FIELDS, SUPPORTING_SOURCE_LINKS
from scripts.agent_os_notion_lessons_write.qa_readiness import (
    CompletedValidationRun,
    inspect_completed_run,
    main,
    prepare_completed_run_lesson_draft,
)
from tests.agent_os_notion_lessons_write.test_qa_draft import EVIDENCE, finding

REPO = {"id": REPOSITORY_ID}
SHA = "a" * 40
RUN = {"id": 1001, "run_attempt": 1, "head_sha": SHA, "status": "completed",
       "workflow_id": 314047915, "path": ".github/workflows/agent-os-validation.yml",
       "event": "pull_request", "repository": REPO, "head_repository": REPO,
       "pull_requests": [{"number": 4192}], "conclusion": "success"}
EVENT = {"action": "completed", "repository": REPO, "workflow_run": RUN}
PR = {"number": 4192, "state": "open", "head": {"sha": SHA, "repo": REPO},
      "base": {"ref": "main", "repo": REPO}}


def test_green_ci_is_not_an_independent_finding():
    def read(path):
        return {"/actions/runs/1001": RUN, "/pulls/4192": PR}[path]

    assert (inspect_completed_run(EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF, read=read)
            == "independent-lesson-finding-unavailable")


@pytest.mark.parametrize(("where", "changes", "reason"), [
    ("notice", {"id": "1001"}, "invalid-run-binding"),
    ("source", {"workflow_id": 7}, "untrusted-or-stale-source-run"),
    ("source", {"path": "another"}, "untrusted-or-stale-source-run"),
    ("source", {"event": "workflow_dispatch"}, "untrusted-or-stale-source-run"),
    ("source", {"head_repository": {"id": 44}}, "untrusted-or-stale-source-run"),
    ("source", {"run_attempt": 2}, "untrusted-or-stale-source-run"),
    ("source", {"run_attempt": True}, "untrusted-or-stale-source-run"),
    ("source", {"pull_requests": [{"number": 1}, {"number": 2}]}, "ambiguous-pr-binding"),
    ("pr", {"head": {"sha": "b" * 40, "repo": REPO}}, "untrusted-or-stale-pr-head"),
    ("pr", {"state": "closed"}, "untrusted-or-stale-pr-head"),
])
def test_binding_failures(where, changes, reason):
    event, source, pr = deepcopy(EVENT), deepcopy(RUN), deepcopy(PR)
    {"notice": event["workflow_run"], "source": source, "pr": pr}[where].update(changes)
    rows = {"/actions/runs/1001": source, "/pulls/4192": pr}
    assert inspect_completed_run(event, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
                                 read=rows.__getitem__) == reason


def test_wrong_ref_does_not_contact_github():
    assert inspect_completed_run(EVENT, event_name="workflow_run", workflow_ref="draft",
                                 read=lambda _: pytest.fail("unexpected read")) == "untrusted-workflow-context"


def test_unavailable_github_is_bounded():
    def unavailable(_):
        raise OSError("raw provider details")

    assert inspect_completed_run(EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
                                 read=unavailable) == "github-evidence-unavailable"


def test_command_writes_only_a_finite_summary(tmp_path, monkeypatch):
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", WORKFLOW_REF)
    main()
    assert summary.read_text() == "### Automatic lesson draft: no write\n\nDisposition: `untrusted-completion-event`\n"


def test_workflow_separates_probe_from_manual_writer():
    file = Path(__file__).resolve().parents[2] / WORKFLOW_REF.split("/", 2)[2].split("@")[0]
    workflow = yaml.load(file.read_text(), Loader=yaml.BaseLoader)
    assert workflow["on"]["workflow_run"] == {"workflows": ["Agent OS Validation Gate"], "types": ["completed"]}
    assert workflow["permissions"] == {}
    writer, probe = (workflow["jobs"][name] for name in ("lessons_write", "qa_draft_readiness"))
    assert "github.event_name == 'issue_comment'" in writer["if"]
    assert writer["permissions"] == {"contents": "write"}
    assert "concurrency" in writer and "concurrency" not in probe and "concurrency" not in workflow
    assert "github.event_name == 'workflow_run'" in probe["if"]
    assert "vars.AGENT_OS_QA_DRAFT_READINESS == 'true'" in probe["if"]
    assert probe["permissions"] == {"actions": "read", "contents": "read", "pull-requests": "read"}
    assert [s["env"] for s in probe["steps"] if "env" in s] == [{"GITHUB_TOKEN": "${{ github.token }}"}]
    assert "env" not in probe
    assert probe["steps"][0]["with"] == {"ref": "${{ github.workflow_sha }}", "persist-credentials": "false"}
    assert "secrets." not in str(probe)
    assert [s["run"] for s in probe["steps"] if "run" in s] == [
        "python -m scripts.agent_os_notion_lessons_write.qa_readiness"]


@pytest.mark.parametrize("mode", ["present", "absent", "denied"])
def test_probe_main_uses_only_authenticated_github_reads(tmp_path, monkeypatch, mode):
    event = tmp_path / "event.json"
    event.write_text(json.dumps(EVENT))
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", WORKFLOW_REF)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    token = "fixture-read-token"
    if mode != "absent":
        monkeypatch.setenv("GITHUB_TOKEN", token)
    root = "https://api.github.com/repos/Blummer92/agent-os"
    run_url, pr_url = f"{root}/actions/runs/1001", f"{root}/pulls/4192"
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append((request.full_url, request.get_method(), request.get_header("Authorization")))
            if mode == "denied":
                raise OSError(token)
            return BytesIO(json.dumps({run_url: RUN, pr_url: PR}[request.full_url]).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda _: Opener())
    main()
    urls = {"present": [run_url, pr_url], "denied": [run_url], "absent": []}[mode]
    assert calls == [(url, "GET", f"Bearer {token}") for url in urls]
    reason = "independent-lesson-finding-unavailable" if mode == "present" else "github-evidence-unavailable"
    assert summary.read_text() == f"### Automatic lesson draft: no write\n\nDisposition: `{reason}`\n"


def test_owner_read_never_inherits_the_probe_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "fixture-read-token")
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append(request.get_header("Authorization"))
            return BytesIO(b"{}")

    monkeypatch.setattr("urllib.request.build_opener", lambda _: Opener())
    assert _get("/issues/3417") == {}
    assert calls == [None]


def _prepare(event=EVENT, *, read=None, reader=None):
    return prepare_completed_run_lesson_draft(
        event, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read={"/actions/runs/1001": RUN, "/pulls/4192": PR}.__getitem__ if read is None else read,
        read_verified_finding=reader,
    )


def _verified_finding(**changes):
    return replace(finding(pull_request_number=4192, validation_run_id=1001, validation_run_attempt=1), **changes)


def test_independent_current_finding_prepares_one_reviewable_draft_without_write_authority():
    reads = []
    finding_reads = []

    def read(path):
        reads.append(path)
        return {"/actions/runs/1001": RUN, "/pulls/4192": PR}[path]

    def verified(run):
        finding_reads.append(run)
        return _verified_finding()

    first = _prepare(read=read, reader=verified)
    repeated = _prepare(read=read, reader=verified)
    assert first == repeated
    assert first.reason_code == "lesson-draft-review-required"
    assert first.run == CompletedValidationRun(1001, 1, 4192, SHA)
    assert finding_reads == [first.run, first.run]
    assert reads == ["/actions/runs/1001", "/pulls/4192"] * 4
    assert first.finding_id == _verified_finding().finding_id
    assert first.approval_required is True and first.publication_authorized is False
    entry = first.catalog_entry_draft
    assert entry["target_lesson_id"] is None
    props = entry["properties"]
    assert PROTECTED_FIELDS.isdisjoint(props)
    assert props["Source Link"] == "https://github.com/Blummer92/agent-os/pull/4192"
    assert props[SUPPORTING_SOURCE_LINKS] == (EVIDENCE,)
    assert f"Independently tested commit: {SHA}." in props["What Happened"]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"head_sha": "b" * 40}, "qa-draft-evidence-binding-mismatch"),
    ({"pull_request_number": 4193}, "qa-draft-evidence-binding-mismatch"),
    ({"repository": "other/agent-os"}, "qa-draft-evidence-binding-mismatch"),
    ({"public_safe": False}, "qa-draft-independent-evidence-unavailable"),
    ({"validation_run_id": 1002}, "qa-draft-evidence-run-mismatch"),
    ({"validation_run_attempt": 2}, "qa-draft-evidence-run-mismatch"),
    ({"validation_run_attempt": True}, "qa-draft-evidence-run-mismatch"),
    ({"validation_run_attempt": None}, "qa-draft-evidence-run-mismatch"),
    ({"trigger": " "}, "qa-draft-applicability-invalid"),
])
def test_exact_finding_binding_and_qualification_are_required(changes, reason):
    result = _prepare(reader=lambda _run: _verified_finding(**changes))
    assert result.reason_code == reason
    assert result.catalog_entry_draft is None
    assert result.publication_authorized is False


def test_caller_finding_payload_and_unavailable_reader_are_not_evidence():
    event = {**EVENT, "verified_finding": {"public_safe": True, "head_sha": SHA}}

    def unavailable(_run):
        raise OSError("provider details that must not enter the receipt")

    for reader in (None, lambda _run: event["verified_finding"], unavailable):
        result = _prepare(event, reader=reader)
        assert result.reason_code == "independent-lesson-finding-unavailable"
        assert result.finding_id is None and result.catalog_entry_draft is None


@pytest.mark.parametrize(("path", "changed", "reason"), [
    ("/pulls/4192", {"head": {"sha": "b" * 40, "repo": REPO}}, "untrusted-or-stale-pr-head"),
    ("/actions/runs/1001", {"run_attempt": 2}, "untrusted-or-stale-source-run"),
])
def test_run_and_current_pr_are_checked_again_after_finding(path, changed, reason):
    advanced = False

    def read(key):
        value = {"/actions/runs/1001": RUN, "/pulls/4192": PR}[key]
        return value | changed if key == path and advanced else value

    def verified(_run):
        nonlocal advanced
        advanced = True
        return _verified_finding()

    result = _prepare(read=read, reader=verified)
    assert result.reason_code == reason
    assert result.catalog_entry_draft is None


def test_stale_event_never_calls_the_independent_finding_reader():
    rows = {"/actions/runs/1001": RUN, "/pulls/4192": {**PR, "state": "closed"}}
    result = _prepare(read=rows.__getitem__, reader=lambda _: pytest.fail("unexpected finding read"))
    assert result.reason_code == "untrusted-or-stale-pr-head"
    assert result.catalog_entry_draft is None
