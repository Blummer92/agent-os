"""Survivor remediation for the trusted-CI lesson-fulfillment call site (``ckr6_fulfillment_ci``).

Each test names the surviving broad mutants (``Bxxx``) it is designed to observe. Every negative case
is paired with a positive control (the unmodified fixture passes) so a red result cannot come from an
unusable fixture. The fake HTTP seam is the existing exact-URL ``Seam``: no network, no GitHub writes.
"""
from __future__ import annotations

import hashlib
import json
import os

import pytest

from agent_os_execution_service import ckr6_fulfillment_ci as ci

from test_ckr6_fulfillment_ci import (
    API, DIGEST, FAILING_XML, HEAD, ISSUE, LESSON, PR, REAL_POLICY, REPOSITORY, REVISION, TOKEN, Seam,
    _event, _r, _runs, _selected_result, _zip, build_routes, run, write_policy,
)
from test_ckr6_mutation_gate import _envelope, _request_record
from test_ckr6_result_consumption import _comment

PULLS = f"{API}/repos/{REPOSITORY}/pulls/{PR}"
RUNS = f"{API}/repos/{REPOSITORY}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100&page=1"
ARTIFACTS = f"{API}/repos/{REPOSITORY}/actions/runs/900/artifacts?per_page=100&name=junit-plan-focused-1"


def _payload(routes, key):
    return json.loads(routes[key].body)


def _passes(tmp_path, **kw):
    check, *_ = run(tmp_path, build_routes(), **kw)
    return check.passed is True


def test_positive_control_the_unmodified_fixture_passes(tmp_path):
    assert _passes(tmp_path)


# ------------------------------------------------------------------- event identity
@pytest.mark.parametrize("pull_request", [
    {"number": "4188", "head": {"sha": HEAD}},          # B104: numeric string
    {"number": True, "head": {"sha": HEAD}},            # B104: bool is not a positive int
    {"number": 4188.0, "head": {"sha": HEAD}},          # B104: float
    {"number": 0, "head": {"sha": HEAD}},
    {"number": -1, "head": {"sha": HEAD}},
    {"number": PR, "head": {"sha": HEAD.upper()}},      # B105: the pattern, not just the type, is checked
    {"number": PR, "head": {"sha": "z" * 40}},
    {"number": PR, "head": {"sha": HEAD[:39]}},
])
def test_event_identity_needs_a_positive_int_and_a_full_lowercase_sha(tmp_path, pull_request):
    check, subject, seam = run(tmp_path, build_routes(), event={"pull_request": pull_request})
    assert (check.passed, check.reason, subject, seam.calls) == (False, "event-invalid", None, [])


def test_workflow_run_events_must_come_from_pull_request_runs(tmp_path):  # B108
    run_event = {"event": "push", "head_sha": HEAD, "pull_requests": [{"number": PR}]}
    check, subject, seam = run(tmp_path / "push", build_routes(), event={"workflow_run": run_event})
    assert (check.passed, check.reason, subject, seam.calls) == (False, "event-invalid", None, [])
    ok, *_ = run(tmp_path / "pr", build_routes(), event={"workflow_run": {**run_event, "event": "pull_request"}})
    assert ok.passed is True  # positive control: the same event shape from a pull_request run is accepted


def test_a_repository_other_than_the_approved_one_is_refused_before_any_request(tmp_path):  # B110
    seam = Seam(build_routes())
    check, subject = ci.run_fulfillment(seam, TOKEN, repository="evil/agent-os", event=_event(),
                                        policy_root=write_policy(tmp_path / "policy"))
    assert (check.passed, check.reason, subject, seam.calls) == (False, "repository-not-allowed", None, [])


# ------------------------------------------------------------------- pull request read
@pytest.mark.parametrize("status", [201, 202, 404, 500])
def test_github_reads_require_exactly_http_200(tmp_path, status):  # B107
    routes = build_routes()
    routes[PULLS] = _r(status, _payload(routes, PULLS))  # the same valid body under a non-200 status
    check, subject, _ = run(tmp_path, routes)
    assert (check.passed, check.reason, subject) == (False, "github-http-error", None)


def test_pull_request_base_repository_must_be_the_approved_repository(tmp_path):  # B111
    routes = build_routes()
    payload = _payload(routes, PULLS)
    payload["base"]["repo"]["full_name"] = "evil/agent-os"
    routes[PULLS] = _r(200, payload)
    check, subject, _ = run(tmp_path, routes)
    assert (check.passed, check.reason, subject) == (False, "pull-request-repository-mismatch", None)


@pytest.mark.parametrize("sha", ["not-a-sha", HEAD.upper(), HEAD[:39]])
def test_pull_request_head_must_be_a_full_lowercase_sha(tmp_path, sha):  # B112
    routes = build_routes()
    payload = _payload(routes, PULLS)
    payload["head"]["sha"] = sha
    routes[PULLS] = _r(200, payload)
    check, subject, _ = run(tmp_path, routes)
    assert (check.passed, check.reason, subject) == (False, "pull-request-invalid", None)


