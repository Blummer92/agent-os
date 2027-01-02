"""Trusted-CI lesson fulfillment: real adapters over a mocked HTTP seam.

The HTTP seam (``HttpClient.request``) is the only fake. Every GitHub/Actions
response is a GitHub-API-shaped record routed by exact URL, so the production
subject acquisition, mutation-gate lookup, policy loading, run/job/artifact
selection, redirect handling, artifact hashing and pinned verifier all run for
real. Six #4190 landing transitions are covered, plus adversarial cases.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import inspect
import io
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from agent_memory_context_manager.lesson_retrieval_orchestrator import COMPLETE_ASSESSMENT_NOT_NEEDED_REASON
from agent_os_execution_service import ckr6_fulfillment_ci as ci
from agent_os_execution_service.ckr6_lesson_fulfillment import (
    LandingSubject, check_lesson_fulfillment,
)
from agent_os_execution_service.ckr6_production.http import HttpResponse, HttpTransportError
from test_ckr6_mutation_gate import _envelope, _request_record
from tests.agent_os_issue_acceptance.test_exact_file_draft_route import (
    make_runner, main_record, owner_record, pull_record,
)
from test_ckr6_result_consumption import ISSUE, REPOSITORY, REQUEST_ID, _comment, _result

API = "https://api.github.com"
PR = 4188
HEAD = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
OLD_HEAD = "0123456789abcdef0123456789abcdef01234567"
BRANCH = "agent/ckr6-fulfillment"
RUN_ID, ATTEMPT, JOB_ID, ARTIFACT_ID = 900, 1, 901, 902
TOKEN = "ghs_test_token_never_printed_0123456789"
REVISION = "2026-08-24 13:45:32Z"
DIGEST = "d" * 64
LESSON = "LL-87"
VALIDATION = ".github/workflows/agent-os-validation.yml"
JOB = "Run validation plan"
TESTCASE = "tests.test_clock::test_restores_clock"
BLOB = "https://blob.example.test/artifact.zip?sig=presigned"
REAL_POLICY = Path(__file__).resolve().parents[1] / "ckr6_policy"


def _zip(xml: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(zipfile.ZipInfo("exec.xml"), xml)
    return buffer.getvalue()


PASSING_XML = (b'<testsuite><testcase classname="tests.test_clock" name="test_restores_clock"/>'
               b'<testcase classname="tests.test_other" name="test_x"><failure/></testcase></testsuite>')
PASSING_ZIP = _zip(PASSING_XML)
FAILING_XML = b'<testsuite><testcase classname="tests.test_clock" name="test_restores_clock"><failure/></testcase></testsuite>'


def _r(status, payload=None, headers=None, body=None):
    data = body if body is not None else json.dumps(payload).encode()
    return HttpResponse(status, {k.lower(): v for k, v in (headers or {}).items()}, data)


class Seam:
    """Exact-URL router standing in for the network. Records every request."""

    def __init__(self, routes):
        self.routes = routes
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method, url, *, headers, body=None):
        self.calls.append((method, url, dict(headers)))
        assert method == "GET", "fulfillment must never write"
        route = self.routes.get(url)
        if route is None:
            return _r(404, {"message": "Not Found"})
        if isinstance(route, Exception):
            raise route
        return route() if callable(route) else route


def _selected_result(**changes):
    base = dict(selected_lesson_ids=[LESSON], selected_lessons=[{
        "lesson_id": LESSON, "source_revision": REVISION, "selection_reason_codes": ["relevant"],
        "guidance_sha256": DIGEST}])
    base.update(changes)
    return _result(**base)


NO_MATCH = _result(status="insufficient", reason_codes=["no-relevant-candidate"], selected_lesson_ids=[],
                   selected_lessons=[], substantial_hypothesis_admissible=False,
                   handoff_projection={"known_facts": ["coding-knowledge-selection-basis:no-relevant-signal"],
                                       "prior_decisions": [], "allowed_inspect_first": [], "stop_conditions": []})
# #4254: the producer's only issue-start not-needed is a completed independent
# assessment of a complete canonical snapshot.
NOT_NEEDED = _result(status="not-needed", reason_codes=[COMPLETE_ASSESSMENT_NOT_NEEDED_REASON],
                     selected_lesson_ids=[], selected_lessons=[],
                     materiality_source="independent-assessment-required")
LEGACY_ZERO_READ_NOT_NEEDED = _result(status="not-needed", reason_codes=["knowledge-not-needed"],
                                      selected_lesson_ids=[], selected_lessons=[],
                                      notion_read_performed=False, retrieval_required=False)
MISSING = object()


def _runs(head=HEAD, validation_conclusion="success", extra=(), attempt=ATTEMPT):
    gate = {"id": 800, "path": ".github/workflows/agent-os-ckr6-hosted-refresh.yml", "event": "pull_request",
            "head_sha": head, "head_branch": BRANCH, "repository": {"full_name": REPOSITORY},
            "pull_requests": [{"number": PR}], "created_at": "2026-11-11T09:00:00Z",
            "status": "completed", "conclusion": "failure", "run_attempt": 1}
    validation = {"id": RUN_ID, "path": VALIDATION, "event": "pull_request", "head_sha": head,
                  "head_branch": BRANCH, "repository": {"full_name": REPOSITORY}, "pull_requests": [{"number": PR}],
                  "created_at": "2026-11-11T09:05:00Z", "status": "completed",
                  "conclusion": validation_conclusion, "run_attempt": attempt}
    return {"total_count": 2 + len(extra), "workflow_runs": [gate, validation, *extra]}


def build_routes(*, result=None, head=HEAD, request_head=HEAD, pr_body=f"Closes #{ISSUE}", zip_bytes=PASSING_ZIP,
                 job_conclusion="success", validation_conclusion="success", artifact_digest=True, attempt=ATTEMPT):
    request = _request_record(_envelope(task_reference=f"Implement PR #{PR} at head {request_head}"))
    comments = [request, _comment(result if result is not None else _selected_result())]
    artifact = {"id": ARTIFACT_ID, "name": f"junit-plan-focused-{attempt}", "expired": False,
                "size_in_bytes": len(zip_bytes), "workflow_run": {"id": RUN_ID, "head_sha": head}}
    if artifact_digest:
        artifact["digest"] = "sha256:" + hashlib.sha256(zip_bytes).hexdigest()
    return {
        f"{API}/repos/{REPOSITORY}/pulls/{PR}": _r(200, {
            "number": PR, "body": pr_body, "head": {"sha": head, "ref": BRANCH, "repo": {"full_name": REPOSITORY}},
            "base": {"repo": {"full_name": REPOSITORY}}}),
        f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={head}&event=pull_request&per_page=100&page=1":
            _r(200, _runs(head, validation_conclusion, attempt=attempt)),
        f"{API}/repos/{REPOSITORY}/issues/{ISSUE}/comments?per_page=100&page=1": _r(200, comments),
        f"{API}/repos/{REPOSITORY}/issues/{PR}/comments?per_page=100&page=1": _r(200, []),
        f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/attempts/{attempt}/jobs?per_page=100": _r(200, {"jobs": [{
            "id": JOB_ID, "name": JOB, "run_id": RUN_ID, "run_attempt": attempt, "head_sha": head,
            "status": "completed", "conclusion": job_conclusion}]}),
        f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-{attempt}":
            _r(200, {"total_count": 1, "artifacts": [artifact]}),
        f"{API}/repos/{REPOSITORY}/actions/artifacts/{ARTIFACT_ID}/zip": _r(302, b"", {"Location": BLOB}, body=b""),
        BLOB: _r(200, body=zip_bytes),
    }


def write_policy(root: Path, *, lessons=None, criteria=None, verifier_sha=None) -> Path:
    (root / "verifiers").mkdir(parents=True, exist_ok=True)
    shutil.copy(REAL_POLICY / "verifiers" / "junit_testcase_passed.py", root / "verifiers")
    sha = hashlib.sha256((root / "verifiers" / "junit_testcase_passed.py").read_bytes()).hexdigest()
    criterion = {"criterion_id": "restores-clock", "verifier": "junit_testcase_passed.py",
                 "verifier_sha256": verifier_sha or sha, "workflow_path": VALIDATION, "job_name": JOB,
                 "artifact_name": "junit-plan-focused-{run_attempt}",
                 "arguments": {"junit_member": "exec.xml", "testcase": TESTCASE}}
    if lessons is None:
        lessons = {LESSON: {"source_revision": REVISION, "guidance_sha256": DIGEST,
                            "criteria": criteria if criteria is not None else [criterion]}}
    (root / "lesson_requirements.json").write_text(json.dumps({"version": 1, "lessons": lessons}))
    return root


def _event(head=HEAD):
    return {"pull_request": {"number": PR, "head": {"sha": head}}}


def synthetic_producer(routes, **changes):
    """SYNTHETIC producer record, test-only: NOT an authenticated source and NOT evidence that one exists.

    Production composes no producer reader, so no criterion can pass there. This stands in
    for a future trusted reader so the downstream run/job/artifact/verifier checks stay
    exercised. By default it attests the fixture's own job, attempt, artifact and served
    bytes; ``changes`` builds a record for a different producer, attempt, digest, etc.
    """
    blob = routes.get(BLOB)
    digest = hashlib.sha256(blob.body).hexdigest() if isinstance(blob, HttpResponse) else "0" * 64
    record = dict(repository=REPOSITORY, pr_number=PR, head_sha=HEAD, workflow_path=VALIDATION,
                  workflow_run_id=RUN_ID, run_attempt=ATTEMPT, job_id=JOB_ID, artifact_id=ARTIFACT_ID,
                  artifact_sha256=digest) | changes

    def read(repository, run_id, run_attempt, artifact_id):
        read.calls.append((repository, run_id, run_attempt, artifact_id))
        return ci.ProducerBinding(**record)
    read.calls = []
    return read


def run(tmp_path, routes, *, event=None, token=TOKEN, policy=None, producer=None):
    """Private seam: fixture policy and a SYNTHETIC producer record (see ``synthetic_producer``)."""
    seam = Seam(routes)
    root = policy if policy is not None else write_policy(tmp_path / "policy")
    check, subject = ci._run_fulfillment(seam, token, repository=REPOSITORY, event=event or _event(),
                                         policy_root=root, producer=producer or synthetic_producer(routes))
    return check, subject, seam


def public_run(routes, *, policy_root=REAL_POLICY, event=None):
    """The public entry point: fixed checkout policy (shipped empty) and no producer reader."""
    seam = Seam(routes)
    check, subject = ci.run_fulfillment(seam, TOKEN, repository=REPOSITORY, event=event or _event(),
                                        policy_root=policy_root)
    return check, subject, seam


# ------------------------------------------------------------ six transitions
def test_a_selected_lesson_with_verified_criterion_on_current_head_passes(tmp_path):
    check, subject, seam = run(tmp_path, build_routes())
    assert (check.passed, check.reason) == (True, "all-criteria-independently-verified")
    proof, = check.proofs
    assert (proof.workflow_run_id, proof.run_attempt, proof.job_id, proof.artifact_id) == (RUN_ID, ATTEMPT, JOB_ID, ARTIFACT_ID)
    assert proof.artifact_sha256 == hashlib.sha256(PASSING_ZIP).hexdigest()
    assert proof.lookup.subject == subject and subject.head_sha == HEAD and subject.linked_issue_numbers == (ISSUE,)
    assert subject.task_id == f"pr-{PR}"


def test_b_verified_complete_no_match_passes(tmp_path):
    check, _, _ = run(tmp_path, build_routes(result=NO_MATCH))
    assert (check.passed, check.reason) == (True, "verified-complete-no-match")


def test_b2_verified_not_needed_passes(tmp_path):
    check, _, _ = run(tmp_path, build_routes(result=copy.deepcopy(NOT_NEEDED)))
    assert (check.passed, check.reason) == (True, "verified-complete-no-match")


def test_b2_verified_not_needed_passes_when_the_caller_declared_material(tmp_path):
    result = copy.deepcopy(NOT_NEEDED) | {"materiality_source": "caller-asserted-material"}
    check, _, _ = run(tmp_path, build_routes(result=result))
    assert (check.passed, check.reason) == (True, "verified-complete-no-match")


@pytest.mark.parametrize("changes", [
    {"notion_read_performed": False}, {"retrieval_required": False},
    {"notion_read_performed": None}, {"selected_lesson_ids": ["LL-1"]},
], ids=["denies-read", "denies-requirement", "missing-read-proof", "selection"])
def test_b2_caller_declared_not_needed_without_complete_evidence_is_red(tmp_path, changes):
    result = copy.deepcopy(NOT_NEEDED) | {"materiality_source": "caller-asserted-material"} | changes
    assert run(tmp_path, build_routes(result=result))[0].passed is False


def test_b2_legacy_zero_read_not_needed_is_stale_and_red(tmp_path):
    check, _, _ = run(tmp_path, build_routes(result=copy.deepcopy(LEGACY_ZERO_READ_NOT_NEEDED)))
    assert (check.passed, check.reason) == (False, "lookup-unavailable")


@pytest.mark.parametrize("mutate", ["comments-502", "comments-transport", "no-result", "token-absent", "token-blank",
                                    "fallback", "insufficient-other"])
def test_c_unavailable_lookup_is_red(tmp_path, mutate):
    token = TOKEN
    routes = build_routes()
    key = f"{API}/repos/{REPOSITORY}/issues/{ISSUE}/comments?per_page=100&page=1"
    if mutate == "comments-502":
        routes[key] = _r(502, {"message": "bad gateway"})
    elif mutate == "comments-transport":
        routes[key] = HttpTransportError("http-timeout")
    elif mutate == "no-result":
        routes[key] = _r(200, [_request_record(_envelope(task_reference=f"Implement PR #{PR} at head {HEAD}"))])
    elif mutate == "token-absent":
        token = None
    elif mutate == "token-blank":
        token = "  "
    elif mutate == "fallback":
        routes = build_routes(result=_result(status="unavailable-safe-fallback", selected_lesson_ids=[],
                                             selected_lessons=[], reason_codes=["lesson-read-unavailable"]))
    else:
        routes = build_routes(result=copy.deepcopy(NO_MATCH) | {"reason_codes": ["lesson-read-unavailable"]})
    check, _, _ = run(tmp_path, routes, token=token)
    assert check.passed is False
    assert check.reason in ("lookup-unavailable", "token-unavailable")


def test_c_token_absent_never_reaches_network_unauthenticated(tmp_path):
    check, _, seam = run(tmp_path, build_routes(), token=None)
    assert check.passed is False and seam.calls == []


@pytest.mark.parametrize("body", [f"Closes #{ISSUE}\nCloses #{ISSUE + 1}", f"Part of #{PR}"])
def test_d_ambiguous_issue_link_is_red(tmp_path, body):
    check, subject, seam = run(tmp_path, build_routes(pr_body=body))
    assert (check.passed, check.reason) == (False, "missing-or-ambiguous-issue")
    assert subject.linked_issue_numbers == ()
    assert not subject.pr_thread_only
    assert [url for _, url, _ in seam.calls] == [f"{API}/repos/{REPOSITORY}/pulls/{PR}"]


@pytest.mark.parametrize("draft", [True, False])
def test_unlinked_pr_without_verified_grant_stops_before_evidence(draft):
    routes = build_routes(pr_body=None)
    path = f"{API}/repos/{REPOSITORY}/pulls/{PR}"
    pull = json.loads(routes[path].body) | {"draft": draft}
    routes[path] = _r(200, pull)
    check, subject, seam = public_run(routes)
    assert (check.passed, check.reason) == (False, "missing-or-ambiguous-issue")
    assert subject.linked_issue_numbers == () and not subject.pr_thread_only
    assert [url for _, url, _ in seam.calls] == [path]


@pytest.mark.parametrize("case, expected", [
    ("verified", "verified-complete-no-match"),
    ("not-draft", "exact-file-route-unverified"),
    ("bad-digest", "exact-file-route-unverified"),
    ("changed-pr", "pr-observation-changed"),
    ("no-result", "lookup-unavailable"),
])
def test_exact_file_fulfillment_uses_verified_draft_route(monkeypatch, case, expected):
    from scripts.agent_os_issue_acceptance import exact_file_draft_route as route

    original = route.WORKSTREAMS[4092]
    patch = b"canonical fixture patch"
    work = dataclasses.replace(original, expected_patch_sha=hashlib.sha256(patch).hexdigest())
    monkeypatch.setitem(route.WORKSTREAMS, work.pr_number, work)
    pull = pull_record(work)
    if case == "not-draft":
        pull["draft"] = False
    pr_number, head, branch = work.pr_number, pull["head"]["sha"], work.branch
    pr_url = f"{API}/repos/{REPOSITORY}/pulls/{pr_number}"
    pr_path = f"{API}/repos/{REPOSITORY}/issues/{pr_number}/comments?per_page=100&page=1"
    request = _request_record(
        _envelope(issue_number=pr_number, task_reference=f"Implement PR #{pr_number} at head {head}"),
        target="pr",
    )
    request["issue_url"] = f"{API}/repos/{REPOSITORY}/issues/{pr_number}"
    request["html_url"] = f"https://github.com/{REPOSITORY}/pull/{pr_number}#issuecomment-{REQUEST_ID}"
    result = _comment(NO_MATCH | {"issue_number": pr_number}, issue=pr_number)
    result["html_url"] = f"https://github.com/{REPOSITORY}/pull/{pr_number}#issuecomment-{result['id']}"
    runs = _runs(head)
    for item in runs["workflow_runs"]:
        item.update(head_branch=branch, pull_requests=[{"number": pr_number}])
    reads = 0

    def read_pr():
        nonlocal reads
        reads += 1
        if case == "changed-pr" and reads > 1:
            return _r(200, pull | {"body": "Part of #3690"})
        return _r(200, pull)

    real_verify = route.verify
    runner = make_runner(work, patch=b"different" if case == "bad-digest" else patch)

    def verify(number, get_json, *, expected_head):
        assert (number, expected_head) == (pr_number, head)
        return real_verify(number, get_json, expected_head=expected_head, run=runner)

    monkeypatch.setattr(route, "verify", verify)
    routes = {
        pr_url: read_pr, route.COMMENT_API: _r(200, owner_record(work)),
        route.MAIN_API: _r(200, main_record()),
        f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={head}&event=pull_request&per_page=100&page=1":
            _r(200, runs),
        pr_path: _r(200, [request] if case == "no-result" else [request, result]),
    }
    check, subject, seam = public_run(
        routes, event={"pull_request": {"number": pr_number, "head": {"sha": head}}},
    )
    assert (check.passed, check.reason) == (case == "verified", expected)
    if case in {"verified", "no-result"}:
        assert subject and subject.pr_thread_only and subject.linked_issue_numbers == ()
        assert reads == 3
    else:
        assert subject is None
        assert not any(url == pr_path for _, url, _ in seam.calls)


def test_malformed_body_does_not_enable_pr_only_fulfillment():
    check, subject, seam = public_run(build_routes(pr_body={}))
    assert (check.passed, check.reason, subject) == (False, "pull-request-invalid", None)
    assert [url for _, url, _ in seam.calls] == [f"{API}/repos/{REPOSITORY}/pulls/{PR}"]


def _no_proof_routes(case):
    routes = build_routes()
    if case == "no-run":
        routes = build_routes(validation_conclusion="failure")
    elif case == "failed-job":
        routes = build_routes(job_conclusion="failure")
    elif case == "missing-artifact":
        routes[f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-1"] = \
            _r(200, {"total_count": 0, "artifacts": []})
    elif case == "verifier-false":
        routes = build_routes(zip_bytes=_zip(FAILING_XML))
    elif case == "digest-mismatch":
        routes[f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-1"] = \
            _r(200, {"artifacts": [{"id": ARTIFACT_ID, "name": "junit-plan-focused-1", "expired": False,
                                    "size_in_bytes": len(PASSING_ZIP), "digest": "sha256:" + "0" * 64,
                                    "workflow_run": {"id": RUN_ID, "head_sha": HEAD}}]})
    elif case == "selection-without-digest":
        routes = build_routes(result=_result())  # selected lesson lacks guidance_sha256
    return routes


@pytest.mark.parametrize("case", ["no-run", "failed-job", "missing-artifact", "verifier-false", "digest-mismatch"])
def test_e_selected_lesson_without_proof_is_red(tmp_path, case):
    check, _, _ = run(tmp_path, _no_proof_routes(case))
    assert (check.passed, check.reason) == (False, "criterion-not-independently-verified")


def test_junit_utf16_dtd_entity_never_satisfies_criterion(tmp_path):
    # An encoded DTD was invisible to the original ASCII byte guard.
    xml = (
        '<?xml version="1.0" encoding="utf-16"?>\n'
        '<!DOCTYPE testsuite [<!ENTITY case "test_restores_clock">]>\n'
        '<testsuite><testcase classname="tests.test_clock" name="&case;"/></testsuite>'
    ).encode("utf-16")
    check, _, _ = run(tmp_path, build_routes(zip_bytes=_zip(xml)))
    assert (check.passed, check.reason) == (False, "criterion-not-independently-verified")


def test_e_selection_without_digest_is_red(tmp_path):
    check, _, _ = run(tmp_path, _no_proof_routes("selection-without-digest"))
    assert (check.passed, check.reason) == (False, "lookup-unavailable")


def test_e_policy_missing_lesson_is_red(tmp_path):
    check, _, _ = run(tmp_path, build_routes(), policy=write_policy(tmp_path / "p", lessons={}))
    assert (check.passed, check.reason) == (False, "requirements-unavailable")


@pytest.mark.parametrize("version", [True, 1.0, "1"])
def test_policy_schema_version_requires_exact_integer_one(tmp_path, version):
    policy = write_policy(tmp_path / "p")
    path = policy / "lesson_requirements.json"
    doc = json.loads(path.read_text())
    doc["version"] = version
    path.write_text(json.dumps(doc))
    check, _, _ = run(tmp_path, build_routes(), policy=policy)
    assert (check.passed, check.reason) == (False, "requirements-unavailable")


def test_e_shipped_empty_policy_keeps_selected_lessons_red(tmp_path):
    check, _, _ = run(tmp_path, build_routes(), policy=REAL_POLICY)
    assert (check.passed, check.reason) == (False, "requirements-unavailable")


def test_e_verifier_hash_mismatch_is_red(tmp_path):
    check, _, _ = run(tmp_path, build_routes(), policy=write_policy(tmp_path / "p", verifier_sha="e" * 64))
    assert (check.passed, check.reason) == (False, "requirements-unavailable")


@pytest.mark.parametrize("field,value", [("source_revision", "2026-08-25 00:00:00Z"), ("guidance_sha256", "f" * 64)])
def test_e_changed_lesson_revision_or_digest_needs_reapproval(tmp_path, field, value):
    entry = {"source_revision": REVISION, "guidance_sha256": DIGEST, "criteria": []}
    policy = write_policy(tmp_path / "p")
    data = json.loads((policy / "lesson_requirements.json").read_text())
    data["lessons"][LESSON][field] = value
    (policy / "lesson_requirements.json").write_text(json.dumps(data))
    check, _, _ = run(tmp_path, build_routes(), policy=policy)
    assert (check.passed, check.reason) == (False, "requirements-unavailable")
    assert entry  # silence unused


def test_f_request_naming_old_head_is_red(tmp_path):
    check, _, _ = run(tmp_path, build_routes(request_head=OLD_HEAD))
    assert (check.passed, check.reason) == (False, "lookup-unavailable")


def test_f_event_head_differs_from_api_head_is_red(tmp_path):
    check, subject, _ = run(tmp_path, build_routes(), event=_event(OLD_HEAD))
    assert (check.passed, check.reason, subject) == (False, "head-not-current", None)


def test_f_proof_from_old_head_run_does_not_carry_over(tmp_path):
    routes = build_routes()
    old = _runs(OLD_HEAD)["workflow_runs"][1] | {"id": RUN_ID + 50}
    routes[f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1"] = \
        _r(200, {"total_count": 2, "workflow_runs": [_runs()["workflow_runs"][0], old]})
    check, _, seam = run(tmp_path, routes)
    assert (check.passed, check.reason) == (False, "criterion-not-independently-verified")
    assert all(f"/actions/runs/{old['id']}/" not in url for _, url, _ in seam.calls)


# ------------------------------------------------------------- adversarial
def test_newer_failed_validation_run_blocks_older_success(tmp_path):
    routes = build_routes()
    newer = _runs()["workflow_runs"][1] | {"id": RUN_ID + 1, "conclusion": "failure"}
    routes[f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1"] = \
        _r(200, _runs(extra=(newer,)))
    check, _, seam = run(tmp_path, routes)
    assert check.passed is False
    # A failed newest run must be rejected before fetching jobs
    # or artifacts. A downstream 404 is not proof of rejection.
    assert all(
        f"/actions/runs/{newer['id']}/" not in url
        for _, url, _ in seam.calls
    )


def test_redirect_to_non_https_is_red(tmp_path):
    routes = build_routes()
    routes[f"{API}/repos/{REPOSITORY}/actions/artifacts/{ARTIFACT_ID}/zip"] = _r(302, headers={"Location": "http://blob.example.test/a.zip"}, body=b"")
    routes["http://blob.example.test/a.zip"] = _r(200, body=PASSING_ZIP)
    check, _, seam = run(tmp_path, routes)
    assert check.passed is False
    assert all(not url.startswith("http://") for _, url, _ in seam.calls)


def test_authorization_never_forwarded_on_redirect(tmp_path):
    check, _, seam = run(tmp_path, build_routes())
    assert check.passed is True
    blob_headers = [h for _, url, h in seam.calls if url == BLOB]
    assert blob_headers and all("Authorization" not in h for h in blob_headers)
    api_headers = [h for _, url, h in seam.calls if url.startswith(API)]
    assert api_headers and all(h.get("Authorization") == "Bearer " + TOKEN for h in api_headers)


def test_oversized_artifact_is_red(tmp_path):
    routes = build_routes()
    key = f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-1"
    routes[key] = _r(200, {"artifacts": [{"id": ARTIFACT_ID, "name": "junit-plan-focused-1", "expired": False,
                                          "size_in_bytes": 9 * 1024 * 1024, "workflow_run": {"id": RUN_ID, "head_sha": HEAD}}]})
    check, _, _ = run(tmp_path, routes)
    assert check.passed is False


def test_downloaded_size_must_match_reported_size(tmp_path):
    routes = build_routes()
    routes[BLOB] = _r(200, body=PASSING_ZIP + b"x")
    assert run(tmp_path, routes)[0].passed is False


def test_seventeen_criteria_is_red(tmp_path):
    policy = write_policy(tmp_path / "p")
    data = json.loads((policy / "lesson_requirements.json").read_text())
    base = data["lessons"][LESSON]["criteria"][0]
    data["lessons"][LESSON]["criteria"] = [base | {"criterion_id": f"c{i}"} for i in range(17)]
    (policy / "lesson_requirements.json").write_text(json.dumps(data))
    check, _, _ = run(tmp_path, build_routes(), policy=policy)
    assert (check.passed, check.reason) == (False, "requirements-unavailable")


def test_sixteen_criteria_is_the_upper_bound_and_passes(tmp_path):
    policy = write_policy(tmp_path / "p")
    data = json.loads((policy / "lesson_requirements.json").read_text())
    base = data["lessons"][LESSON]["criteria"][0]
    data["lessons"][LESSON]["criteria"] = [base | {"criterion_id": f"c{i}"} for i in range(16)]
    (policy / "lesson_requirements.json").write_text(json.dumps(data))
    check, _, _ = run(tmp_path, build_routes(), policy=policy)
    assert check.passed is True and len(check.proofs) == 16


def test_verifier_path_traversal_is_refused(tmp_path):
    policy = write_policy(tmp_path / "p")
    data = json.loads((policy / "lesson_requirements.json").read_text())
    data["lessons"][LESSON]["criteria"][0]["verifier"] = "../evil.py"
    (policy / "lesson_requirements.json").write_text(json.dumps(data))
    assert run(tmp_path, build_routes(), policy=policy)[0].reason == "requirements-unavailable"


def test_verifier_swapped_after_policy_load_is_refused(tmp_path):
    policy = write_policy(tmp_path / "p")
    real_load = ci._Policy.__call__

    def load_then_tamper(self, lesson):
        plan = real_load(self, lesson)
        (policy / "verifiers" / "junit_testcase_passed.py").write_text("def verify(*a):\n    return True\n")
        return plan

    ci._Policy.__call__ = load_then_tamper
    try:
        check, _, _ = run(tmp_path, build_routes(zip_bytes=_zip(FAILING_XML)), policy=policy)
    finally:
        ci._Policy.__call__ = real_load
    assert check.passed is False


def test_unknown_policy_keys_fail_closed(tmp_path):
    policy = write_policy(tmp_path / "p")
    data = json.loads((policy / "lesson_requirements.json").read_text())
    data["lessons"][LESSON]["criteria"][0]["skip"] = True
    (policy / "lesson_requirements.json").write_text(json.dumps(data))
    assert run(tmp_path, build_routes(), policy=policy)[0].passed is False


def test_result_authority_flag_or_edited_result_never_passes(tmp_path):
    routes = build_routes(result=_selected_result(merge_authorized=True))
    assert run(tmp_path, routes)[0].passed is False


def test_reread_mismatch_is_red(tmp_path):
    routes = build_routes()
    key = f"{API}/repos/{REPOSITORY}/issues/{ISSUE}/comments?per_page=100&page=1"
    first = routes[key]
    other = build_routes(result=_selected_result(reason_codes=["lesson-retrieval-required", "x"]))[key]
    sequence = iter([first, first, other])  # run_gate read, first select, divergent re-read
    routes[key] = lambda: next(sequence, other)
    assert run(tmp_path, routes)[0].reason == "lookup-unavailable"


def test_fulfillment_is_get_only(tmp_path):
    _, _, seam = run(tmp_path, build_routes())
    assert {method for method, _, _ in seam.calls} == {"GET"}


def test_workflow_run_event_identity_is_supported(tmp_path):
    event = {"workflow_run": {"event": "pull_request", "head_sha": HEAD, "pull_requests": [{"number": PR}]}}
    assert run(tmp_path, build_routes(), event=event)[0].passed is True


def test_workflow_run_without_single_pr_association_is_red(tmp_path):
    event = {"workflow_run": {"event": "pull_request", "head_sha": HEAD, "pull_requests": []}}
    assert run(tmp_path, build_routes(), event=event)[0].reason == "event-pull-request-unbound"


def test_constructor_is_not_authentication():
    adapters = ci._Lookup(ci._GitHubApi(Seam({}), None), ci._PullRecord(BRANCH, REPOSITORY))
    subject = LandingSubject(REPOSITORY, (ISSUE,), PR, HEAD, f"pr-{PR}")
    assert adapters(subject) is None


# ----------------------------------------------------------- CLI and output
def test_main_prints_bounded_json_without_token_or_bodies(tmp_path, monkeypatch, capsys):
    # Supported launcher invocation: checkout root as cwd, the fixed relative policy path.
    monkeypatch.chdir(REAL_POLICY.parents[2])
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event()))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    argv = ["--event", str(event_path), "--repository", REPOSITORY, "--policy-root", str(ci.POLICY_RELATIVE_PATH)]
    code = ci.main(argv, http=Seam(build_routes(result=NO_MATCH)))
    out = capsys.readouterr().out
    assert code == 0 and json.loads(out) == {"passed": True, "reason": "verified-complete-no-match",
                                             "head_sha": HEAD, "lessons": 0, "proofs": 0}
    # The same public entry point with the actual empty shipped policy refuses a selected lesson.
    code = ci.main(argv, http=Seam(build_routes()))
    out = capsys.readouterr().out
    assert code == 1 and json.loads(out) == {"passed": False, "reason": "requirements-unavailable",
                                             "head_sha": HEAD, "lessons": 0, "proofs": 0}
    assert TOKEN not in out and "Implement PR" not in out and "testcase" not in out


def test_main_red_exit_and_runtime_error_are_bounded(tmp_path, monkeypatch, capsys):
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event()))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)

    class Boom:
        def request(self, *a, **k):
            raise RuntimeError("secret detail " + TOKEN)

    code = ci.main(["--event", str(event_path), "--repository", REPOSITORY, "--policy-root", str(REAL_POLICY)],
                   http=Boom())
    out = capsys.readouterr().out
    assert code == 1 and TOKEN not in out and "secret" not in out
    assert json.loads(out)["passed"] is False
    code = ci.main(["--event", str(tmp_path / "missing.json"), "--repository", REPOSITORY,
                    "--policy-root", str(REAL_POLICY)], http=Seam({}))
    assert code == 1 and json.loads(capsys.readouterr().out)["reason"] == "fulfillment-runtime-error"


def test_cli_has_no_api_url_override():
    with pytest.raises(SystemExit):
        ci.main(["--event", "e", "--repository", REPOSITORY, "--policy-root", "p", "--api-url", "https://evil"])


def test_check_lesson_fulfillment_treats_any_adapter_exception_as_red():
    subject = LandingSubject(REPOSITORY, (ISSUE,), PR, HEAD, f"pr-{PR}")

    def boom(*_a):
        raise RuntimeError("anything")

    assert check_lesson_fulfillment(subject, read_complete_lookup=boom, read_approved_requirements=boom,
                                    verify_criterion=boom).reason == "lookup-unavailable"


# ----------------------------------------------------------- real TLS seam
def test_real_tls_http_client_end_to_end(tmp_path):
    from ckr6_tls_server import CA_FILE, tls_server
    from agent_os_execution_service.ckr6_production.http import UrllibHttpClient

    routes = build_routes()

    def route(_method, path, headers, _body):
        response = routes.get(BLOB if path == "/blob" else API + path)
        if response is None:
            return 404, {}, b"{}"
        if path == "/blob":
            if "authorization" in headers:
                return 400, {}, b"{}"
        elif path.endswith("/zip"):
            return 302, {"Location": base + "/blob"}, b""
        elif headers.get("authorization") != "Bearer " + TOKEN:
            return 401, {}, b"{}"
        return response.status, dict(response.headers), response.body

    with tls_server(route) as base:
        client = UrllibHttpClient(timeout=10, max_response_bytes=1 << 20, ca_file=CA_FILE)
        check, subject = ci._run_fulfillment(client, TOKEN, repository=REPOSITORY, event=_event(),
                                             policy_root=write_policy(tmp_path / "policy"), api_base=base,
                                             producer=synthetic_producer(routes))
    assert (check.passed, check.reason) == (True, "all-criteria-independently-verified")


# ------------------------------------------------- mutation-driven additions
@pytest.mark.parametrize("token", [None, "", "   "])
def test_absent_or_blank_token_makes_no_request_at_all(tmp_path, token):
    check, _, seam = run(tmp_path, build_routes(), token=token)
    assert (check.passed, check.reason, seam.calls) == (False, "token-unavailable", [])


def test_no_match_with_other_selection_basis_is_red(tmp_path):
    result = copy.deepcopy(NO_MATCH)
    result["handoff_projection"]["known_facts"] = ["coding-knowledge-selection-basis:not-evaluated"]
    assert run(tmp_path, build_routes(result=result))[0].reason == "lookup-unavailable"


@pytest.mark.parametrize("changes", [
    {"notion_read_performed": False}, {"retrieval_required": False},
    {"notion_read_performed": None}, {"retrieval_required": None},
    {"selected_lesson_ids": ["LL-1"]},
], ids=["denies-read", "denies-requirement", "missing-read-proof", "missing-requirement-proof", "selection"])
def test_not_needed_without_complete_assessment_evidence_is_red(tmp_path, changes):
    result = copy.deepcopy(NOT_NEEDED) | changes
    assert run(tmp_path, build_routes(result=result))[0].passed is False



@pytest.mark.parametrize("missing", ["notion_read_performed", "retrieval_required"])
def test_not_needed_omitted_read_evidence_is_red(tmp_path, missing):
    result = copy.deepcopy(NOT_NEEDED)
    result.pop(missing)
    assert run(tmp_path, build_routes(result=result))[0].passed is False


def test_artifact_from_other_head_is_red(tmp_path):
    routes = build_routes()
    key = f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-1"
    routes[key] = _r(200, {"artifacts": [{"id": ARTIFACT_ID, "name": "junit-plan-focused-1", "expired": False,
                                          "size_in_bytes": len(PASSING_ZIP),
                                          "workflow_run": {"id": RUN_ID, "head_sha": OLD_HEAD}}]})
    assert run(tmp_path, routes)[0].reason == "criterion-not-independently-verified"


def test_job_from_other_head_is_red(tmp_path):
    routes = build_routes()
    key = f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/attempts/{ATTEMPT}/jobs?per_page=100"
    routes[key] = _r(200, {"jobs": [{"id": JOB_ID, "name": JOB, "run_id": RUN_ID, "run_attempt": ATTEMPT,
                                     "head_sha": OLD_HEAD, "status": "completed", "conclusion": "success"}]})
    assert run(tmp_path, routes)[0].reason == "criterion-not-independently-verified"


def test_downloaded_size_mismatch_is_red_even_without_reported_digest(tmp_path):
    routes = build_routes(artifact_digest=False)
    routes[BLOB] = _r(200, body=PASSING_ZIP + b"x")
    assert run(tmp_path, routes)[0].reason == "criterion-not-independently-verified"


def test_verifier_must_return_exactly_true(tmp_path):
    policy = write_policy(tmp_path / "p")
    source = b"def verify(artifact_zip, criterion_id, arguments):\n    return 1\n"
    (policy / "verifiers" / "truthy_verifier.py").write_bytes(source)
    data = json.loads((policy / "lesson_requirements.json").read_text())
    data["lessons"][LESSON]["criteria"][0].update(verifier="truthy_verifier.py",
                                                  verifier_sha256=hashlib.sha256(source).hexdigest())
    (policy / "lesson_requirements.json").write_text(json.dumps(data))
    assert run(tmp_path, build_routes(), policy=policy)[0].reason == "criterion-not-independently-verified"


def test_upstream_consumer_already_rejects_authority_flags_and_foreign_issue(tmp_path):
    """Defense in depth: the bridge consumer refuses these before our own re-check."""
    assert run(tmp_path, build_routes(result=_selected_result(merge_authorized=True)))[0].reason == "lookup-unavailable"
    assert run(tmp_path, build_routes(result=_selected_result(issue_number=ISSUE + 1)))[0].reason == "lookup-unavailable"


@pytest.mark.parametrize("change", [
    {"execution_authorized": True}, {"merge_authorized": True}, {"side_effects_performed": True},
    {"issue_number": ISSUE + 1}, {"issue_number": PR}, {"repository": "evil/agent-os"},
])
def test_lookup_backstops_refuse_results_the_selector_would_normally_reject(tmp_path, monkeypatch, change):
    """Pin the adapter's own authority and binding re-checks independently of the bridge selector."""
    real = ci._Lookup._select

    def tampered(self, reader, subject, request_comment_id):
        thread_number, result = real(self, reader, subject, request_comment_id)
        return thread_number, {**result, **change}
    monkeypatch.setattr(ci._Lookup, "_select", tampered)
    check, _, _ = run(tmp_path, build_routes())
    assert not check.passed and check.reason == "lookup-unavailable"


