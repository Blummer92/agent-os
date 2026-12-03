from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path

import pytest
import yaml

from scripts.agent_os_notion_lessons_write.admission import REPOSITORY_ID, WORKFLOW_REF, _get
from scripts.agent_os_notion_lessons_write.qa_readiness import inspect_completed_run, main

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
