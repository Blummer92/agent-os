"""Independent QA lane: admission, verdict, and the workflow's trust boundary."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest
import yaml

from agent_os_execution_service.ckr6_mutation_gate import (
    DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID,
)
from agent_os_execution_service.ckr6_production.learning import lesson_decision
from agent_os_execution_service.ckr6_production.owner_authorization import (
    owner_authorization_comment, owner_authorization_id,
)
from agent_os_execution_service.ckr6_production.qa_attestation import sign_independent_qa_result
from agent_os_execution_service.ckr6_production.qa_producer import (
    ASSESSMENT_ARTIFACT_MEMBER, ASSESSMENT_ARTIFACT_NAME, parse_assessment_artifact,
)
from agent_os_execution_service.ckr6_production.task_approval import ScopedTaskApproval
from agent_os_execution_service.lesson_learning_loop import capture_lesson_candidate
from scripts import agent_os_independent_qa as qa

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / ".github/workflows/agent-os-independent-qa.yml"
REPO, PR, ISSUE, TASK, RUN, JOB = "Blummer92/agent-os", 12, 34, "task-12", 56, 78
BASE, FIRST, HEAD = "b" * 40, "1" * 40, "a" * 40
NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)


def record(authorized=True, task=TASK, expires="2026-12-17T00:00:00Z"):
    fields = dict(decision_id="pending", task_id=task, repository=REPO, issue_number=ISSUE,
                  issue_digest="0" * 64, pr_number=PR, head_ref="work", base_ref="main",
                  base_sha=BASE, first_head_sha=FIRST, allowed_paths=("docs/a.md",),
                  approved_at="2026-12-16T00:00:00Z", expires_at=expires)
    fields["decision_id"] = owner_authorization_id(
        ScopedTaskApproval(**fields), owner_login=DEFAULT_ALLOWED_ACTOR)
    return owner_authorization_comment(ScopedTaskApproval(**fields), owner_login=DEFAULT_ALLOWED_ACTOR,
                                       execution_authorized=authorized)


class GitHub:
    def __init__(self, *bodies, path="docs/a.md"):
        self.comments = [self.comment(i + 1, body) for i, body in enumerate(bodies)]
        self.pull = {"number": PR, "state": "open", "body": f"Part of #{ISSUE}", "changed_files": 1,
                     "head": {"sha": HEAD, "ref": "work", "repo": {"full_name": REPO}},
                     "base": {"ref": "main", "sha": BASE}}
        self.path, self.related = path, {FIRST: "ahead"}

    @staticmethod
    def comment(number, body, user=DEFAULT_ALLOWED_ACTOR_ID, login=DEFAULT_ALLOWED_ACTOR):
        at = "2026-12-16T00:00:01Z"
        return {"id": number, "user": {"id": user, "login": login}, "body": body,
                "created_at": at, "updated_at": at}

    def read_pull(self, number):
        assert number == PR
        return self.pull

    def read_base_comparison(self, base, head):
        assert head == HEAD
        if base == BASE:
            return {"status": "ahead", "merge_base_commit": {"sha": BASE},
                    "files": [{"filename": self.path, "status": "modified"}]}
        return {"status": self.related.get(base, "diverged")}

    def read_json(self, path, params):
        if path == f"/repos/{REPO}":
            return {"owner": {"id": DEFAULT_ALLOWED_ACTOR_ID, "login": DEFAULT_ALLOWED_ACTOR,
                              "type": "User"}}
        assert path == f"/repos/{REPO}/issues/{ISSUE}/comments"
        return self.comments if params["page"] == 1 else []

    def list_run_jobs(self, run_id):
        assert run_id == str(RUN)
        return [{"id": 1, "name": "Check owner approval"}, {"id": JOB, "name": qa.JOB_NAME}]


EVENT = {"inputs": {"pr_number": str(PR), "expected_head_sha": HEAD}}
ADMISSION = {"assignment_id": TASK, "issue_number": ISSUE, "pr_number": PR, "head_sha": HEAD,
             "base_sha": BASE}


def test_current_owner_record_admits_the_exact_head():
    assert qa.admit(EVENT, GitHub(record()), now=NOW, run_sha=HEAD, run_ref='refs/heads/work') == ADMISSION


@pytest.mark.parametrize("change, reason", [
    (lambda g: g.comments.clear(), "no-current-owner-record"),
    (lambda g: g.comments.append(g.comment(9, record(False))), "no-current-owner-record"),
    (lambda g: g.comments.__setitem__(0, g.comment(1, record(expires="2026-12-16T01:00:00Z"))),
     "no-current-owner-record"),
    (lambda g: g.comments.__setitem__(0, g.comment(1, record(), user=5, login="someone")),
     "no-current-owner-record"),
    (lambda g: g.related.clear(), "no-current-owner-record"),
    (lambda g: g.comments.append(g.comment(9, record(task="task-13"))), "owner-record-ambiguous"),
    (lambda g: g.pull["head"].update(sha="c" * 40), "head-not-current"),
    (lambda g: g.pull.update(state="closed"), "head-not-current"),
    (lambda g: g.pull["head"].update(repo={"full_name": "x/agent-os"}), "fork"),
    (lambda g: g.pull["head"].update(repo=None), "fork"),
    (lambda g: g.pull["base"].update(ref="other"), "base-not-main"),
    (lambda g: g.pull.update(body="no issue"), "no-single-linked-issue"),
    (lambda g: g.pull.update(body=f"Part of #{ISSUE}\nPart of #99"), "no-single-linked-issue"),
    (lambda g: setattr(g, "path", "tests/conftest.py"), "test-authority-changed"),
    (lambda g: setattr(g, "path", ".github/workflows/x.yml"), "test-authority-changed"),
])
def test_anything_else_is_not_eligible(change, reason):
    github = GitHub(record())
    change(github)
    with pytest.raises(qa.NotEligible, match=f"^{reason}$"):
        qa.admit(EVENT, github, now=NOW, run_sha=HEAD, run_ref='refs/heads/work')


def test_an_edited_owner_record_or_truncated_file_list_stops_the_run():
    edited = GitHub(record())
    edited.comments[0]["updated_at"] = "2026-12-16T00:00:09Z"
    with pytest.raises(ValueError, match="^owner-record-source-unavailable$"):
        qa.admit(EVENT, edited, now=NOW, run_sha=HEAD, run_ref='refs/heads/work')
    truncated = GitHub(record())
    truncated.pull["changed_files"] = 2
    with pytest.raises(ValueError):
        qa.admit(EVENT, truncated, now=NOW, run_sha=HEAD, run_ref='refs/heads/work')


def results(directory, tests, *, skipped=(), status="PASS", code="0", suite="root"):
    directory.mkdir()
    cases = "".join(f'<testcase classname="t" name="{name}">{"<skipped/>" if name in skipped else ""}'
                    "</testcase>" for name in tests)
    (directory / "root.xml").write_text(f'<testsuite tests="{len(tests)}">{cases}</testsuite>')
    (directory / "manifest.tsv").write_text(
        "suite_name\tjunit_file\tjunit_exists\tstatus\texit_code\tclassification\n"
        f"{suite}\troot.xml\tyes\t{status}\t{code}\tEXECUTED_PASS\n")
    (directory / "exit-code").write_text(code + "\n")
    return directory


@pytest.mark.parametrize("head, verdict", [
    (dict(tests=["a", "b"]), "pass"),
    (dict(tests=["a", "b", "new"]), "pass"),
    (dict(tests=["a"]), "fail"),  # green, but a base test was deleted
    (dict(tests=["a", "b"], skipped=["b"]), "fail"),  # green, but a base test is now skipped
    (dict(tests=["a", "b"], suite="renamed"), "fail"),
    (dict(tests=["a", "b"], status="FAIL", code="1"), "fail"),
    (dict(tests=["a", "b"], status="FAIL", code="0"), "fail"),
])
def test_verdict(tmp_path, head, verdict):
    base = results(tmp_path / "base", ["a", "b"])
    got, _ = qa.judge(base, results(tmp_path / "head", **head), base_exit=0,
                      head_exit=int(head.get("code", "0")))
    assert got == verdict


@pytest.mark.parametrize("damage", [
    lambda d: (d / "manifest.tsv").unlink(),
    lambda d: (d / "manifest.tsv").write_text("suite_name\tjunit_file\n"),
    lambda d: (d / "root.xml").write_text("<testsuite"),
    lambda d: (d / "root.xml").write_text('<!DOCTYPE x><testsuite tests="0"/>'),
    lambda d: (d / "root.xml").unlink(),
    lambda d: (d / "manifest.tsv").write_text(
        (d / "manifest.tsv").read_text().replace("root.xml", "../base/root.xml")),
])
def test_missing_or_unreadable_results_give_no_verdict(tmp_path, damage):
    base, head = (results(tmp_path / name, ["a"]) for name in ("base", "head"))
    damage(head)
    with pytest.raises((ValueError, OSError)):
        qa.judge(base, head, base_exit=0, head_exit=0)


def test_an_unfinished_runner_gives_no_verdict(tmp_path):
    base, head = (results(tmp_path / name, ["a"]) for name in ("base", "head"))
    for codes in ((2, 0), (0, 2), (0, 137)):
        with pytest.raises(ValueError, match="did-not-finish"):
            qa.judge(base, head, base_exit=codes[0], head_exit=codes[1])


@pytest.mark.parametrize("code", ["124", "2", "", "killed"])
@pytest.mark.parametrize("side", ["base", "head"])
def test_one_unfinished_suite_gives_no_verdict(tmp_path, side, code):
    """The runner reports 1 overall even when a suite hit its time limit (124)."""
    for name in ("base", "head"):
        results(tmp_path / name, ["a"], **(dict(status="FAIL", code=code) if name == side else {}))
    with pytest.raises(ValueError, match="did-not-finish"):
        qa.judge(tmp_path / "base", tmp_path / "head", base_exit=0, head_exit=1)


def run(command, tmp_path, github, **env):
    (tmp_path / "event.json").write_text(json.dumps(EVENT))
    return qa.main(command, transport=github, clock=lambda: NOW, env={
        "GITHUB_EVENT_PATH": str(tmp_path / "event.json"), "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_RUN_ID": str(RUN), "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": REPO, "GITHUB_SHA": HEAD,
        "GITHUB_REF": "refs/heads/work", **env})


@pytest.mark.parametrize("tests, verdict", [(["a"], "pass"), ([], None), (["z"], "fail")])
def test_admit_then_assess_produces_exactly_what_the_host_signs(tmp_path, tests, verdict):
    github = GitHub(record())
    assert run(["admit"], tmp_path, github) == 0
    admission = (tmp_path / "out").read_text().removeprefix("admission=").strip()
    base, head = results(tmp_path / "base", ["a"]), results(tmp_path / "head", tests)
    command = ["assess", "--base", str(base), "--head", str(head), "--output", str(tmp_path / "a.json")]
    if verdict is None:
        with pytest.raises(ValueError):
            run(command, tmp_path, github, ADMISSION=admission)
        assert not (tmp_path / "a.json").exists()
        return
    assert run(command, tmp_path, github, ADMISSION=admission) == 0
    value = parse_assessment_artifact((tmp_path / "a.json").read_bytes())
    repo = {"full_name": REPO}
    signed = sign_independent_qa_result(
        task_id=TASK, repository=REPO, issue_number=ISSUE, pr_number=PR, head_sha=HEAD, event_id="e",
        candidate=value["finding_candidate"], qa_run_id=RUN, qa_run_attempt=1, qa_job_id=JOB,
        trusted_workflow_id=7, trusted_job_name=qa.JOB_NAME,
        read_run=lambda _: {"id": RUN, "workflow_id": 7, "run_attempt": 1, "head_sha": HEAD,
                            "repository": repo, "head_repository": repo, "status": "completed",
                            "conclusion": "success"},
        read_job=lambda _: {"id": JOB, "run_id": RUN, "head_sha": HEAD, "name": qa.JOB_NAME,
                            "status": "completed", "conclusion": "success"},
        read_current_head=lambda _: HEAD, read_independent_assessment=lambda _: value,
        read_authorized_task=lambda _: {"assignment_id": TASK, "repository": REPO,
                                        "issue_number": ISSUE, "pr_number": PR, "head_sha": HEAD},
        read_live_linked_issue=lambda _: ISSUE, signing_key=b"k" * 32)
    assert signed["payload"]["verdict"] == verdict
    # A test run cannot prove a reusable rule: it is recorded as such, never as a lesson.
    outcome = capture_lesson_candidate(value["finding_candidate"])
    assert outcome["lesson_proposal"] is None
    assert lesson_decision(outcome)["label"] == "no-lesson-warranted"


def test_a_grant_revoked_while_tests_ran_gives_no_assessment(tmp_path):
    github = GitHub(record())
    run(["admit"], tmp_path, github)
    github.comments.append(github.comment(9, record(False)))
    base, head = (results(tmp_path / name, ["a"]) for name in ("base", "head"))
    assert run(["assess", "--base", str(base), "--head", str(head), "--output", str(tmp_path / "a.json")],
               tmp_path, github, ADMISSION="{}") == 1
    assert not (tmp_path / "a.json").exists()


def test_a_binding_that_changed_while_tests_ran_gives_no_assessment(tmp_path):
    base, head = (results(tmp_path / name, ["a"]) for name in ("base", "head"))
    stale = json.dumps({**ADMISSION, "base_sha": "d" * 40}, sort_keys=True, separators=(",", ":"))
    with pytest.raises(ValueError, match="admission-changed"):
        run(["assess", "--base", str(base), "--head", str(head), "--output", str(tmp_path / "a.json")],
            tmp_path, GitHub(record()), ADMISSION=stale)
    assert not (tmp_path / "a.json").exists()


def test_ordinary_pull_requests_are_skipped_without_failing(tmp_path):
    assert run(["admit"], tmp_path, GitHub()) == 0
    assert (tmp_path / "out").read_text() == "admission=\n"


# ------------------------------------------------------------ workflow file

def flow():
    return yaml.safe_load(FLOW.read_text(encoding="utf-8"))


def test_the_definition_comes_from_main_and_holds_no_authority():
    document, text = flow(), FLOW.read_text(encoding="utf-8")
    assert set(document.get("on", document.get(True))) == {"workflow_dispatch"}
    assert document["permissions"] == {}
    for job in document["jobs"].values():
        assert set(job["permissions"].values()) == {"read"}
        assert "environment" not in job and "secrets" not in job
        assert job["runs-on"] == "ubuntu-latest"
    jobs = {name: {key: value for key, value in job.items() if key != "cache-mode"}
            for name, job in document["jobs"].items()}
    assert "secrets." not in text and "cache" not in json.dumps(jobs)
    assert "allow-unsafe-pr-checkout" not in text


def test_no_job_can_restore_or_save_an_actions_cache():
    # Pull request code runs in the base and head jobs; with cache-mode none
    # it cannot poison a cache that another run would restore.
    document = flow()
    assert document["cache-mode"] == "none"
    assert {name: job.get("cache-mode") for name, job in document["jobs"].items()} == {
        name: "none" for name in document["jobs"]}


def test_only_the_head_job_sees_pull_request_code():
    jobs = flow()["jobs"]
    for name, job in jobs.items():
        refs = [s["with"]["ref"] for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
        assert all(s["with"]["persist-credentials"] is False for s in job["steps"]
                   if s.get("uses", "").startswith("actions/checkout@"))
        assert ("${{ fromJSON(needs.admit.outputs.admission).head_sha }}" in refs) == (name == "head")
        # Event and PR values reach the shell only through the environment.
        assert not any("${{" in s.get("run", "") for s in job["steps"])
    assert jobs["head"]["permissions"] == jobs["base"]["permissions"] == {"contents": "read"}
    assert "env" not in jobs["head"]
    assert not any("GITHUB_TOKEN" in s.get("env", {}) for s in jobs["head"]["steps"])


def test_no_job_runs_subject_code_in_the_default_branch_context():
    """A main-ref dispatch shares main's Actions cache scope (cache poisoning).

    admit() already refuses refs/heads/main; the workflow also says so, so the
    guard is visible where GitHub evaluates it, before any checkout.
    """
    guard = "github.ref != format('refs/heads/{0}', github.event.repository.default_branch)"
    jobs = flow()["jobs"]
    for name in ("admit", "base", "head"):
        assert guard in jobs[name]["if"], name
    assert jobs["base"]["if"].startswith("needs.admit.outputs.admission != '' && ")
    assert jobs["head"]["if"].startswith("needs.admit.outputs.admission != '' && ")
    # assess has no if of its own: it needs base and head, so it skips with them.
    assert {"base", "head"} <= set(jobs["assess"]["needs"])


def test_the_assessment_matches_what_the_host_pins():
    job = flow()["jobs"]["assess"]
    assert job["name"] == qa.JOB_NAME and "if" not in job
    assert set(job["needs"]) == {"admit", "base", "head"}
    upload = job["steps"][-1]["with"]
    assert upload["name"] == ASSESSMENT_ARTIFACT_NAME and "overwrite" not in upload
    assert Path(upload["path"]).name == ASSESSMENT_ARTIFACT_MEMBER
    downloads = [s["with"]["artifact-ids"] for s in job["steps"] if "download-artifact" in s.get("uses", "")]
    assert downloads == ["${{ needs.base.outputs.artifact_id }}", "${{ needs.head.outputs.artifact_id }}"]
def test_pull_request_target_sha_mismatch_refuses_signed_qa():
    """The default-branch run SHA cannot authenticate a different PR head."""
    default_branch_head = "f" * 40
    repository = {"full_name": REPO}
    assessment = qa.assessment(
        ADMISSION, "pass", {"base_tests": 1, "head_tests": 1, "lost_tests": 0},
        run_id=RUN, job_id=JOB,
    )
    with pytest.raises(ValueError, match="^independent-qa-producer-evidence-unverified$"):
        sign_independent_qa_result(
            task_id=TASK, repository=REPO, issue_number=ISSUE, pr_number=PR,
            head_sha=HEAD, event_id="qa-event-1",
            candidate=assessment["finding_candidate"],
            qa_run_id=RUN, qa_run_attempt=1, qa_job_id=JOB,
            trusted_workflow_id=7, trusted_job_name=qa.JOB_NAME,
            read_run=lambda _: {
                "id": RUN, "workflow_id": 7, "run_attempt": 1,
                "head_sha": default_branch_head, "repository": repository,
                "head_repository": repository, "status": "completed",
                "conclusion": "success"},
            read_job=lambda _: {
                "id": JOB, "run_id": RUN, "head_sha": default_branch_head,
                "name": qa.JOB_NAME, "status": "completed",
                "conclusion": "success"},
            read_current_head=lambda _: HEAD,
            read_independent_assessment=lambda _: assessment,
            read_authorized_task=lambda _: {
                "assignment_id": TASK, "repository": REPO,
                "issue_number": ISSUE, "pr_number": PR, "head_sha": HEAD},
            read_live_linked_issue=lambda _: ISSUE,
            signing_key=b"k" * 32,
        )


# PR #4391 correction: a dispatch request is untrusted until the immutable
# GitHub run SHA, selected branch and current PR head are independently equal.
@pytest.mark.parametrize(("inputs", "sha", "ref", "reason"), [
    ({"pr_number": str(PR), "expected_head_sha": HEAD}, BASE, "refs/heads/work", "dispatch-sha-not-current"),
    ({"pr_number": str(PR), "expected_head_sha": HEAD}, HEAD, "refs/heads/main", "dispatch-ref-invalid"),
    ({"pr_number": str(PR), "expected_head_sha": HEAD}, HEAD, "refs/heads/other", "dispatch-ref-not-current"),
    ({"pr_number": "0", "expected_head_sha": HEAD}, HEAD, "refs/heads/work", "dispatch-pr-invalid"),
    ({"pr_number": "0012", "expected_head_sha": HEAD}, HEAD, "refs/heads/work", "dispatch-pr-invalid"),
    ({"pr_number": True, "expected_head_sha": HEAD}, HEAD, "refs/heads/work", "dispatch-pr-invalid"),
    ({"pr_number": str(PR), "expected_head_sha": "F" * 40}, HEAD, "refs/heads/work", "dispatch-sha-not-current"),
    ({"pr_number": str(PR), "expected_head_sha": HEAD, "override": "1"}, HEAD, "refs/heads/work", "dispatch-inputs-invalid"),
    ({"pr_number": 0, "expected_head_sha": HEAD}, HEAD, "refs/heads/work", "dispatch-pr-invalid"),
    ({"pr_number": 10_000_000, "expected_head_sha": HEAD}, HEAD, "refs/heads/work", "dispatch-pr-invalid"),
    ({"pr_number": str(PR), "expected_head_sha": "F" * 40}, "F" * 40, "refs/heads/work", "dispatch-sha-not-current"),
    ({"pr_number": str(PR), "expected_head_sha": HEAD}, HEAD, "refs/tags/work", "dispatch-ref-invalid"),
])
def test_dispatch_inputs_and_run_provenance_are_strict(inputs, sha, ref, reason):
    with pytest.raises(qa.NotEligible, match=f"^{reason}$"):
        qa.admit({"inputs": inputs}, GitHub(record()), now=NOW, run_sha=sha, run_ref=ref)


def test_dispatch_number_input_exact_run_branch_and_current_head():
    event = {"inputs": {"pr_number": PR, "expected_head_sha": HEAD}}
    assert qa.admit(event, GitHub(record()), now=NOW, run_sha=HEAD,
                    run_ref="refs/heads/work") == ADMISSION


def test_dispatch_refuses_head_branch_changed_after_run_started():
    github = GitHub(record())
    github.pull["head"]["ref"] = "new-branch"
    with pytest.raises(qa.NotEligible, match="dispatch-ref-not-current"):
        qa.admit(EVENT, github, now=NOW, run_sha=HEAD, run_ref="refs/heads/work")


def test_only_dispatch_event_from_exact_repository_can_reach_admission(tmp_path):
    with pytest.raises(ValueError, match="qa-issuer-event-not-trusted"):
        run(["admit"], tmp_path, GitHub(record()), GITHUB_EVENT_NAME="pull_request_target")
    with pytest.raises(ValueError, match="qa-issuer-event-not-trusted"):
        run(["admit"], tmp_path, GitHub(record()), GITHUB_REPOSITORY="other/repo")


def test_pinned_dispatch_run_can_meet_existing_strict_qa_v2_signer():
    assessment = qa.assessment(
        ADMISSION, "pass", {"base_tests": 1, "head_tests": 1, "lost_tests": 0},
        run_id=RUN, job_id=JOB,
    )
    repository = {"full_name": REPO}
    signed = sign_independent_qa_result(
        task_id=TASK, repository=REPO, issue_number=ISSUE, pr_number=PR,
        head_sha=HEAD, event_id="independent-qa-run-56",
        candidate=assessment["finding_candidate"],
        qa_run_id=RUN, qa_run_attempt=1, qa_job_id=JOB,
        trusted_workflow_id=7, trusted_job_name=qa.JOB_NAME,
        read_run=lambda _: {
            "id": RUN, "workflow_id": 7, "run_attempt": 1, "head_sha": HEAD,
            "event": "workflow_dispatch", "repository": repository,
            "head_repository": repository, "status": "completed", "conclusion": "success",
        },
        read_job=lambda _: {
            "id": JOB, "run_id": RUN, "head_sha": HEAD,
            "name": qa.JOB_NAME, "status": "completed", "conclusion": "success",
        },
        read_current_head=lambda _: HEAD,
        read_independent_assessment=lambda _: assessment,
        read_authorized_task=lambda _: {
            "assignment_id": TASK, "repository": REPO,
            "issue_number": ISSUE, "pr_number": PR, "head_sha": HEAD,
        },
        read_live_linked_issue=lambda _: ISSUE,
        signing_key=b"k" * 32,
    )
    assert signed["payload"]["head_sha"] == HEAD
    assert signed["payload"]["qa_run_id"] == RUN
    assert signed["payload"]["candidate"]["reusable_rule_proven"] is False


def test_dispatch_workflow_is_read_only_and_no_pr_has_signing_key():
    doc = flow()
    triggers = doc.get("on", doc.get(True))
    assert set(triggers) == {"workflow_dispatch"}
    assert set(triggers["workflow_dispatch"]["inputs"]) == {"pr_number", "expected_head_sha"}
    text = FLOW.read_text()
    assert "pull_request_target:" not in text
    assert "id-token: write" not in text
    assert "secrets." not in text
    for job in doc["jobs"].values():
        assert "environment" not in job
        assert set(job["permissions"].values()) <= {"read"}
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
            assert (chr(36) + "{{") not in step.get("run", "")


# Mutation controls for admission: exact reasons, edges and loop order.
class Reached(Exception):
    """The input checks passed and admission went on to read the pull request."""


class Stop:
    def read_pull(self, number):
        raise Reached(number)


def test_an_event_that_is_not_a_mapping_is_refused():
    with pytest.raises(qa.NotEligible, match="^dispatch-inputs-invalid$"):
        qa.admit(["inputs"], GitHub(record()), now=NOW, run_sha=HEAD, run_ref="refs/heads/work")


@pytest.mark.parametrize("number", [1, 9_999_999])
def test_the_pr_number_edges_pass_the_input_checks(number):
    event = {"inputs": {"pr_number": number, "expected_head_sha": HEAD}}
    with pytest.raises(Reached):
        qa.admit(event, Stop(), now=NOW, run_sha=HEAD, run_ref="refs/heads/work")


def test_a_pull_request_that_names_itself_has_no_linked_issue():
    github = GitHub(record())
    github.pull["body"] = f"Part of #{PR}"
    with pytest.raises(qa.NotEligible, match="^no-single-linked-issue$"):
        qa.admit(EVENT, github, now=NOW, run_sha=HEAD, run_ref="refs/heads/work")


def test_an_unreadable_owner_record_names_its_reason():
    github = GitHub(record())
    github.read_json = lambda path, params: {"owner": {"id": 1, "login": "x", "type": "User"}}
    with pytest.raises(ValueError, match="^owner-record-[a-z-]+$"):
        qa.admit(EVENT, github, now=NOW, run_sha=HEAD, run_ref="refs/heads/work")


def test_other_comments_before_the_owner_record_are_skipped():
    github = GitHub("Looks good to me.", record())
    assert qa.admit(EVENT, github, now=NOW, run_sha=HEAD, run_ref="refs/heads/work") == ADMISSION


def test_an_expired_assignment_before_the_current_one_is_skipped():
    github = GitHub(record(task="task-13", expires="2026-12-16T01:00:00Z"), record())
    assert qa.admit(EVENT, github, now=NOW, run_sha=HEAD, run_ref="refs/heads/work") == ADMISSION


@pytest.mark.parametrize("now, admitted", [
    (datetime(2026, 12, 16, tzinfo=timezone.utc), True),
    (datetime(2026, 12, 17, tzinfo=timezone.utc), False),
])
def test_the_grant_window_includes_its_start_and_excludes_its_end(now, admitted):
    if admitted:
        assert qa.admit(EVENT, GitHub(record()), now=now, run_sha=HEAD,
                        run_ref="refs/heads/work") == ADMISSION
    else:
        with pytest.raises(qa.NotEligible, match="^no-current-owner-record$"):
            qa.admit(EVENT, GitHub(record()), now=now, run_sha=HEAD, run_ref="refs/heads/work")


@pytest.mark.parametrize("field, value", [
    ("repository", "x/agent-os"), ("plan", "other-plan/v1"), ("issue_number", 99),
])
def test_a_grant_for_another_repository_plan_or_issue_is_not_current(monkeypatch, field, value):
    from agent_os_execution_service.ckr6_production import owner_authorization, task_approval

    fields = dict(decision_id="pending", task_id=TASK, repository=REPO, issue_number=ISSUE,
                  issue_digest="0" * 64, pr_number=PR, head_ref="work", base_ref="main",
                  base_sha=BASE, first_head_sha=FIRST, allowed_paths=("docs/a.md",),
                  approved_at="2026-12-16T00:00:00Z", expires_at="2026-12-17T00:00:00Z")
    with monkeypatch.context() as build:
        # Build the record as a different issuer would; admission must skip it.
        if field == "repository":
            build.setattr(task_approval, "GITHUB_REPOSITORY", value)
            fields["repository"] = value
        elif field == "plan":
            build.setattr(owner_authorization, "CKR6_COMMAND_PLAN", value)
        else:
            fields[field] = value
        fields["decision_id"] = owner_authorization_id(
            ScopedTaskApproval(**fields), owner_login=DEFAULT_ALLOWED_ACTOR)
        body = owner_authorization_comment(ScopedTaskApproval(**fields),
                                           owner_login=DEFAULT_ALLOWED_ACTOR,
                                           execution_authorized=True)
    with pytest.raises(qa.NotEligible, match="^no-current-owner-record$"):
        qa.admit(EVENT, GitHub(body), now=NOW, run_sha=HEAD, run_ref="refs/heads/work")


def test_actionable_junit_findings_are_separate_from_lesson_candidate(tmp_path):
    base = results(tmp_path / "base", ["test_broken", "test_missing"])
    head = results(tmp_path / "head", ["test_broken"], status="FAIL", code="1")
    report = head / "root.xml"
    report.write_text(report.read_text().replace(
        "</testcase>", '<failure message="untrusted detail"/></testcase>'))
    findings = qa.repair_findings(base, head)
    assert findings == [
        {"kind": "failed-test", "suite": "root", "test_id": "t::test_broken"},
        {"kind": "missing-test", "suite": "root", "test_id": "t::test_missing"},
    ]
    verdict, counts = qa.judge(base, head, base_exit=0, head_exit=1)
    assessment = qa.assessment(
        {"assignment_id": TASK, "pr_number": PR, "head_sha": HEAD, "issue_number": ISSUE},
        verdict, counts, run_id=RUN, job_id=JOB, findings=findings)
    assert assessment["repair_findings"] == findings
    assert "repair_findings" not in assessment["finding_candidate"]
    assert assessment["finding_candidate"]["reusable_rule_proven"] is False
    assert "untrusted detail" not in json.dumps(assessment)


def test_non_test_failure_does_not_emit_an_actionable_batch(tmp_path):
    base = results(tmp_path / "base", ["test_same"])
    head = results(tmp_path / "head", ["test_same"], status="FAIL", code="1")
    assert qa.repair_findings(base, head) == []