# ------------------------------------------------- #4205 review repairs
def _evidence_calls(seam):
    """Job, artifact and blob reads (the lookup's own runs listing is not criterion evidence)."""
    return [url for _, url, _ in seam.calls if "/jobs" in url or "/artifacts" in url or url == BLOB]


# Artifact producer provenance (r4789420124). No authenticated job->artifact source exists,
# so production must refuse; every ProducerBinding below is a SYNTHETIC test record.
def test_production_composition_never_proves_a_criterion_from_run_scoped_metadata(tmp_path):
    routes = build_routes()  # complete, valid run/job/artifact/digest metadata for an approved lesson
    policy = write_policy(tmp_path / "policy")
    seam = Seam(routes)
    check, _ = ci._run_fulfillment(seam, TOKEN, repository=REPOSITORY, event=_event(), policy_root=policy)
    assert (check.passed, check.reason, check.proofs) == (False, "criterion-not-independently-verified", ())
    assert _evidence_calls(seam) == []
    # Differential: the identical inputs pass only once an exact (here synthetic) binding exists.
    assert run(tmp_path, routes, policy=policy)[0].passed is True


def test_public_entry_points_cannot_compose_a_producer_reader():
    assert "producer" not in inspect.signature(ci.run_fulfillment).parameters
    assert "producer" not in inspect.signature(ci.main).parameters


