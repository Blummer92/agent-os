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
STATUSES_PATH = f"/commits/{SHA}/statuses?per_page=100"
ACTIONS = {"login": "github-actions[bot]", "id": 41898282}


def _status(status_id=7, *, state="success", run=1001, attempt=1, creator=ACTIONS,
            context="agent-os/authoritative-aggregate"):
    return {"id": status_id, "state": state, "context": context, "creator": dict(creator),
            "target_url": f"https://github.com/Blummer92/agent-os/actions/runs/{run}/attempts/{attempt}"}


STATUSES = [_status()]
_PATHS = {"run": "/actions/runs/1001", "pr": "/pulls/4192", "statuses": STATUSES_PATH}


def _pages(**changed):
    pages = {"/actions/runs/1001": RUN, "/pulls/4192": PR, STATUSES_PATH: STATUSES}
    pages.update({_PATHS[key]: value for key, value in changed.items()})
    return pages


def test_green_ci_is_not_an_independent_finding():
    def read(path):
        return _pages()[path]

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
    rows = _pages(run=source, pr=pr)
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
    statuses_url = f"{root}{STATUSES_PATH}"
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append((request.full_url, request.get_method(), request.get_header("Authorization")))
            if mode == "denied":
                raise OSError(token)
            pages = {run_url: RUN, pr_url: PR, statuses_url: STATUSES}
            return BytesIO(json.dumps(pages[request.full_url]).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda _: Opener())
    main()
    urls = {"present": [run_url, pr_url, statuses_url], "denied": [run_url], "absent": []}[mode]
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



# Architecture QA follow-up: the run must have run the required aggregate,
# and the QA outcome comes only from #4422's authenticated QA-v2 readback.
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", None])
def test_non_successful_event_refuses_before_github_or_qa_reader(conclusion):
    event = deepcopy(EVENT)
    event["workflow_run"]["conclusion"] = conclusion
    calls = []

    def no_read(_):
        calls.append("github")
        raise AssertionError("non-successful run must not be read")

    def no_lookup(*_):
        calls.append("qa")
        raise AssertionError("non-successful run must not reach QA")

    result = inspect_completed_run(
        event, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=no_read, read_assignment_for_pr=no_lookup,
    )
    assert result == "untrusted-or-unsuccessful-run"
    assert calls == []


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", None])
def test_re_fetched_non_successful_run_refuses_even_with_successful_event(conclusion):
    source = {**RUN, "conclusion": conclusion}
    calls = []

    def read(path):
        calls.append(path)
        return _pages(run=source)[path]

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF, read=read,
        read_assignment_for_pr=lambda *_: pytest.fail("unexpected QA read"),
    ) == "untrusted-or-stale-source-run"
    assert calls == ["/actions/runs/1001"]


def _aggregate_result(statuses):
    # No QA ports: a run that passes the aggregate check ends at the default.
    return inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=lambda path: deepcopy(_pages(statuses=statuses)[path]),
    )


@pytest.mark.parametrize("statuses", [
    pytest.param([], id="draft-run-aggregate-skipped-no-status"),
    pytest.param([_status(state="pending")], id="aggregate-still-pending"),
    pytest.param([_status(state="failure")], id="aggregate-failed"),
    pytest.param([_status(), _status(8, state="failure")], id="newer-trusted-failure-wins"),
    pytest.param([_status(run=999)], id="success-certifies-another-run"),
    pytest.param([_status(attempt=2)], id="success-certifies-another-attempt"),
    pytest.param([_status(creator={"login": "Blummer92", "id": 32861845})],
                 id="success-from-untrusted-creator"),
    pytest.param([_status(context="agent-os/authoritative-aggregate-candidate")],
                 id="shadow-context-is-not-required-check"),
    pytest.param([{**_status(), "id": None}], id="unordered-trusted-status"),
    pytest.param({"statuses": [_status()]}, id="combined-status-shape-refused"),
])
def test_successful_run_without_the_required_aggregate_is_refused(statuses):
    assert _aggregate_result(statuses) == "required-aggregate-not-established"


