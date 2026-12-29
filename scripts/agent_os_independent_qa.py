"""Admit and judge one pull request head for the Independent QA workflow.

Runs only from the trusted default-branch checkout of
``.github/workflows/agent-os-independent-qa.yml``. It never imports or executes
the pull request: its test reports are parsed as untrusted data. The verdict is
evidence for ``qa_producer``, which re-reads the run, the head, the issue and
the owner grant before it signs. It authorizes nothing.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
import csv
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import sys
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_os_execution_service.ckr6_mutation_gate import _pr_parent_issue  # noqa: E402
from agent_os_execution_service.ckr6_production.config import GITHUB_REPOSITORY  # noqa: E402
from agent_os_execution_service.ckr6_production.github_transport import (  # noqa: E402
    GitHubRestTransport, env_token_source,
)
from agent_os_execution_service.ckr6_production.http import UrllibHttpClient  # noqa: E402
from agent_os_execution_service.ckr6_production.lesson_review import regression_ref  # noqa: E402
from agent_os_execution_service.ckr6_production.owner_authorization import (  # noqa: E402
    CKR6_COMMAND_PLAN, CKR6_TASK_OPERATION, strict_owner_read_json,
)
from agent_os_execution_service.execution_authorization_source import (  # noqa: E402
    _parse_trusted_comment, _read_authorization_snapshot,
)
from agent_os_execution_service.host_github_read_transport import HostGitHubReadTransport  # noqa: E402
from scripts.agent_os_ci_junit_diff import _testcases  # noqa: E402
from scripts.agent_os_independent_qa_regression import MAX_FILES, TEST_FILE  # noqa: E402
from scripts.agent_os_issue_labels.pr_branch_refresh_provider import (  # noqa: E402
    project_github_changed_paths,
)
from scripts.agent_os_trusted_status_publisher import touches_authority  # noqa: E402

JOB_NAME = "Independent QA"
_MAX_REPORT_BYTES = 32 * 1024 * 1024
_MAX_REGRESSIONS = 16


class NotEligible(Exception):
    """This pull request is not an owner-approved assignment this lane can judge."""


def _current_assignment(source: HostGitHubReadTransport, transport: object, *,
                        issue: int, head: str, now: datetime) -> str:
    """The one assignment whose newest owner record on ``issue`` covers ``head``."""
    snapshot, reason = _read_authorization_snapshot(source, GITHUB_REPOSITORY, issue)
    if snapshot is None:
        raise ValueError(f"owner-record-{reason.value}")
    newest: dict[str, object] = {}
    for comment in sorted(snapshot.comments, key=lambda item: item.comment_id):
        record = _parse_trusted_comment(comment)
        # The host transport keeps only the owner's own comments, and
        # strict_owner_read_json refuses an edited owner record outright.
        if record is None or record.authorized_operation != CKR6_TASK_OPERATION:
            continue
        newest[record.authorized_invocation_id] = record
    found = []
    for task, record in newest.items():
        grant = record.evidence
        # Python 3.11 and later read a trailing "Z" as UTC.
        start, end = (datetime.fromisoformat(value)
                      for value in (grant.authorized_at, grant.expires_at))
        if (grant.execution_authorized is not True or not start <= now < end
                or grant.command_plan_id != CKR6_COMMAND_PLAN
                or grant.repository != GITHUB_REPOSITORY or record.issue_number != issue):
            continue
        # The record names the first head of its own pull request.
        if grant.expected_sha == head or transport.read_base_comparison(
                grant.expected_sha, head).get("status") == "ahead":
            found.append(task)
    if len(found) != 1:
        raise NotEligible("no-current-owner-record" if not found else "owner-record-ambiguous")
    return found[0]


def admit(event: Mapping[str, object], transport: object, *, now: datetime,
          run_sha: str, run_ref: str) -> dict[str, object]:
    """Admit an exact-SHA workflow_dispatch run from the *current* PR branch.

    The dispatch inputs are merely requests: GitHub's actual run commit and
    current PR ref must independently match before any owner-grant lookup.
    This function is not the protected issuer or the signer.
    """
    supplied = event.get("inputs") if isinstance(event, Mapping) else None
    if not isinstance(supplied, Mapping) or set(supplied) != {
        "pr_number", "expected_head_sha",
    }:
        raise NotEligible("dispatch-inputs-invalid")
    raw_pr = supplied.get("pr_number")
    if type(raw_pr) is int and 0 < raw_pr < 10_000_000:
        pr = raw_pr
    elif (type(raw_pr) is str
          and re.fullmatch(r"[1-9][0-9]{0,6}", raw_pr) is not None):
        pr = int(raw_pr)
    else:
        raise NotEligible("dispatch-pr-invalid")
    head = supplied.get("expected_head_sha")
    if (type(head) is not str
            or re.fullmatch(r"[a-f0-9]{40}", head) is None
            or type(run_sha) is not str or run_sha != head):
        raise NotEligible("dispatch-sha-not-current")
    if (type(run_ref) is not str or not run_ref.startswith("refs/heads/")
            or run_ref == "refs/heads/main"):
        raise NotEligible("dispatch-ref-invalid")
    pull = transport.read_pull(pr)
    if pull.get("number") != pr or pull["state"] != "open" or pull["head"]["sha"] != head:
        raise NotEligible("head-not-current")
    if (type(pull["head"].get("ref")) is not str
            or run_ref != "refs/heads/" + pull["head"]["ref"]):
        raise NotEligible("dispatch-ref-not-current")
    if (pull["head"].get("repo") or {}).get("full_name") != GITHUB_REPOSITORY:
        raise NotEligible("fork")
    if pull["base"]["ref"] != "main":
        raise NotEligible("base-not-main")
    try:
        issue = _pr_parent_issue(pull, pr)
    except ValueError:
        issue = None
    if issue is None:
        raise NotEligible("no-single-linked-issue")
    source = HostGitHubReadTransport(read_json=strict_owner_read_json(transport.read_json))
    task = _current_assignment(source, transport, issue=issue, head=head, now=now)
    diff = transport.read_base_comparison(pull["base"]["sha"], head)
    changed = project_github_changed_paths(diff["files"], expected_row_count=pull["changed_files"])
    if touches_authority(set(changed)):
        # The change could alter how its own tests are run or reported.
        raise NotEligible("test-authority-changed")
    return {"assignment_id": task, "issue_number": issue, "pr_number": pr, "head_sha": head,
            "base_sha": diff["merge_base_commit"]["sha"]}


def _report(path: Path) -> bytes:
    if path.stat().st_size > _MAX_REPORT_BYTES:
        raise ValueError("test-report-too-large")
    data = path.read_bytes()
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("test-report-declaration-refused")
    return data


def _executed(directory: Path) -> tuple[dict[str, set[str]], bool]:
    """Tests that really ran, by suite, and whether every suite and check passed."""
    with (directory / "manifest.tsv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    if not rows or len({row["suite_name"] for row in rows}) != len(rows):
        raise ValueError("test-manifest-invalid")
    suites: dict[str, set[str]] = {}
    for row in rows:
        if row["suite_name"].startswith("test selection completeness: "):
            continue
        if row["exit_code"] not in ("0", "1"):  # For example 124, the suite time limit.
            raise ValueError("test-suite-did-not-finish")
        name = row["junit_file"]
        report = directory / name
        if Path(name).name != name or report.is_symlink():
            raise ValueError("test-report-path-invalid")
        ran: set[str] = set()
        if report.is_file():
            ran = {test for test, skipped in _testcases(_report(report)) if not skipped}
        suites[row["suite_name"]] = ran
    return suites, all(row["status"] == "PASS" for row in rows)


def judge(base: Path, head: Path, *, base_exit: int, head_exit: int) -> tuple[str, dict[str, int]]:
    """Pass only if the head is green AND still runs every test its base ran.

    A missing or unreadable report raises: no verdict is better than a guess.
    """
    if base_exit not in (0, 1) or head_exit not in (0, 1):
        raise ValueError("test-runner-did-not-finish")
    before, _ = _executed(base)
    after, green = _executed(head)
    if not any(before.values()) or not any(after.values()):
        raise ValueError("no-tests-executed")
    lost = sum(len(tests - after.get(suite, set())) for suite, tests in before.items())
    counts = {"base_tests": sum(map(len, before.values())),
              "head_tests": sum(map(len, after.values())), "lost_tests": lost}
    return ("pass" if head_exit == 0 and green and lost == 0 else "fail"), counts


def _head_ref(admission: Mapping[str, object]) -> str:
    return f"https://github.com/{GITHUB_REPOSITORY}/pull/{admission['pr_number']}/commits/{admission['head_sha']}"


def _functions(path: str, report: Path) -> dict[str, set[str]]:
    """Every result of each test function in one report, its parameters merged."""
    if report.is_symlink():
        raise ValueError("test-report-path-invalid")
    data = _report(report)
    _testcases(data)  # The strict shape checks.
    results: dict[str, set[str]] = {}
    for case in ElementTree.fromstring(data).iter("testcase"):
        module = case.attrib.get("classname", "").split(".")
        if Path(path).stem not in module:
            continue
        classes = module[module.index(Path(path).stem) + 1:]
        test = "::".join([path, *classes, case.attrib["name"].split("[", 1)[0]])
        kinds = {child.tag for child in case} & {"failure", "error", "skipped"}
        results.setdefault(test, set()).update(kinds or {"passed"})
    return results


def regression_refs(head: Path, *, base_sha: str, head_ref: str) -> tuple[str, ...]:
    """Tests that fail on the base source and pass on the head, as digests bound to that head.

    The pull request's own tests produced this, so it proves no rule. Anything
    missing or unreadable is simply no evidence.
    """
    directory, found = head / "regression", []
    try:
        if (directory / "base-sha").read_text(encoding="ascii").strip() != base_sha:
            return ()
        files = (directory / "files.txt").read_text(encoding="utf-8").splitlines()
        if len(files) > MAX_FILES or not all(TEST_FILE.fullmatch(name) for name in files):
            return ()
        for number, path in enumerate(files):
            before, after = (_functions(path, directory / f"{side}-{number}.xml") for side in ("base", "head"))
            found += [test for test, kinds in after.items()
                      if kinds == {"passed"} and "failure" in before.get(test, ())]
    except (OSError, ValueError):
        return ()
    return tuple(regression_ref(head_ref, test) for test in sorted(found)[:_MAX_REGRESSIONS])


def assessment(admission: Mapping[str, object], verdict: str, counts: Mapping[str, int], *,
               run_id: int, job_id: int, regressions: tuple[str, ...] = ()) -> dict[str, object]:
    """The exact object ``qa_attestation.sign_independent_qa_result`` accepts.

    The finding holds numbers only. Test names and messages come from the pull
    request and are never copied. Running tests cannot prove a reusable rule,
    so this lane never claims one. ``regressions`` only lets a separate review
    on the host prove one.
    """
    pr, head, ref = admission["pr_number"], admission["head_sha"], _head_ref(admission)
    passed = verdict == "pass"
    return {
        "assignment_id": admission["assignment_id"], "repository": GITHUB_REPOSITORY,
        "issue_number": admission["issue_number"], "pr_number": pr, "head_sha": head,
        "qa_run_id": run_id, "qa_job_id": job_id, "qualified": True, "verdict": verdict,
        "finding_candidate": {
            "source_reference": ref, "evidence_refs": [ref, *(regressions if passed else ())],
            "signal": "ordinary-pass" if passed else "substantive-review-finding",
            "failure_signature": f"independent-qa-{verdict}",
            "ecosystem": "python", "capability_kind": "full-test-suite",
            "severity": "low" if passed else "medium", "owner_agent": "independent-qa-workflow",
            "lesson_summary": f"Independent QA verdict: {verdict}.",
            "what_happened": (
                f"The full test suite ran on the base ({counts['base_tests']} tests) and on this "
                f"head ({counts['head_tests']} tests). {counts['lost_tests']} base tests no longer "
                f"run. Verdict: {verdict}."),
            "reusable_rule_proven": False,
        },
    }


def _exit_code(directory: Path) -> int:
    text = (directory / "exit-code").read_text(encoding="ascii").strip()
    if not text.isdecimal() or len(text) > 3:
        raise ValueError("test-exit-code-invalid")
    return int(text)


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None,
         transport: object | None = None, clock: Callable[[], datetime] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("admit")
    run = sub.add_parser("assess")
    for name in ("--base", "--head", "--output"):
        run.add_argument(name, type=Path, required=True)
    args = parser.parse_args(argv)
    now = (clock or (lambda: datetime.now(timezone.utc)))()
    if transport is None:
        http = UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024)
        transport = GitHubRestTransport(http, repository=GITHUB_REPOSITORY,
                                        token_source=env_token_source(env))
    if (env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("GITHUB_REPOSITORY") != GITHUB_REPOSITORY):
        raise ValueError("qa-issuer-event-not-trusted")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    try:
        admission = admit(event, transport, now=now,
                          run_sha=env.get("GITHUB_SHA"),
                          run_ref=env.get("GITHUB_REF"))
    except NotEligible as exc:
        print(f"not eligible: {exc}")
        if args.command == "assess":
            return 1  # The head, issue or grant changed while the tests ran.
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write("admission=\n")
        return 0
    encoded = json.dumps(admission, sort_keys=True, separators=(",", ":"))
    if args.command == "admit":
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(f"admission={encoded}\n")
        print(encoded)
        return 0
    if encoded != env["ADMISSION"]:
        raise ValueError("admission-changed")
    run_id = int(env["GITHUB_RUN_ID"])
    jobs = [job["id"] for job in transport.list_run_jobs(str(run_id)) if job.get("name") == JOB_NAME]
    if len(jobs) != 1:
        raise ValueError("qa-job-not-unique")
    verdict, counts = judge(args.base, args.head, base_exit=_exit_code(args.base),
                            head_exit=_exit_code(args.head))
    regressions = regression_refs(args.head, base_sha=admission["base_sha"], head_ref=_head_ref(admission))
    result = assessment(admission, verdict, counts, run_id=run_id, job_id=jobs[0], regressions=regressions)
    args.output.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"verdict": verdict, **counts}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