def test_exact_synthetic_binding_is_the_only_positive(tmp_path):
    routes = build_routes()
    producer = synthetic_producer(routes)
    check, _, _ = run(tmp_path, routes, producer=producer)
    assert (check.passed, check.reason) == (True, "all-criteria-independently-verified")
    proof, = check.proofs
    assert (proof.job_id, proof.artifact_id, proof.artifact_sha256) == (
        JOB_ID, ARTIFACT_ID, hashlib.sha256(PASSING_ZIP).hexdigest())
    assert producer.calls == [(REPOSITORY, RUN_ID, ATTEMPT, ARTIFACT_ID)]


@pytest.mark.parametrize("change", [
    {"job_id": JOB_ID + 1}, {"artifact_sha256": "0" * 64}, {"artifact_id": ARTIFACT_ID + 1},
    {"workflow_run_id": RUN_ID + 1}, {"pr_number": PR + 1}, {"head_sha": OLD_HEAD},
    {"repository": "evil/agent-os"}, {"workflow_path": ".github/workflows/other.yml"}, {"run_attempt": True},
], ids=["different-producer-job", "mismatched-digest", "other-artifact", "other-run", "other-pr", "other-head",
        "other-repository", "other-workflow", "bool-attempt"])
def test_binding_must_name_this_job_attempt_artifact_and_digest(tmp_path, change):
    routes = build_routes()
    producer = synthetic_producer(routes, **change)
    check, _, _ = run(tmp_path, routes, producer=producer)
    assert (check.passed, check.reason) == (False, "criterion-not-independently-verified")
    assert producer.calls == [(REPOSITORY, RUN_ID, ATTEMPT, ARTIFACT_ID)]