def test_untrusted_later_status_cannot_mask_the_trusted_aggregate():
    statuses = [_status(), _status(9, state="failure", creator={"login": "someone", "id": 5})]
    assert _aggregate_result(statuses) == "independent-lesson-finding-unavailable"


def test_aggregate_read_failure_is_bounded():
    def read(path):
        if path == STATUSES_PATH:
            raise OSError("raw provider details")
        return deepcopy(_pages()[path])

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF, read=read,
    ) == "github-evidence-unavailable"


def test_probe_reader_may_read_only_the_exact_head_statuses(monkeypatch):
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            return BytesIO(b"[]")

    monkeypatch.setattr("urllib.request.build_opener", lambda _: Opener())
    assert _get(STATUSES_PATH, qa_read_token="t", expect=list) == []
    for path in (f"/commits/{SHA}/statuses", f"/commits/{SHA}/statuses?per_page=100&x=1",
                 "/commits/main/statuses?per_page=100", f"/commits/{SHA}/status"):
        with pytest.raises(Exception, match="qa-github-read-unavailable"):
            _get(path, qa_read_token="t", expect=list)
    assert calls == ["https://api.github.com/repos/Blummer92/agent-os" + STATUSES_PATH]


# --- The QA outcome is read only through #4422's authenticated readback. ---
# The signed store, key and GitHub ports are #4422's disposable fixtures;
# nothing here proves a deployed issuer.
from tests.test_agent_os_qa_v2_hosted_readback import (  # noqa: E402
    PR as QA_PR, HEAD as QA_HEAD, TASK, qualified, reader,
)

assert (QA_PR, QA_HEAD) == (4192, SHA)  # the two fixture worlds describe one PR head


def _run_with_qa(lookup, qa_reader, *, pr_pages=None):
    pr_reads = iter(pr_pages or [PR, PR])

    def read(path):
        if path == "/pulls/4192":
            return deepcopy(next(pr_reads))
        return deepcopy(_pages()[path])

    return inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF, read=read,
        read_assignment_for_pr=lookup, qa_reader=qa_reader,
    )


def test_signed_qa_v2_outcome_is_observed_without_a_learning_proposal(qualified):
    store, world = qualified
    calls = []

    def lookup(pr, head):
        calls.append((pr, head))
        return TASK

    result = _run_with_qa(lookup, reader(store, world))
    assert result == "independent-qa-outcome-observed-no-learning-proposal"
    # #4422's readback looks the assignment up twice and re-reads the signature.
    assert calls == [(4192, SHA), (4192, SHA)]


def test_no_protected_lookup_or_reader_keeps_the_default_refusal():
    assert _run_with_qa(None, None) == "independent-lesson-finding-unavailable"


@pytest.mark.parametrize("case", ["reader-missing", "lookup-missing", "wrong-task",
                                  "forged-reader", "wrong-key", "head-moved", "grant-revoked"])
def test_unauthenticated_or_mismatched_qa_is_unverified(qualified, case):
    store, world = qualified
    lookup, qa = (lambda *_: TASK), reader(store, world)
    if case == "reader-missing":
        qa = None
    elif case == "lookup-missing":
        lookup = None
    elif case == "wrong-task":
        lookup = lambda *_: "another-task"  # noqa: E731
    elif case == "forged-reader":
        qa = lambda task: reader(store, world)(task)  # noqa: E731 - right output, wrong type
    elif case == "wrong-key":
        qa = reader(store, world, key=b"another-synthetic-key-of-32-bytes!!!")
    elif case == "head-moved":
        world["head"] = "b" * 40
    elif case == "grant-revoked":
        world["authorized"] = {**world["authorized"], "assignment_id": "revoked"}
    assert _run_with_qa(lookup, qa) == "independent-qa-evidence-unverified"