def test_an_unparseable_issue_link_is_an_invalid_pull_request_not_a_missing_link(tmp_path):  # B113
    check, subject, _ = run(tmp_path / "bad", build_routes(pr_body="Closes #" + "1" * 5000))
    assert (check.passed, check.reason, subject) == (False, "pull-request-invalid", None)
    missing, *_ = run(tmp_path / "none", build_routes(pr_body="no linked issue here"))
    assert (missing.passed, missing.reason) == (False, "missing-or-ambiguous-issue")  # the benign path stays distinct


COMMENTS = f"{API}/repos/{REPOSITORY}/issues/{ISSUE}/comments?per_page=100&page=1"


def _repair_request():
    return _request_record(_envelope(operation="failed-repair", task_reference=f"Implement PR #{PR} at head {HEAD}",
                                     attempt_id="attempt-1", failed_hypothesis="the first hypothesis",
                                     result_summary="red"))


def test_a_result_cannot_be_bound_to_a_request_of_another_operation(tmp_path):  # B117
    """The gate reads the issue comments once; two independent re-reads then select the result. An
    issue-start result must never be accepted for a request whose own operation is not issue-start, even
    when the comments change between the gate's read and the re-reads (the owner edits or replaces the
    request). ``select_ckr6_result_comment`` checks only the *result's* operation, so this guard is the
    only barrier against a cross-operation binding that the gate admitted on an earlier snapshot."""
    swapped = _r(200, [_repair_request(), _comment(_selected_result())])
    normal = build_routes()[COMMENTS]
    reads = []

    def changing_comments():
        reads.append(1)
        return normal if len(reads) == 1 else swapped  # only the gate's own read sees the real request

    racing = build_routes()
    racing[COMMENTS] = changing_comments
    check, *_ = run(tmp_path / "racing", racing)
    assert len(reads) >= 2, "the scenario must reach the independent re-read, not stop at the gate"
    assert (check.passed, check.reason, check.proofs) == (False, "lookup-unavailable", ())
    # controls: the identical sequence with an unchanged snapshot passes, and a consistent swapped
    # snapshot is already refused by the gate itself (so only the race reaches the re-read guard)
    control, *_ = run(tmp_path / "control", build_routes())
    assert control.passed is True
    consistent = build_routes()
    consistent[COMMENTS] = swapped
    refused, *_ = run(tmp_path / "consistent", consistent)
    assert refused.passed is False


# ----------------------------------------------------------- selected-lesson population
def _lesson(index, **changes):
    return {"lesson_id": f"LL-{index}", "source_revision": REVISION, "selection_reason_codes": ["relevant"],
            "guidance_sha256": DIGEST, **changes}


def _result_dict(count=1, **changes):
    lessons = [_lesson(i) for i in range(1, count + 1)]
    base = {"operation": "issue-start", "status": "sufficient",
            "selected_lesson_ids": [item["lesson_id"] for item in lessons], "selected_lessons": lessons}
    base.update(changes)
    return base


def test_lessons_are_only_taken_from_a_sufficient_issue_start_result():  # B114
    assert [s.lesson_id for s in ci._selected_from_result(_result_dict())] == ["LL-1"]
    for changes in ({"status": "insufficient"}, {"status": "not-needed"}, {"status": "unavailable-safe-fallback"},
                    {"operation": "failed-repair"}, {"status": None}):
        assert ci._selected_from_result(_result_dict(**changes)) is None, changes


def test_selected_lesson_population_is_nonempty_and_bounded_to_64():  # B115
    assert len(ci._selected_from_result(_result_dict(64))) == 64
    assert ci._selected_from_result(_result_dict(65)) is None
    assert ci._selected_from_result(_result_dict(0)) is None


def test_selected_ids_equal_the_selected_lessons_in_order_and_are_unique():  # B116
    two = _result_dict(2)
    assert len(ci._selected_from_result(two)) == 2
    assert ci._selected_from_result({**two, "selected_lesson_ids": ["LL-2", "LL-1"]}) is None
    duplicated = _result_dict(2)
    duplicated["selected_lessons"][1] = dict(duplicated["selected_lessons"][0])
    duplicated["selected_lesson_ids"] = ["LL-1", "LL-1"]
    assert ci._selected_from_result(duplicated) is None


# --------------------------------------------------------------------- approved policy
def _policy_doc(root):
    return json.loads((root / "lesson_requirements.json").read_text())


def _save(root, doc):
    (root / "lesson_requirements.json").write_text(json.dumps(doc))
    return root


def _criterion(doc):
    return doc["lessons"][LESSON]["criteria"][0]