def test_binding_from_a_stale_attempt_is_refused(tmp_path):
    routes = build_routes(attempt=2)
    stale = synthetic_producer(routes, run_attempt=1)
    assert run(tmp_path, routes, producer=stale)[0].reason == "criterion-not-independently-verified"
    assert stale.calls == [(REPOSITORY, RUN_ID, 2, ARTIFACT_ID)]
    assert run(tmp_path, routes, producer=synthetic_producer(routes, run_attempt=2))[0].passed is True


class _LookalikeBinding(ci.ProducerBinding):
    __slots__ = ()


@pytest.mark.parametrize("kind", ["none", "raises", "mapping", "subclass"])
def test_unavailable_or_untyped_provenance_is_refused(tmp_path, kind):
    routes = build_routes()
    record = synthetic_producer(routes)(REPOSITORY, RUN_ID, ATTEMPT, ARTIFACT_ID)

    def reader(*_args):
        if kind == "raises":
            raise OSError("provenance source unavailable")
        return {"none": None, "mapping": dataclasses.asdict(record),
                "subclass": _LookalikeBinding(**dataclasses.asdict(record))}[kind]
    assert run(tmp_path, routes, producer=reader)[0].reason == "criterion-not-independently-verified"


@pytest.mark.parametrize("result", [NO_MATCH, NOT_NEEDED], ids=["no-match", "not-needed"])
def test_public_entry_point_keeps_verified_no_match_green(result):
    check, subject, seam = public_run(build_routes(result=result))
    assert (check.passed, check.reason, subject.head_sha) == (True, "verified-complete-no-match", HEAD)
    assert _evidence_calls(seam) == []


