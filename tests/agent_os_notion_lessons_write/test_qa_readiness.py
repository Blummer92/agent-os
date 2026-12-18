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



# Architecture QA follow-up — reusable QA-v2 outcome, no second finding schema.
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", None])
def test_non_successful_event_refuses_before_github_or_qa_reader(conclusion):
    event = deepcopy(EVENT)
    event["workflow_run"]["conclusion"] = conclusion
    calls = []

    def no_read(_):
        calls.append("github")
        raise AssertionError("non-successful run must not be read")

    def no_qa(*_):
        calls.append("qa")
        raise AssertionError("non-successful run must not reach QA")

    result = inspect_completed_run(
        event, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=no_read, read_verified_qa=no_qa,
    )
    assert result == "untrusted-or-unsuccessful-run"
    assert calls == []


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", None])
def test_re_fetched_non_successful_run_refuses_even_with_successful_event(conclusion):
    source = {**RUN, "conclusion": conclusion}
    calls = []

    def read(path):
        calls.append(path)
        return {"/actions/runs/1001": source, "/pulls/4192": PR}[path]

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=read, read_verified_qa=lambda *_: pytest.fail("unexpected QA read"),
    ) == "untrusted-or-stale-source-run"
    assert calls == ["/actions/runs/1001"]


def _typed_qa_outcome(**changed):
    # Type reused from the protected signed QA-v2 reader, not a custom envelope.
    from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome
    values = dict(
        assignment_id="assignment-4192",
        repository="Blummer92/agent-os",
        issue_number=4026,
        pr_number=4192,
        head_sha=SHA,
        event_id="independent-qa:1001.1:22",
        candidate={"evidence_refs": [
            "https://github.com/Blummer92/agent-os/pull/4192/commits/" + SHA,
        ]},
        qa_verdict="pass",
        qa_evidence_id="qa-run:1001.1:22",
    )
    values.update(changed)
    return VerifiedEngineeringOutcome(**values)


def _run_with_qa(reader, *, pr=None):
    pages = {"/actions/runs/1001": RUN, "/pulls/4192": PR if pr is None else pr}
    return inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=lambda path: deepcopy(pages[path]),
        read_verified_qa=reader,
    )


def test_signed_qa_v2_typed_port_is_observational_only():
    outcome = _typed_qa_outcome()
    calls = []

    def reader(pr, head):
        calls.append((pr, head))
        return outcome

    assert _run_with_qa(reader) == "independent-qa-outcome-observed-no-learning-proposal"
    assert calls == [(4192, SHA), (4192, SHA)]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"qa_verdict": "fail"}, "independent-qa-evidence-unverified"),
    ({"qa_verdict": None}, "independent-qa-evidence-unverified"),
    ({"qa_evidence_id": "self-attested"}, "independent-qa-evidence-unverified"),
    ({"repository": "outsider/repo"}, "independent-qa-evidence-unverified"),
    ({"pr_number": 3}, "independent-qa-evidence-unverified"),
    ({"head_sha": "b" * 40}, "independent-qa-evidence-unverified"),
    ({"assignment_id": ""}, "independent-qa-evidence-unverified"),
    ({"issue_number": 0}, "independent-qa-evidence-unverified"),
    ({"candidate": "self reported"}, "independent-qa-evidence-unverified"),
])
def test_qa_v2_binding_refusals(changes, reason):
    assert _run_with_qa(lambda *_: _typed_qa_outcome(**changes)) == reason


def test_dict_with_valid_looking_qa_fields_is_not_authenticated_type():
    fake = dict(
        repository="Blummer92/agent-os", pr_number=4192, head_sha=SHA,
        qa_verdict="pass", qa_evidence_id="qa-run:1001.1:22",
    )
    assert _run_with_qa(lambda *_: fake) == "independent-qa-evidence-unverified"


def test_qa_v2_reader_disagreement_between_reads_refuses():
    first = _typed_qa_outcome()
    second = _typed_qa_outcome(event_id="independent-qa:1001.1:23")
    calls = iter([first, second])
    assert _run_with_qa(lambda *_: next(calls)) == "independent-qa-evidence-changed"


def test_qa_v2_reader_unavailable_fails_closed():
    def unavailable(*_):
        raise RuntimeError("secret must not be leaked")

    assert _run_with_qa(unavailable) == "independent-qa-evidence-unavailable"


def test_qa_v2_reader_detects_changed_live_head_at_second_read():
    first_pr = deepcopy(PR)
    last_pr = deepcopy(PR)
    last_pr["head"]["sha"] = "c" * 40
    count = 0

    def source(path):
        nonlocal count
        if path == "/actions/runs/1001":
            return deepcopy(RUN)
        if path == "/pulls/4192":
            count += 1
            return deepcopy(first_pr if count == 1 else last_pr)
        pytest.fail("unanticipated GitHub read")

    calls = []
    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=source,
        read_verified_qa=lambda *_: calls.append("QA") or _typed_qa_outcome(),
    ) == "independent-qa-evidence-changed"
    assert calls == ["QA"]


def test_existing_workflow_not_connected_to_untrusted_issuer_ports():
    from inspect import signature
    assert "read_verified_qa" in signature(inspect_completed_run).parameters
    # In production main() passes no read_verified_qa; the existing code
    # must continue refusing even when GitHub Validation Gate succeeded.
    assert _run_with_qa(None) == "independent-lesson-finding-unavailable"