@pytest.mark.parametrize("latest", [
    pytest.param([_status(), _status(8, state="failure")], id="newer-trusted-failure"),
    pytest.param([_status(8, state="pending")], id="newer-pending"),
    pytest.param([], id="trusted-status-removed"),
    pytest.param([_status(8, run=1002)], id="different-run"),
    pytest.param([_status(8, attempt=2)], id="different-attempt"),
    pytest.param([_status(8, creator={"login": "other", "id": 10})],
                 id="untrusted-status"),
    pytest.param([{"context": "agent-os/authoritative-aggregate", "state": "success"}],
                 id="malformed-unattributed-status"),
])
def test_aggregate_drift_after_signed_qa_refuses(qualified, latest):
    """A green snapshot before QA cannot authorize an observation after drift."""
    store, world = qualified
    status_reads, lookups = [], []

    def read(path):
        if path == STATUSES_PATH:
            status_reads.append(path)
            return deepcopy(STATUSES if len(status_reads) == 1 else latest)
        return deepcopy(_pages()[path])

    def lookup(pr, head):
        lookups.append((pr, head))
        return TASK

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=read, read_assignment_for_pr=lookup, qa_reader=reader(store, world),
    ) == "independent-qa-evidence-changed"
    assert status_reads == [STATUSES_PATH, STATUSES_PATH]
    assert lookups == [(4192, SHA), (4192, SHA)]


def test_aggregate_unavailable_after_signed_qa_is_fail_closed(qualified):
    store, world = qualified
    status_reads = 0

    def read(path):
        nonlocal status_reads
        if path == STATUSES_PATH:
            status_reads += 1
            if status_reads == 2:
                raise OSError("provider diagnostic must not leak")
        return deepcopy(_pages()[path])

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=read, read_assignment_for_pr=lambda *_: TASK,
        qa_reader=reader(store, world),
    ) == "independent-qa-evidence-unavailable"
    assert status_reads == 2


def test_aggregate_revalidated_on_successful_signed_qa_observation(qualified):
    store, world = qualified
    status_reads = []

    def read(path):
        if path == STATUSES_PATH:
            status_reads.append(path)
        return deepcopy(_pages()[path])

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=read, read_assignment_for_pr=lambda *_: TASK,
        qa_reader=reader(store, world),
    ) == "independent-qa-outcome-observed-no-learning-proposal"
    assert status_reads == [STATUSES_PATH, STATUSES_PATH]


def test_live_head_change_after_the_signed_read_refuses(qualified):
    store, world = qualified
    moved = deepcopy(PR)
    moved["head"]["sha"] = "c" * 40
    assert _run_with_qa(lambda *_: TASK, reader(store, world), pr_pages=[PR, moved]) == (
        "independent-qa-evidence-changed")


def test_qa_readback_failure_is_bounded(qualified):
    store, world = qualified

    def lookup(*_):
        raise RuntimeError("secret must not be leaked")

    assert _run_with_qa(lookup, reader(store, world)) == "independent-qa-evidence-unverified"


def test_probe_workflow_passes_no_qa_ports():
    from inspect import signature
    parameters = signature(inspect_completed_run).parameters
    assert {"read_assignment_for_pr", "qa_reader"} <= set(parameters)
    assert "read_verified_qa" not in parameters
    from inspect import getsource
    main_source = getsource(main)
    assert "read_assignment_for_pr" not in main_source and "qa_reader" not in main_source


# --- Mutation-campaign follow-up: exact reasons, boundaries, single faults. ---

def _inspect(event=EVENT, **pages):
    rows = _pages(**pages)
    return inspect_completed_run(
        event, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=lambda path: deepcopy(rows[path]),
    )


def _event(**notice):
    event = deepcopy(EVENT)
    event["workflow_run"].update(notice)
    return event


def _bound(run_id=1001, attempt=1):
    """A fully valid run whose id and attempt are the given values."""
    notice = {**RUN, "id": run_id, "run_attempt": attempt}
    event = {**deepcopy(EVENT), "workflow_run": notice}
    rows = {f"/actions/runs/{run_id}": notice, "/pulls/4192": PR,
            STATUSES_PATH: [_status(run=run_id, attempt=attempt)]}
    return inspect_completed_run(event, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
                                 read=lambda path: deepcopy(rows[path]))