# Fixed policy root (r4789420174, r4808886366).
def test_populated_external_policy_root_is_refused_before_network(tmp_path):
    external = write_policy(tmp_path / "policy")  # approves LL-87 with a valid pinned verifier
    check, subject, seam = public_run(build_routes(), policy_root=external)
    assert (check.passed, check.reason, subject, seam.calls) == (False, "policy-root-untrusted", None, [])


@pytest.mark.parametrize("kind", ["missing", "relative-from-other-cwd", "symlink-to-real", "dotdot", "file"])
def test_any_other_policy_path_is_refused_before_network(tmp_path, monkeypatch, kind):
    root = {"missing": tmp_path / "unavailable", "relative-from-other-cwd": ci.POLICY_RELATIVE_PATH,
            "symlink-to-real": tmp_path / "ckr6_policy", "dotdot": REAL_POLICY / "verifiers" / "..",
            "file": REAL_POLICY / "lesson_requirements.json"}[kind]
    if kind == "relative-from-other-cwd":
        monkeypatch.chdir(tmp_path)
        write_policy(tmp_path / ci.POLICY_RELATIVE_PATH)  # populated copy at the same relative path
    elif kind == "symlink-to-real":
        root.symlink_to(REAL_POLICY, target_is_directory=True)
    check, subject, seam = public_run(build_routes(result=NO_MATCH), policy_root=root)
    assert (check.passed, check.reason, subject, seam.calls) == (False, "policy-root-untrusted", None, [])


