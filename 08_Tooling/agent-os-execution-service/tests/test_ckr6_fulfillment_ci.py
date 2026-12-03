"""Trusted-CI lesson fulfillment: real adapters over a mocked HTTP seam.

The HTTP seam (``HttpClient.request``) is the only fake. Every GitHub/Actions
response is a GitHub-API-shaped record routed by exact URL, so the production
subject acquisition, mutation-gate lookup, policy loading, run/job/artifact
selection, redirect handling, artifact hashing and pinned verifier all run for
real. Six #4190 landing transitions are covered, plus adversarial cases.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_fulfillment_ci as ci
from agent_os_execution_service.ckr6_lesson_fulfillment import (
    ApprovedCriterion, LandingSubject, RequirementPlan, check_lesson_fulfillment,
)
from agent_os_execution_service.ckr6_production.http import HttpResponse, HttpTransportError
from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson
from test_ckr6_mutation_gate import _envelope, _request_record
from test_ckr6_result_consumption import ISSUE, REPOSITORY, REQUEST_AT, REQUEST_ID, _comment, _result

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
        archive.writestr("exec.xml", xml)
    return buffer.getvalue()


PASSING_XML = (b'<testsuite><testcase classname="tests.test_clock" name="test_restores_clock"/>'
               b'<testcase classname="tests.test_other" name="test_x"><failure/></testcase></testsuite>')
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


def _runs(head=HEAD, validation_conclusion="success", extra=()):
    gate = {"id": 800, "path": ".github/workflows/agent-os-ckr6-mutation-gate.yml", "event": "pull_request",
            "head_sha": head, "head_branch": BRANCH, "repository": {"full_name": REPOSITORY},
            "pull_requests": [{"number": PR}], "created_at": "2026-11-11T09:00:00Z",
            "status": "completed", "conclusion": "failure", "run_attempt": 1}
    validation = {"id": RUN_ID, "path": VALIDATION, "event": "pull_request", "head_sha": head,
                  "head_branch": BRANCH, "repository": {"full_name": REPOSITORY}, "pull_requests": [{"number": PR}],
                  "created_at": "2026-11-11T09:05:00Z", "status": "completed",
                  "conclusion": validation_conclusion, "run_attempt": ATTEMPT}
    return {"total_count": 2 + len(extra), "workflow_runs": [gate, validation, *extra]}


def build_routes(*, result=None, head=HEAD, request_head=HEAD, pr_body=f"Closes #{ISSUE}", zip_bytes=None,
                 job_conclusion="success", validation_conclusion="success", artifact_digest=True):
    zip_bytes = _zip(PASSING_XML) if zip_bytes is None else zip_bytes
    request = _request_record(_envelope(task_reference=f"Implement PR #{PR} at head {request_head}"))
    comments = [request, _comment(result if result is not None else _selected_result())]
    artifact = {"id": ARTIFACT_ID, "name": f"junit-plan-focused-{ATTEMPT}", "expired": False,
                "size_in_bytes": len(zip_bytes), "workflow_run": {"id": RUN_ID, "head_sha": head}}
    if artifact_digest:
        artifact["digest"] = "sha256:" + hashlib.sha256(zip_bytes).hexdigest()
    return {
        f"{API}/repos/{REPOSITORY}/pulls/{PR}": _r(200, {
            "number": PR, "body": pr_body, "head": {"sha": head, "ref": BRANCH, "repo": {"full_name": REPOSITORY}},
            "base": {"repo": {"full_name": REPOSITORY}}}),
        f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={head}&event=pull_request&per_page=100&page=1":
            _r(200, _runs(head, validation_conclusion)),
        f"{API}/repos/{REPOSITORY}/issues/{ISSUE}/comments?per_page=100&page=1": _r(200, comments),
        f"{API}/repos/{REPOSITORY}/issues/{PR}/comments?per_page=100&page=1": _r(200, []),
        f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/attempts/{ATTEMPT}/jobs?per_page=100": _r(200, {"jobs": [{
            "id": JOB_ID, "name": JOB, "run_id": RUN_ID, "run_attempt": ATTEMPT, "head_sha": head,
            "status": "completed", "conclusion": job_conclusion}]}),
        f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-{ATTEMPT}":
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


def run(tmp_path, routes, *, event=None, token=TOKEN, policy=None):
    seam = Seam(routes)
    root = policy if policy is not None else write_policy(tmp_path / "policy")
    check, subject = ci.run_fulfillment(seam, token, repository=REPOSITORY, event=event or _event(),
                                        policy_root=root)
    return check, subject, seam


# ------------------------------------------------------------ six transitions
def test_a_selected_lesson_with_verified_criterion_on_current_head_passes(tmp_path):
    check, subject, seam = run(tmp_path, build_routes())
    assert (check.passed, check.reason) == (True, "all-criteria-independently-verified")
    proof, = check.proofs
    assert (proof.workflow_run_id, proof.run_attempt, proof.job_id, proof.artifact_id) == (RUN_ID, ATTEMPT, JOB_ID, ARTIFACT_ID)
    assert proof.artifact_sha256 == hashlib.sha256(_zip(PASSING_XML)).hexdigest()
    assert proof.lookup.subject == subject and subject.head_sha == HEAD and subject.linked_issue_numbers == (ISSUE,)
    assert subject.task_id == f"pr-{PR}"


def test_b_verified_complete_no_match_passes(tmp_path):
    check, _, _ = run(tmp_path, build_routes(result=NO_MATCH))
    assert (check.passed, check.reason) == (True, "verified-complete-no-match")


def test_b2_verified_not_needed_passes(tmp_path):
    not_needed = _result(status="not-needed", reason_codes=["knowledge-not-needed"], selected_lesson_ids=[],
                         selected_lessons=[], notion_read_performed=False, retrieval_required=False)
    check, _, _ = run(tmp_path, build_routes(result=not_needed))
    assert (check.passed, check.reason) == (True, "verified-complete-no-match")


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


@pytest.mark.parametrize("body", [f"Closes #{ISSUE}\nCloses #{ISSUE + 1}", "No linked issue here."])
def test_d_ambiguous_or_missing_issue_link_is_red(tmp_path, body):
    check, subject, _ = run(tmp_path, build_routes(pr_body=body))
    assert (check.passed, check.reason) == (False, "missing-or-ambiguous-issue")
    assert subject.linked_issue_numbers == ()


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
                                    "size_in_bytes": len(_zip(PASSING_XML)), "digest": "sha256:" + "0" * 64,
                                    "workflow_run": {"id": RUN_ID, "head_sha": HEAD}}]})
    elif case == "selection-without-digest":
        routes = build_routes(result=_result())  # selected lesson lacks guidance_sha256
    return routes


@pytest.mark.parametrize("case", ["no-run", "failed-job", "missing-artifact", "verifier-false", "digest-mismatch"])
def test_e_selected_lesson_without_proof_is_red(tmp_path, case):
    check, _, _ = run(tmp_path, _no_proof_routes(case))
    assert (check.passed, check.reason) == (False, "criterion-not-independently-verified")


def test_junit_utf16_dtd_entity_never_satisfies_criterion(tmp_path):
    # Encoded DTDs must not evade the policy verifier's entity rejection.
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
    # Reject failed runs before fetching downstream jobs/artifacts.
    assert all(f"/actions/runs/{newer['id']}/" not in url for _, url, _ in seam.calls)


def test_redirect_to_non_https_is_red(tmp_path):
    routes = build_routes()
    routes[f"{API}/repos/{REPOSITORY}/actions/artifacts/{ARTIFACT_ID}/zip"] = _r(302, headers={"Location": "http://blob.example.test/a.zip"}, body=b"")
    routes["http://blob.example.test/a.zip"] = _r(200, body=_zip(PASSING_XML))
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
    routes[BLOB] = _r(200, body=_zip(PASSING_XML) + b"x")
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
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event()))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    code = ci.main(["--event", str(event_path), "--repository", REPOSITORY,
                    "--policy-root", str(write_policy(tmp_path / "policy"))], http=Seam(build_routes()))
    out = capsys.readouterr().out
    verdict = json.loads(out)
    assert code == 0 and verdict == {"passed": True, "reason": "all-criteria-independently-verified",
                                     "head_sha": HEAD, "lessons": 1, "proofs": 1}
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

    holder = {}

    def route(method, path, headers, body):
        base = holder["base"]
        routes = build_routes()
        key = API + path if (API + path) in routes else None
        if path == "/blob":
            response = routes[BLOB]
        elif key is None:
            return 404, {}, b"{}"
        else:
            response = routes[key]
            if path.endswith("/zip"):
                return 302, {"Location": base + "/blob"}, b""
            if headers.get("authorization") != "Bearer " + TOKEN:
                return 401, {}, b"{}"
        if path == "/blob" and "authorization" in headers:
            return 400, {}, b"{}"
        return response.status, dict(response.headers), response.body

    with tls_server(route) as base:
        holder["base"] = base
        client = UrllibHttpClient(timeout=10, max_response_bytes=1 << 20, ca_file=CA_FILE)
        check, subject = ci.run_fulfillment(client, TOKEN, repository=REPOSITORY, event=_event(),
                                            policy_root=write_policy(tmp_path / "policy"), api_base=base)
    assert (check.passed, check.reason) == (True, "all-criteria-independently-verified")


# ----------------------------------------------------------- workflow contract
def test_workflow_runs_default_branch_code_read_only():
    path = Path(__file__).resolve().parents[3] / ".github/workflows/agent-os-ckr6-lesson-fulfillment.yml"
    text = path.read_text()
    assert "ref: ${{ github.event.repository.default_branch }}" in text
    assert "persist-credentials: false" in text
    assert "-m agent_os_execution_service.ckr6_fulfillment_ci" in text
    assert "--policy-root 08_Tooling/agent-os-execution-service/ckr6_policy" in text
    assert "GITHUB_TOKEN: ${{ github.token }}" in text
    assert ": write" not in text and "write-all" not in text
    assert "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in text
    assert "pull_request_target" not in text
    assert "github.event.pull_request.head" not in text  # never checks out or trusts PR-head code


# ------------------------------------------------- mutation-driven additions
@pytest.mark.parametrize("token", [None, "", "   "])
def test_absent_or_blank_token_makes_no_request_at_all(tmp_path, token):
    check, _, seam = run(tmp_path, build_routes(), token=token)
    assert (check.passed, check.reason, seam.calls) == (False, "token-unavailable", [])


def test_no_match_with_other_selection_basis_is_red(tmp_path):
    result = copy.deepcopy(NO_MATCH)
    result["handoff_projection"]["known_facts"] = ["coding-knowledge-selection-basis:not-evaluated"]
    assert run(tmp_path, build_routes(result=result))[0].reason == "lookup-unavailable"


def test_not_needed_that_performed_a_read_is_red(tmp_path):
    result = _result(status="not-needed", reason_codes=["knowledge-not-needed"], selected_lesson_ids=[],
                     selected_lessons=[], notion_read_performed=True, retrieval_required=False)
    assert run(tmp_path, build_routes(result=result))[0].passed is False


def test_artifact_from_other_head_is_red(tmp_path):
    routes = build_routes()
    key = f"{API}/repos/{REPOSITORY}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-1"
    routes[key] = _r(200, {"artifacts": [{"id": ARTIFACT_ID, "name": "junit-plan-focused-1", "expired": False,
                                          "size_in_bytes": len(_zip(PASSING_XML)),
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
    routes[BLOB] = _r(200, body=_zip(PASSING_XML) + b"x")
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
    {"issue_number": ISSUE + 1}, {"repository": "evil/agent-os"},
])
def test_lookup_backstops_refuse_results_the_selector_would_normally_reject(tmp_path, monkeypatch, change):
    """Pin the adapter's own authority and binding re-checks independently of the bridge selector."""
    real = ci._Lookup._select

    def tampered(self, reader, subject, request_comment_id):
        return {**real(self, reader, subject, request_comment_id), **change}
    monkeypatch.setattr(ci._Lookup, "_select", tampered)
    check, _, _ = run(tmp_path, build_routes())
    assert not check.passed and check.reason == "lookup-unavailable"