@pytest.mark.parametrize(("event", "reason"), [
    ({**EVENT, "repository": {"id": 44}}, "untrusted-completion-event"),
    ({**EVENT, "action": "requested"}, "untrusted-completion-event"),
    ({**EVENT, "workflow_run": "not a mapping"}, "untrusted-completion-event"),
    ({**EVENT, "repository": None}, "untrusted-completion-event"),
])
def test_untrusted_completion_event_has_one_exact_reason(event, reason):
    assert _inspect(event) == reason


@pytest.mark.parametrize("notice", [
    {"head_sha": "A" * 40}, {"head_sha": None}, {"head_sha": "a" * 39},
    {"run_attempt": 0}, {"run_attempt": "1"}, {"run_attempt": 2**31},
    {"id": 0}, {"id": "1001"}, {"id": 2**63},
])
def test_invalid_run_binding_boundaries(notice):
    assert _inspect(_event(**notice)) == "invalid-run-binding"


@pytest.mark.parametrize(("run_id", "attempt"), [(1, 1), (2**63 - 1, 1), (1001, 999_999), (1001, 63)])
def test_largest_and_smallest_valid_run_bindings_are_accepted(run_id, attempt):
    assert _bound(run_id, attempt) == "independent-lesson-finding-unavailable"


@pytest.mark.parametrize("changes", [
    {"status": "in_progress"}, {"head_sha": "b" * 40}, {"repository": None},
])
def test_each_source_run_fault_alone_refuses(changes):
    assert _inspect(run={**RUN, **changes}) == "untrusted-or-stale-source-run"


@pytest.mark.parametrize(("number", "reason"), [
    ("4192", "ambiguous-pr-binding"), (0, "ambiguous-pr-binding"),
    (10_000_000, "ambiguous-pr-binding"), (None, "ambiguous-pr-binding"),
])
def test_pr_number_bounds_refuse_with_the_exact_reason(number, reason):
    assert _inspect(run={**RUN, "pull_requests": [{"number": number}]}) == reason


@pytest.mark.parametrize("number", [1, 9_999_999])
def test_pr_number_bounds_accept_the_edges(number):
    run = {**RUN, "pull_requests": [{"number": number}]}
    pr = {**PR, "number": number}
    rows = {"/actions/runs/1001": run, f"/pulls/{number}": pr, STATUSES_PATH: STATUSES}
    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=lambda path: deepcopy(rows[path]),
    ) == "independent-lesson-finding-unavailable"


_ONE_PR_FAULT = [
    {"base": {"ref": "develop", "repo": REPO}},
    {"base": {"ref": "main", "repo": {"id": 44}}},
    {"head": {"sha": SHA, "repo": {"id": 44}}},
    {"state": "closed"},
    {"number": 1},
]


@pytest.mark.parametrize("changes", _ONE_PR_FAULT)
def test_each_live_pr_fault_alone_refuses_the_binding(changes):
    assert _inspect(pr={**PR, **changes}) == "untrusted-or-stale-pr-head"


@pytest.mark.parametrize("changes", _ONE_PR_FAULT)
def test_each_live_pr_fault_alone_refuses_after_the_signed_read(qualified, changes):
    store, world = qualified
    assert _run_with_qa(lambda *_: TASK, reader(store, world),
                        pr_pages=[PR, {**PR, **changes}]) == "independent-qa-evidence-changed"


def test_failure_after_the_signed_read_is_bounded(qualified):
    store, world = qualified
    calls = []

    def read(path):
        if path == "/pulls/4192":
            calls.append(path)
            if len(calls) == 2:
                raise RuntimeError("secret must not be leaked")
            return deepcopy(PR)
        return deepcopy(_pages()[path])

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF, read=read,
        read_assignment_for_pr=lambda *_: TASK, qa_reader=reader(store, world),
    ) == "independent-qa-evidence-unavailable"


# main(): exact payload bounds, measured in bytes.
_MAX = 512 * 1024