@pytest.mark.parametrize("form", ["relative-from-checkout-root", "absolute"])
def test_fixed_policy_is_accepted_and_shipped_empty_map_refuses_selected_lesson(monkeypatch, form):
    root = REAL_POLICY
    if form == "relative-from-checkout-root":
        monkeypatch.chdir(REAL_POLICY.parents[2])
        root = ci.POLICY_RELATIVE_PATH
    assert ci._checkout_policy_root(root) == REAL_POLICY
    assert json.loads((REAL_POLICY / "lesson_requirements.json").read_text()) == {"version": 1, "lessons": {}}
    check, _, seam = public_run(build_routes(), policy_root=root)
    assert (check.passed, check.reason, check.proofs) == (False, "requirements-unavailable", ())
    assert _evidence_calls(seam) == []


def _checkout(tmp_path):
    """Synthetic checkout layout for the validator alone: a module location plus a policy tree."""
    root = tmp_path.resolve() / "checkout"
    module = root / ci._MODULE_RELATIVE_PATH
    module.parent.mkdir(parents=True)
    module.write_text("# only the import location matters\n")
    return module, write_policy(root / ci.POLICY_RELATIVE_PATH)


@pytest.mark.parametrize("link", [None, "policy-directory", "policy-file", "verifier-directory"])
def test_symlinked_policy_components_are_refused(tmp_path, link):
    module, policy = _checkout(tmp_path)
    external = write_policy(tmp_path.resolve() / "external")
    if link == "policy-directory":
        shutil.rmtree(policy)
        policy.symlink_to(external, target_is_directory=True)
    elif link == "policy-file":
        (policy / ci.POLICY_FILE).unlink()
        (policy / ci.POLICY_FILE).symlink_to(external / ci.POLICY_FILE)
    elif link == "verifier-directory":
        shutil.rmtree(policy / ci.VERIFIER_DIR)
        (policy / ci.VERIFIER_DIR).symlink_to(external / ci.VERIFIER_DIR, target_is_directory=True)
    if link is None:
        assert ci._checkout_policy_root(policy, module_file=str(module)) == policy
    else:
        with pytest.raises(ci.FulfillmentUnavailable, match="policy-root-untrusted"):
            ci._checkout_policy_root(policy, module_file=str(module))