def _red(tmp_path, root):
    check, *_ = run(tmp_path, build_routes(), policy=root)
    return check.passed is False


def test_policy_larger_than_256_kib_is_refused(tmp_path):  # B122
    root = write_policy(tmp_path / "policy")
    padded = root / "lesson_requirements.json"
    padded.write_text(padded.read_text() + " " * (256 * 1024 + 1))  # still valid JSON, only too large
    assert json.loads(padded.read_text())["version"] == 1
    assert _red(tmp_path, root)


@pytest.mark.parametrize("version", [2, 0, "1", None])
def test_policy_version_must_be_exactly_one(tmp_path, version):  # B123
    root = write_policy(tmp_path / "policy")
    doc = _policy_doc(root)
    doc["version"] = version
    assert _red(tmp_path, _save(root, doc))


def test_policy_verifier_names_are_restricted_to_safe_lowercase_names(tmp_path):  # B124
    root = write_policy(tmp_path / "policy")
    source = (root / "verifiers" / "junit_testcase_passed.py").read_bytes()
    (root / "verifiers" / "Junit_Passed.py").write_bytes(source)  # identical bytes, so the pinned hash still matches
    doc = _policy_doc(root)
    _criterion(doc)["verifier"] = "Junit_Passed.py"
    assert _red(tmp_path, _save(root, doc))


def test_policy_verifier_may_not_be_a_symlink_out_of_the_protected_directory(tmp_path):  # B125
    root = write_policy(tmp_path / "policy")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "v.py").write_bytes((root / "verifiers" / "junit_testcase_passed.py").read_bytes())
    os.symlink(outside / "v.py", root / "verifiers" / "linked.py")
    doc = _policy_doc(root)
    _criterion(doc)["verifier"] = "linked.py"
    assert _red(tmp_path, _save(root, doc))


def test_policy_verifier_larger_than_64_kib_is_refused(tmp_path):  # B126
    root = write_policy(tmp_path / "policy")
    verifier = root / "verifiers" / "junit_testcase_passed.py"
    verifier.write_bytes(verifier.read_bytes() + b"\n# " + b"x" * (64 * 1024) + b"\n")  # still valid Python
    doc = _policy_doc(root)
    _criterion(doc)["verifier_sha256"] = hashlib.sha256(verifier.read_bytes()).hexdigest()  # hash matches: size is the only fault
    assert _red(tmp_path, _save(root, doc))


def test_policy_with_a_duplicated_criterion_id_is_refused(tmp_path):  # B130
    root = write_policy(tmp_path / "policy")
    doc = _policy_doc(root)
    doc["lessons"][LESSON]["criteria"].append(dict(_criterion(doc)))
    check, *_ = run(tmp_path, build_routes(), policy=_save(root, doc))
    # The approved-policy loader reports it; `check_lesson_fulfillment` has its own later guard
    # (``invalid-requirement-plan``). Pass/fail is identical either way: only this finite reason code
    # shows which layer refused, so it is pinned here (see the B130 classification note).
    assert (check.passed, check.reason) == (False, "requirements-unavailable")


# --------------------------------------------------------------------- Actions evidence
def test_duplicate_workflow_run_records_are_ambiguous(tmp_path):  # B131
    routes = build_routes()
    data = _payload(routes, RUNS)
    data["workflow_runs"].append(dict(data["workflow_runs"][1]))  # the validation run listed twice
    routes[RUNS] = _r(200, data)
    check, *_ = run(tmp_path, routes)
    assert check.passed is False


@pytest.mark.parametrize("expired", [True, "false", 0, "absent"])
def test_expired_or_unstated_artifact_state_cannot_fulfill_a_criterion(tmp_path, expired):  # B134
    routes = build_routes()
    data = _payload(routes, ARTIFACTS)
    if expired == "absent":
        del data["artifacts"][0]["expired"]
    else:
        data["artifacts"][0]["expired"] = expired
    routes[ARTIFACTS] = _r(200, data)
    check, *_ = run(tmp_path, routes)
    assert check.passed is False


# ----------------------------------------------------------------------- exit status
def test_main_exits_nonzero_when_the_check_is_red_without_any_exception(tmp_path, monkeypatch, capsys):  # B141
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event()))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    argv = ["--event", str(event_path), "--repository", REPOSITORY, "--policy-root", str(write_policy(tmp_path / "policy"))]
    red = ci.main(argv, http=Seam(build_routes(zip_bytes=_zip(FAILING_XML))))
    verdict = json.loads(capsys.readouterr().out)
    assert red == 1 and verdict["passed"] is False and verdict["reason"] != "fulfillment-runtime-error"
    green = ci.main(argv, http=Seam(build_routes()))
    assert green == 0 and json.loads(capsys.readouterr().out)["passed"] is True