def _event_of_size(size, *, pad_char="x"):
    base = json.dumps({**EVENT, "pad": ""}, ensure_ascii=False).encode()
    width = len(pad_char.encode())
    count, extra = divmod(size - len(base), width)
    assert extra == 0, "choose a size the pad character fills exactly"
    raw = json.dumps({**EVENT, "pad": pad_char * count}, ensure_ascii=False).encode()
    assert len(raw) == size
    return raw


def _main_disposition(tmp_path, monkeypatch, raw):
    event = tmp_path / "event.json"
    event.write_bytes(raw)
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", WORKFLOW_REF)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    main()
    return summary.read_text().split("`")[1]


def test_event_of_exactly_the_limit_is_read(tmp_path, monkeypatch):
    # Accepted, then refused only because no read token is present.
    assert _main_disposition(tmp_path, monkeypatch, _event_of_size(_MAX)) == "github-evidence-unavailable"


@pytest.mark.parametrize("pad_char", ["x", "é"])
def test_event_over_the_limit_in_bytes_is_never_parsed(tmp_path, monkeypatch, pad_char):
    # "é" keeps the character count under the limit while the bytes exceed it.
    size = _MAX + 2 if pad_char == "é" and (_MAX + 1 - len(json.dumps({**EVENT, "pad": ""}).encode())) % 2 else _MAX + 1
    raw = _event_of_size(size, pad_char=pad_char)
    assert len(raw.decode()) <= _MAX or pad_char == "x"
    assert _main_disposition(tmp_path, monkeypatch, raw) == "untrusted-completion-event"


def test_probe_reads_a_statuses_page_larger_than_the_default_limit(tmp_path, monkeypatch):
    event = tmp_path / "event.json"
    event.write_text(json.dumps(EVENT))
    summary = tmp_path / "summary"
    for name, value in (("GITHUB_EVENT_PATH", str(event)), ("GITHUB_STEP_SUMMARY", str(summary)),
                        ("GITHUB_EVENT_NAME", "workflow_run"), ("GITHUB_WORKFLOW_REF", WORKFLOW_REF),
                        ("GITHUB_TOKEN", "fixture-read-token")):
        monkeypatch.setenv(name, value)
    root = "https://api.github.com/repos/Blummer92/agent-os"
    others = [_status(100 + n, creator={"login": "other", "id": n}, context=f"ci/{n}") for n in range(400)]
    big = [_status(), *others]
    assert len(json.dumps(big)) > 64 * 1024
    pages = {f"{root}/actions/runs/1001": RUN, f"{root}/pulls/4192": PR, f"{root}{STATUSES_PATH}": big}

    class Opener:
        def open(self, request, timeout):
            return BytesIO(json.dumps(pages[request.full_url]).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda _: Opener())
    main()
    assert "`independent-lesson-finding-unavailable`" in summary.read_text()


# _get(): request shape and exact refusals.
def _capture_get(monkeypatch, body):
    seen = {}

    class Opener:
        def open(self, request, timeout):
            seen.update(request=request, timeout=timeout)
            return BytesIO(body)

    def build(handler):
        seen["handler"] = handler
        return Opener()

    monkeypatch.setattr("urllib.request.build_opener", build)
    return seen


def test_get_sends_the_exact_request(monkeypatch):
    from scripts.agent_os_notion_lessons_write.live import _NoRedirect
    seen = _capture_get(monkeypatch, b"{}")
    assert _get("/pulls/4192", qa_read_token="fixture-read-token") == {}
    request = seen["request"]
    assert request.full_url == "https://api.github.com/repos/Blummer92/agent-os/pulls/4192"
    assert request.get_header("Accept") == "application/vnd.github+json"
    assert request.get_header("User-agent") == "agent-os-lessons-write"
    assert request.get_header("Authorization") == "Bearer fixture-read-token"
    assert request.get_method() == "GET"
    assert seen["timeout"] == 15
    assert type(seen["handler"]) is _NoRedirect


def _blocked_reason(call):
    with pytest.raises(Exception) as caught:
        call()
    return str(caught.value)