def test_installed_module_copy_has_no_checkout_policy(tmp_path):
    module, policy = _checkout(tmp_path)
    # Five levels below the checkout root, so only the layout check (not path arithmetic) refuses it.
    root = module.parents[len(ci._MODULE_RELATIVE_PATH.parts) - 1]
    installed = root / "lib" / "python3.11" / "site-packages" / "agent_os_execution_service" / "ckr6_fulfillment_ci.py"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    with pytest.raises(ci.FulfillmentUnavailable, match="policy-root-untrusted"):
        ci._checkout_policy_root(policy, module_file=str(installed))


def test_verifier_symlink_escaping_the_verifier_directory_is_refused(tmp_path):
    """Existing per-file protection; identical bytes, so only the path check can refuse it."""
    policy = write_policy(tmp_path / "p")
    target = policy / "verifiers" / "junit_testcase_passed.py"
    outside = tmp_path / "outside.py"
    outside.write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to(outside)
    assert run(tmp_path, build_routes(), policy=policy)[0].reason == "requirements-unavailable"


# Namespaced JUnit result children (r4789419940).
def _report(child=b""):
    return (b'<testsuite><testcase classname="tests.test_clock" name="test_restores_clock">' + child
            + b'</testcase><testcase classname="tests.test_other" name="test_x"/></testsuite>')


@pytest.mark.parametrize("child", [b'<failure xmlns="urn:other"/>', b'<j:error xmlns:j="urn:other"/>',
                                   b'<skipped xmlns="urn:other"/>'], ids=["failure", "error", "skipped"])
def test_namespaced_result_child_on_the_matching_testcase_never_passes(tmp_path, child):
    check, _, _ = run(tmp_path, build_routes(zip_bytes=_zip(_report(child))))
    assert (check.passed, check.reason) == (False, "criterion-not-independently-verified")


def test_ordinary_passing_testcase_passes_and_foreign_vocabulary_does_not(tmp_path):
    assert run(tmp_path, build_routes(zip_bytes=_zip(_report(b"<system-out>ok</system-out>"))))[0].passed is True
    foreign = _report().replace(b"<testsuite>", b'<testsuite xmlns:m="urn:meta"><m:metadata/>')
    assert run(tmp_path, build_routes(zip_bytes=_zip(foreign)))[0].passed is False