def test_get_refusals_carry_exact_reasons(monkeypatch):
    assert _blocked_reason(lambda: _get("/issues/1", qa_read_token="t")) == "qa-github-read-unavailable"
    assert _blocked_reason(lambda: _get("/pulls/1", qa_read_token="")) == "qa-github-read-unavailable"
    _capture_get(monkeypatch, b"[]")
    assert _blocked_reason(lambda: _get("/pulls/1")) == "canonical-owner-request-unavailable"
    _capture_get(monkeypatch, b"x" * 11)
    assert _blocked_reason(lambda: _get("/pulls/1", max_bytes=10)) == "canonical-owner-request-unavailable"


def test_get_accepts_a_body_of_exactly_max_bytes(monkeypatch):
    body = json.dumps({"k": "v" * 20}).encode()
    _capture_get(monkeypatch, body)
    assert _get("/pulls/1", max_bytes=len(body)) == {"k": "v" * 20}


# Spy tests: the exact request, read size and summary encoding are part of
# the contract, so a change that happens to behave alike today still fails.
def test_get_builds_the_request_with_exact_header_names_and_method(monkeypatch):
    import urllib.request
    seen = {}

    class Request(urllib.request.Request):
        def __init__(self, url, *, headers, **kwargs):
            seen.update(headers=dict(headers), kwargs=kwargs)
            super().__init__(url, headers=headers, **kwargs)

    monkeypatch.setattr(urllib.request, "Request", Request)
    _capture_get(monkeypatch, b"{}")
    _get("/pulls/4192", qa_read_token="fixture-read-token")
    assert seen["headers"] == {
        "Accept": "application/vnd.github+json",
        "User-Agent": "agent-os-lessons-write",
        "Authorization": "Bearer fixture-read-token",
    }
    assert seen["kwargs"] == {"method": "GET"}


def test_get_reads_at_most_one_byte_over_the_limit(monkeypatch):
    sizes = []

    class Body(BytesIO):
        def read(self, size=-1):
            sizes.append(size)
            return super().read(size)

    class Opener:
        def open(self, request, timeout):
            return Body(b"{}")

    monkeypatch.setattr("urllib.request.build_opener", lambda _: Opener())
    _get("/pulls/1", max_bytes=10)
    assert sizes == [11]


def test_main_reads_the_event_in_bytes_and_writes_a_utf8_summary(tmp_path, monkeypatch):
    import builtins
    from scripts.agent_os_notion_lessons_write import qa_readiness
    event = tmp_path / "event.json"
    event.write_text(json.dumps(EVENT))
    summary = tmp_path / "summary"
    for name, value in (("GITHUB_EVENT_PATH", str(event)), ("GITHUB_STEP_SUMMARY", str(summary)),
                        ("GITHUB_EVENT_NAME", "workflow_run"), ("GITHUB_WORKFLOW_REF", WORKFLOW_REF)):
        monkeypatch.setenv(name, value)
    opened, reads = [], []

    class Recording:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.stream.close()

        def read(self, size=-1):
            reads.append(size)
            return self.stream.read(size)

        def write(self, text):
            return self.stream.write(text)

    def spy_open(path, *args, **kwargs):
        opened.append((Path(path).name, args, kwargs))
        return Recording(builtins.open(path, *args, **kwargs))

    monkeypatch.setattr(qa_readiness, "open", spy_open, raising=False)
    monkeypatch.setattr(qa_readiness, "inspect_completed_run", lambda event, **_: "fixture-disposition")
    main()
    assert opened == [("event.json", ("rb",), {}), ("summary", ("a",), {"encoding": "utf-8"})]
    assert reads == [512 * 1024 + 1]


def test_main_passes_none_for_an_unreadable_event(tmp_path, monkeypatch):
    from scripts.agent_os_notion_lessons_write import qa_readiness
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    seen = []
    monkeypatch.setattr(qa_readiness, "inspect_completed_run",
                        lambda event, **_: seen.append(event) or "fixture-disposition")
    main()
    assert seen == [None]
    oversized = tmp_path / "big.json"
    oversized.write_bytes(b" " * (512 * 1024 + 1))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(oversized))
    main()
    assert seen == [None, None]