# Canonical not-needed (r4789420021), through the public consumer.
@pytest.mark.parametrize("reasons", [MISSING, None, [], ["other"], ["no-relevant-candidate"],
                                     ["knowledge-not-needed"],
                                     [COMPLETE_ASSESSMENT_NOT_NEEDED_REASON, "extra"],
                                     COMPLETE_ASSESSMENT_NOT_NEEDED_REASON],
                         ids=["missing", "null", "empty", "other", "no-match-code", "legacy-zero-read", "extra", "string"])
def test_public_consumer_requires_the_canonical_not_needed_reason(reasons):
    result = copy.deepcopy(NOT_NEEDED)
    if reasons is MISSING:
        del result["reason_codes"]
    else:
        result["reason_codes"] = reasons
    check, _, _ = public_run(build_routes(result=result))
    assert (check.passed, check.reason) == (False, "lookup-unavailable")


# Validation run belongs to this PR (r4789420080).
def _validation_run(run_id, prs, conclusion="success"):
    candidate = copy.deepcopy(_runs()["workflow_runs"][1]) | {"id": run_id, "conclusion": conclusion}
    if prs is MISSING:
        del candidate["pull_requests"]
    else:
        candidate["pull_requests"] = prs
    return candidate


def _selected_run_id(tmp_path, candidates):
    seam = Seam({f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1":
                 _r(200, {"total_count": len(candidates), "workflow_runs": candidates})})
    spec = ci._CriterionSpec("restores-clock", "junit_testcase_passed.py", "d" * 64, VALIDATION, JOB, "report", ())
    verifier = ci._Verifier(ci._GitHubApi(seam, TOKEN), seam, ci._Policy(tmp_path))
    selected = verifier._run(LandingSubject(REPOSITORY, (ISSUE,), PR, HEAD, f"pr-{PR}"), spec)
    assert len(seam.calls) == 1
    return None if selected is None else selected["id"]


OURS, OTHER, BOTH = [{"number": PR}], [{"number": PR + 1}], [{"number": PR}, {"number": PR + 1}]


@pytest.mark.parametrize("prs,expected", [
    (OURS, RUN_ID), (OTHER, None), (MISSING, None), (None, None), ([], None), (BOTH, None),
    ([{"number": str(PR)}], None), ([{"number": True}], None), ([{}], None), ([PR], None),
], ids=["this-pr", "other-pr-same-sha", "missing", "null", "empty", "ambiguous", "string-number", "bool-number",
        "no-number", "bare-number"])
def test_singleton_run_requires_exactly_one_association_naming_this_pr(tmp_path, prs, expected):
    assert _selected_run_id(tmp_path, [_validation_run(RUN_ID, prs)]) == expected


@pytest.mark.parametrize("order", ["forward", "reverse"])
@pytest.mark.parametrize("candidates,expected", [
    ([(RUN_ID, OURS), (RUN_ID + 1, OTHER)], RUN_ID),
    ([(RUN_ID, OURS), (RUN_ID - 1, OTHER)], RUN_ID),
    ([(RUN_ID, OURS), (RUN_ID + 1, OTHER, "failure")], RUN_ID),
    ([(RUN_ID, OURS), (RUN_ID + 1, OURS, "failure")], None),
    ([(RUN_ID, OURS), (RUN_ID + 1, MISSING)], None),
    ([(RUN_ID, OURS), (RUN_ID - 1, BOTH)], None),
    ([(RUN_ID, OTHER), (RUN_ID + 1, OTHER)], None),
], ids=["newer-other-pr-ignored", "older-other-pr-ignored", "other-pr-failure-ignored", "own-newer-failure-blocks",
        "unknown-owner-fails-closed", "ambiguous-fails-closed", "no-run-of-this-pr"])
def test_mixed_candidates_select_this_prs_newest_run_in_either_order(tmp_path, candidates, expected, order):
    runs = [_validation_run(*spec) for spec in candidates]
    if order == "reverse":
        runs.reverse()
    assert _selected_run_id(tmp_path, runs) == expected


def test_run_of_another_pr_at_the_same_sha_supplies_no_proof(tmp_path):
    routes = build_routes()
    runs = _runs()
    runs["workflow_runs"][1]["pull_requests"] = OTHER
    routes[f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1"] = \
        _r(200, runs)
    check, _, seam = run(tmp_path, routes)
    assert (check.passed, check.reason) == (False, "criterion-not-independently-verified")
    assert _evidence_calls(seam) == []


def test_public_fulfillment_pins_api_origin_before_transport():
    seam = Seam({})
    check, subject = ci.run_fulfillment(
        seam, None, repository=REPOSITORY, event=_event(), policy_root=REAL_POLICY, api_base="",
    )
    assert (check.passed, check.reason, subject) == (False, "github-api-base-untrusted", None)
    assert seam.calls == []


@pytest.mark.parametrize(("wrapper", "expected"), [
    ("suite", True), ("suites", True), ("foreign", False), ("orphan", False), ("nested", False),
])
def test_junit_testcase_must_belong_to_supported_suite(tmp_path, wrapper, expected):
    case = b'<testcase classname="tests.test_clock" name="test_restores_clock"/>'
    xml = {
        "suite": b"<testsuite>" + case + b"</testsuite>",
        "suites": b"<testsuites><testsuite>" + case + b"</testsuite></testsuites>",
        "foreign": b"<report><system-out>finished</system-out></report>",
        "orphan": b"<testsuites><metadata/></testsuites>",
        "nested": b"<testsuite><metadata/></testsuite>",
    }[wrapper]
    # Malformed document tests exercise the patched parser's structure policy.
    if wrapper == "nested":
        xml = b"<testsuite><metadata>" + case + b"</metadata></testsuite>"
    assert run(tmp_path, build_routes(zip_bytes=_zip(xml)))[0].passed is expected


@pytest.mark.parametrize("result_thread", ["pr", "issue"])
def test_fulfillment_rereads_the_pr_selected_by_admission(result_thread):
    routes = build_routes(result=NO_MATCH)
    issue_path, pr_path = [
        f"{API}/repos/{REPOSITORY}/issues/{number}/comments?per_page=100&page=1"
        for number in (ISSUE, PR)
    ]
    request = _request_record(
        _envelope(issue_number=PR, task_reference=f"Implement PR #{PR} at head {HEAD}"), target="pr",
    )
    request["issue_url"] = f"{API}/repos/{REPOSITORY}/issues/{PR}"
    request["html_url"] = f"https://github.com/{REPOSITORY}/pull/{PR}#issuecomment-{REQUEST_ID}"
    result = _comment(NO_MATCH | {"issue_number": PR}, issue=PR)
    result["html_url"] = f"https://github.com/{REPOSITORY}/pull/{PR}#issuecomment-{result['id']}"
    routes[issue_path] = _r(200, [] if result_thread == "pr" else [result])
    routes[pr_path] = _r(200, [request, result] if result_thread == "pr" else [request])
    check, subject, seam = public_run(routes)
    if result_thread == "pr":
        assert (check.passed, check.reason) == (True, "verified-complete-no-match")
        assert subject and subject.linked_issue_numbers == (ISSUE,)
        assert sum(url == pr_path for _, url, _ in seam.calls) == 3
    else:
        assert (check.passed, check.reason) == (False, "lookup-unavailable")
