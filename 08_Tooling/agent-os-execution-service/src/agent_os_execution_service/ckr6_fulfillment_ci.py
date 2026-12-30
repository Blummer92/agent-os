"""Registered trusted-CI call site for ``check_lesson_fulfillment``.

Run only by ``.github/workflows/agent-os-ckr6-lesson-fulfillment.yml`` from a
default-branch checkout (``persist-credentials: false``). Every input is
acquired here, independently:

* the landing subject (repository, PR, exact head, linked issue) comes from
  the Actions event's PR identity plus an authenticated ``GET /pulls/{n}``;
  the head must equal the event head, and the linked issue is resolved by the
  CKR6 mutation gate's own PR-body rule. Comments and artifacts never supply
  an issue number or a head;
* the lookup is the mutation gate's head-bound selection (newest trusted owner
  request naming the FULL head SHA, postdating the server-observed head)
  followed by two independent re-reads whose selected results must hash
  identically;
* requirements come only from ``ckr6_policy/lesson_requirements.json`` in the
  checkout this module executes from (``--policy-root`` must name that fixed
  path; it is never an override), and must match lesson id, revision and
  guidance digest;
* each criterion is evaluated by a pinned verifier (sha256 of the verifier
  bytes is part of the policy) against one artifact of one successful job of
  one successful run of this exact head, and only when an authenticated
  ``ProducerBinding`` proves that job uploaded that artifact. No trusted
  producer reader exists yet, so every selected lesson's criterion is red.

The token comes only from ``GITHUB_TOKEN`` in the environment and is never
logged, returned or placed in an exception. Output is one bounded JSON line of
finite reason codes and integers. Nothing here writes to GitHub or grants any
authority; making the published check required is an owner decision.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote, urlsplit

from scripts.agent_os_issue_acceptance import exact_file_draft_route

from agent_memory_context_manager.lesson_retrieval_orchestrator import is_complete_assessment_not_needed

from . import ckr6_github_bridge as bridge
from .ckr6_github_reader import GITHUB_API_BASE_URL, GitHubIssueCommentReadUnavailable
from .ckr6_lesson_fulfillment import (
    ApprovedCriterion, CriterionProof, LandingSubject, LessonCheck, LookupEvidence, RequirementPlan,
    check_lesson_fulfillment,
)
from .ckr6_model_gateway.contract import canonical_json, sha256_text
from .ckr6_mutation_gate import (
    ADMITTED, BOUNDARY_BLOCKED, DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID, ISSUE_LINK_AMBIGUOUS,
    PaginatedIssueCommentReader, _pr_parent_issue, _trusted_boundary_requests,
    run_gate,
)
from .ckr6_production.http import HttpClient, HttpResponse, HttpTransportError, UrllibHttpClient
from .ckr_guidance_delivery import SelectedLesson

_SHA40 = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"[a-zA-Z0-9_.:\-]{1,128}")
_LESSON_ID = re.compile(r"[A-Z][A-Z0-9]{0,15}-[1-9][0-9]{0,8}")
_WORKFLOW_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9_.\-]{1,96}\.ya?ml")
_VERIFIER_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\.py")
_TEXT = re.compile(r"[^\x00-\x1f\x7f]{1,256}")
_MAX_EVENT_BYTES = 1024 * 1024
_MAX_POLICY_BYTES = 256 * 1024
_MAX_VERIFIER_BYTES = 64 * 1024
_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
_MAX_RUN_PAGES = 10
_PAGE_SIZE = 100
_MAX_LESSONS = 64
_MAX_CRITERIA = 16  # mirrors ckr6_lesson_fulfillment._MAX_CRITERIA_PER_LESSON
_MAX_ARGUMENTS = 8
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_READ_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "agent-os-ckr6-fulfillment",
    "X-GitHub-Api-Version": "2022-11-28",
}
POLICY_RELATIVE_PATH = Path("08_Tooling/agent-os-execution-service/ckr6_policy")
POLICY_FILE = "lesson_requirements.json"
VERIFIER_DIR = "verifiers"


class FulfillmentUnavailable(RuntimeError):
    """Bounded failure. ``args[0]`` is a finite reason code; never a body or token."""

    @property
    def reason(self) -> str:
        return str(self.args[0]) if self.args else "fulfillment-unavailable"


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _match(pattern: re.Pattern[str], value: object) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


class _GitHubApi:
    """Token-bound GETs through the bounded HTTP seam. Reading never authenticates by
    construction: every call re-checks the token and fails closed when it is absent."""

    def __init__(self, http: HttpClient, token: str | None, *, api_base: str = GITHUB_API_BASE_URL) -> None:
        self._http = http
        self._token = token
        self._base = api_base.rstrip("/")

    def __repr__(self) -> str:
        return "_GitHubApi(token=<redacted>)"

    def _auth_headers(self) -> dict[str, str]:
        token = self._token
        if type(token) is not str or not token.strip():
            raise FulfillmentUnavailable("token-unavailable")
        return {**_READ_HEADERS, "Authorization": "Bearer " + token}

    def rebase(self, url: str) -> str:
        """Map the canonical API origin onto the configured base (tests only change the base)."""
        if url.startswith(GITHUB_API_BASE_URL):
            return self._base + url[len(GITHUB_API_BASE_URL):]
        return url

    def get_raw(self, path: str) -> HttpResponse:
        headers = self._auth_headers()
        try:
            return self._http.request("GET", self._base + path, headers=headers)
        except HttpTransportError as exc:
            raise FulfillmentUnavailable("github-" + exc.reason_code) from None

    def get_json(self, path: str, *, max_bytes: int | None = None) -> Any:
        response = self.get_raw(path)
        if response.status != 200:
            raise FulfillmentUnavailable("github-http-error")
        if max_bytes is not None and len(response.body) > max_bytes:
            raise FulfillmentUnavailable("github-response-oversized")
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise FulfillmentUnavailable("github-response-invalid") from None

    def comment_reader(self) -> PaginatedIssueCommentReader:
        api = self

        class _Token:
            def get_installation_token(self) -> str | None:
                token = api._token
                return token if type(token) is str and token.strip() else None

        def http_get(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
            try:
                response = api._http.request("GET", api.rebase(url), headers=headers)
            except HttpTransportError:
                raise GitHubIssueCommentReadUnavailable("github-api-failure") from None
            return response.status, response.body

        return PaginatedIssueCommentReader(token_provider=_Token(), http_get=http_get)


@dataclass(frozen=True, slots=True)
class _PullRecord:
    head_ref: str
    head_repository: str


def _event_identity(event: Mapping[str, Any]) -> tuple[int, str]:
    pull = event.get("pull_request")
    if isinstance(pull, Mapping):
        number = pull.get("number")
        head = pull.get("head")
        sha = head.get("sha") if isinstance(head, Mapping) else None
    else:
        run = event.get("workflow_run")
        if not isinstance(run, Mapping) or run.get("event") != "pull_request":
            raise FulfillmentUnavailable("event-invalid")
        prs = run.get("pull_requests")
        if not isinstance(prs, list) or len(prs) != 1 or not isinstance(prs[0], Mapping):
            raise FulfillmentUnavailable("event-pull-request-unbound")
        number = prs[0].get("number")
        sha = run.get("head_sha")
    if not _positive(number) or not _match(_SHA40, sha):
        raise FulfillmentUnavailable("event-invalid")
    return number, sha


def _verify_exact_file_subject(
    api: _GitHubApi, *, number: int, head_sha: str, pull: Mapping[str, object],
) -> None:
    """Reuse the existing grant and Git verifier, bound to our PR snapshot."""
    prefix = f"{GITHUB_API_BASE_URL}/repos/{exact_file_draft_route.REPO}/"
    pull_url = f"{prefix}pulls/{number}"

    def read(url: str) -> Mapping[str, object]:
        if not url.startswith(prefix):
            raise FulfillmentUnavailable("exact-file-route-unverified")
        payload = api.get_json(url.removeprefix(GITHUB_API_BASE_URL), max_bytes=512 * 1024)
        if not isinstance(payload, Mapping):
            raise FulfillmentUnavailable("exact-file-route-unverified")
        if url == pull_url and any(
            payload.get(key) != pull.get(key)
            for key in ("number", "state", "draft", "title", "body", "head", "base")
        ):
            raise FulfillmentUnavailable("pr-observation-changed")
        return payload

    try:
        exact_file_draft_route.verify(number, read, expected_head=head_sha)
    except (exact_file_draft_route.VerificationFailure, subprocess.TimeoutExpired, OSError) as exc:
        raise FulfillmentUnavailable("exact-file-route-unverified") from exc


def _acquire(api: _GitHubApi, *, repository: str, event: Mapping[str, Any]) -> tuple[LandingSubject, _PullRecord]:
    if repository != bridge.GITHUB_REPOSITORY:
        raise FulfillmentUnavailable("repository-not-allowed")
    if not isinstance(event, Mapping):
        raise FulfillmentUnavailable("event-invalid")
    number, event_head = _event_identity(event)
    pull = api.get_json(f"/repos/{repository}/pulls/{number}")
    if not isinstance(pull, Mapping) or pull.get("number") != number:
        raise FulfillmentUnavailable("pull-request-invalid")
    head, base = pull.get("head"), pull.get("base")
    base_repo = base.get("repo") if isinstance(base, Mapping) else None
    if not isinstance(base_repo, Mapping) or base_repo.get("full_name") != repository:
        raise FulfillmentUnavailable("pull-request-repository-mismatch")
    head_sha = head.get("sha") if isinstance(head, Mapping) else None
    if not _match(_SHA40, head_sha):
        raise FulfillmentUnavailable("pull-request-invalid")
    if head_sha != event_head:
        raise FulfillmentUnavailable("head-not-current")
    head_repo = head.get("repo")
    head_ref = head.get("ref")
    head_repository = head_repo.get("full_name") if isinstance(head_repo, Mapping) else None
    if type(head_ref) is not str or not head_ref.strip() or type(head_repository) is not str:
        raise FulfillmentUnavailable("pull-request-invalid")
    try:
        parent = _pr_parent_issue(pull, number)
    except ValueError as exc:
        if str(exc) != ISSUE_LINK_AMBIGUOUS:
            raise FulfillmentUnavailable("pull-request-invalid") from None
        linked, pr_thread_only = (), False
    else:
        linked = () if parent is None else (parent,)
        pr_thread_only = False
        if parent is None and number in exact_file_draft_route.WORKSTREAMS:
            _verify_exact_file_subject(api, number=number, head_sha=head_sha, pull=pull)
            pr_thread_only = True
    subject = LandingSubject(repository=repository, linked_issue_numbers=linked, pr_number=number,
                             head_sha=head_sha, task_id=f"pr-{number}", pr_thread_only=pr_thread_only)
    return subject, _PullRecord(head_ref, head_repository)


def acquire_landing_subject(http: HttpClient, token: str | None, *, repository: str,
                            event: Mapping[str, Any]) -> LandingSubject:
    """Acquire the exact landing subject from Actions context plus an authenticated PR read."""
    return _acquire(_GitHubApi(http, token), repository=repository, event=event)[0]


# --------------------------------------------------------------------------- lookup
def _completed_no_match(result: Mapping[str, Any]) -> bool:
    """Mirror of ``TaskStartObservation.completed_no_match`` (canonical correlated no-match)."""
    if (
        result.get("operation") != "issue-start"
        or result.get("status") != "insufficient"
        or result.get("reason_codes") != ["no-relevant-candidate"]
        or result.get("selected_lesson_ids") != []
        or result.get("selected_lessons") != []
    ):
        return False
    handoff = result.get("handoff_projection")
    facts = handoff.get("known_facts") if isinstance(handoff, Mapping) else None
    if type(facts) is not list or any(type(fact) is not str for fact in facts):
        return False
    return [f for f in facts if f.startswith("coding-knowledge-selection-basis:")] == [
        "coding-knowledge-selection-basis:no-relevant-signal"
    ]


def _verified_not_needed(result: Mapping[str, Any]) -> bool:
    """A completed independent assessment that found no applicable lesson (#4254).

    Issue start always requires the assessment, so the producer's only
    ``not-needed`` reason is the complete-snapshot code. A legacy zero-read
    ``knowledge-not-needed`` record (or one denying the read/requirement) is
    stale evidence and never verifies. A caller that declared a lesson was
    required does not change a verified empty search (#4539).
    """
    return (
        result.get("operation") == "issue-start"
        and is_complete_assessment_not_needed(
            result.get("status"), result.get("reason_codes"), result.get("selected_lesson_ids"))
        and type(result.get("reason_codes")) is list
        and type(result.get("selected_lesson_ids")) is list
        and result.get("selected_lessons") in ([], None)
        and result.get("notion_read_performed") is True
        and result.get("retrieval_required") is True
    )


def _selected_from_result(result: Mapping[str, Any]) -> tuple[SelectedLesson, ...] | None:
    if result.get("operation") != "issue-start" or result.get("status") != "sufficient":
        return None
    ids, lessons = result.get("selected_lesson_ids"), result.get("selected_lessons")
    if type(ids) is not list or type(lessons) is not list or not lessons or len(lessons) > _MAX_LESSONS:
        return None
    out = []
    for item in lessons:
        if not isinstance(item, Mapping):
            return None
        lesson_id, revision, digest = item.get("lesson_id"), item.get("source_revision"), item.get("guidance_sha256")
        if (not _match(_LESSON_ID, lesson_id) or type(revision) is not str or not revision
                or revision.strip() != revision or len(revision) > 128 or not _match(_SHA256, digest)):
            return None
        out.append(SelectedLesson(lesson_id, revision, digest))
    if [s.lesson_id for s in out] != ids or len(set(ids)) != len(ids):
        return None
    return tuple(out)


class _Lookup:
    def __init__(self, api: _GitHubApi, pull: _PullRecord) -> None:
        self._api = api
        self._pull = pull

    def _select(self, reader: PaginatedIssueCommentReader, subject: LandingSubject,
                request_comment_id: int, issue_number: int) -> tuple[int, dict[str, object]]:
        trusted = []
        threads = (("pr", subject.pr_number),)
        if issue_number != subject.pr_number:
            threads = (("issue", issue_number), *threads)
        for kind, number in threads:
            comments = reader.read_issue_comments(subject.repository, number)
            trusted.extend(r for r in _trusted_boundary_requests(
                comments, repository=subject.repository, thread_number=number, target_kind=kind,
                allowed_actor=DEFAULT_ALLOWED_ACTOR, allowed_actor_id=DEFAULT_ALLOWED_ACTOR_ID,
            ) if r.comment_id == request_comment_id)
        if len(trusted) != 1 or trusted[0].envelope.operation != "issue-start":
            raise FulfillmentUnavailable("lookup-request-thread-unverified")
        request = trusted[0]
        return request.envelope.issue_number, bridge.select_ckr6_result_comment(
            request.thread_comments, expected_request_comment_id=request_comment_id,
            expected_request_created_at=request.created_at, expected_issue_number=request.envelope.issue_number,
            expected_repository=subject.repository, expected_operation="issue-start",
            expected_target_kind=request.target_kind,
        )

    def __call__(self, subject: LandingSubject) -> LookupEvidence | None:
        try:
            if type(subject) is not LandingSubject or (issue_number := subject.ckr6_thread_number) is None:
                return None
            reader = self._api.comment_reader()
            decision = run_gate(
                reader=reader, repository=subject.repository, issue_number=issue_number,
                pr_number=subject.pr_number, head_repository=self._pull.head_repository,
                head_branch=self._pull.head_ref, head_sha=subject.head_sha,
            )
            if decision.reason_code not in (ADMITTED, BOUNDARY_BLOCKED) or not _positive(decision.request_comment_id):
                return None
            thread_number, first = self._select(reader, subject, decision.request_comment_id, issue_number)
            second_thread, second = self._select(reader, subject, decision.request_comment_id, issue_number)
            digest = sha256_text(canonical_json(first))
            if second_thread != thread_number or sha256_text(canonical_json(second)) != digest:
                return None
            if any(first.get(flag) is not False for flag in bridge._AUTHORITY_FLAGS):
                return None
            if first.get("repository") != subject.repository or first.get("issue_number") != thread_number:
                return None
            if _completed_no_match(first) or _verified_not_needed(first):
                selected: tuple[SelectedLesson, ...] = ()
            else:
                found = _selected_from_result(first)
                if found is None:
                    return None
                selected = found
            return LookupEvidence(subject=subject, request_comment_id=decision.request_comment_id,
                                  result_sha256=digest, selected=selected)
        except Exception:  # noqa: BLE001 - unavailable, never a no-match
            return None


# -------------------------------------------------------------------------- policy
@dataclass(frozen=True, slots=True)
class _CriterionSpec:
    criterion_id: str
    verifier_name: str
    verifier_sha256: str
    workflow_path: str
    job_name: str
    artifact_name: str
    arguments: tuple[tuple[str, str], ...]


class _Policy:
    """Strictly validated protected policy from the trusted default-branch checkout."""

    def __init__(self, policy_root: str | os.PathLike[str]) -> None:
        self._root = Path(policy_root)
        self.specs: dict[tuple[str, str], _CriterionSpec] = {}

    def _load(self) -> Mapping[str, Any]:
        path = self._root / POLICY_FILE
        data = path.read_bytes()
        if len(data) > _MAX_POLICY_BYTES:
            raise FulfillmentUnavailable("policy-too-large")
        policy = json.loads(data.decode("utf-8"))
        if (not isinstance(policy, dict) or set(policy) != {"version", "lessons"}
                or type(policy["version"]) is not int or policy["version"] != 1):
            raise FulfillmentUnavailable("policy-invalid")
        if not isinstance(policy["lessons"], dict) or len(policy["lessons"]) > _MAX_LESSONS:
            raise FulfillmentUnavailable("policy-invalid")
        return policy

    def verifier_bytes(self, name: str) -> bytes:
        if not _match(_VERIFIER_NAME, name):
            raise FulfillmentUnavailable("policy-verifier-invalid")
        directory = (self._root / VERIFIER_DIR).resolve()
        path = (directory / name).resolve()
        if path.parent != directory or not path.is_file():
            raise FulfillmentUnavailable("policy-verifier-invalid")
        data = path.read_bytes()
        if len(data) > _MAX_VERIFIER_BYTES:
            raise FulfillmentUnavailable("policy-verifier-invalid")
        return data

    def _criterion(self, raw: object) -> _CriterionSpec:
        keys = {"criterion_id", "verifier", "verifier_sha256", "workflow_path", "job_name", "artifact_name", "arguments"}
        if not isinstance(raw, dict) or set(raw) != keys:
            raise FulfillmentUnavailable("policy-invalid")
        args = raw["arguments"]
        if (not isinstance(args, dict) or len(args) > _MAX_ARGUMENTS
                or any(not _match(_TOKEN, k) or not _match(_TEXT, v) for k, v in args.items())):
            raise FulfillmentUnavailable("policy-invalid")
        if (not _match(_TOKEN, raw["criterion_id"]) or not _match(_SHA256, raw["verifier_sha256"])
                or not _match(_WORKFLOW_PATH, raw["workflow_path"]) or not _match(_TEXT, raw["job_name"])
                or not _match(_TEXT, raw["artifact_name"])):
            raise FulfillmentUnavailable("policy-invalid")
        if hashlib.sha256(self.verifier_bytes(raw["verifier"])).hexdigest() != raw["verifier_sha256"]:
            raise FulfillmentUnavailable("policy-verifier-hash-mismatch")
        return _CriterionSpec(raw["criterion_id"], raw["verifier"], raw["verifier_sha256"], raw["workflow_path"],
                              raw["job_name"], raw["artifact_name"], tuple(sorted(args.items())))

    def __call__(self, lesson: SelectedLesson) -> RequirementPlan | None:
        try:
            if type(lesson) is not SelectedLesson:
                return None
            entry = self._load()["lessons"].get(lesson.lesson_id)
            if not isinstance(entry, dict) or set(entry) != {"source_revision", "guidance_sha256", "criteria"}:
                return None
            if entry["source_revision"] != lesson.source_revision or entry["guidance_sha256"] != lesson.guidance_sha256:
                return None  # a changed lesson needs a re-approved plan
            raw = entry["criteria"]
            if not isinstance(raw, list) or not 0 < len(raw) <= _MAX_CRITERIA:
                return None
            specs = [self._criterion(item) for item in raw]
            if len({s.criterion_id for s in specs}) != len(specs):
                return None
            for spec in specs:
                self.specs[(lesson.lesson_id, spec.criterion_id)] = spec
            return RequirementPlan(lesson, tuple(ApprovedCriterion(s.criterion_id, s.verifier_sha256) for s in specs))
        except Exception:  # noqa: BLE001
            return None


# ------------------------------------------------------------------------ verifier
@dataclass(frozen=True, slots=True)
class ProducerBinding:
    """Authenticated statement that one job of one run attempt uploaded one artifact.

    Only a trusted producer reader may return this, from a record whose issuer is
    independent of the PR-controlled workflow and which names the producing job
    (main's ``VerifiedJobOutput`` rule: authenticated producer receipt or equivalent
    provider evidence, no name join). GitHub's run-scoped artifact listing, a job's
    success, a matching name or digest, or a payload claiming a job id cannot build
    one. Constructing it is not authentication. No such reader exists yet.
    """

    repository: str
    pr_number: int
    head_sha: str
    workflow_path: str
    workflow_run_id: int
    run_attempt: int
    job_id: int
    artifact_id: int
    artifact_sha256: str


# (repository, workflow_run_id, run_attempt, artifact_id) -> the authenticated record, or None.
ProducerReader = Callable[[str, int, int, int], ProducerBinding | None]


def _same_binding(actual: object, expected: ProducerBinding) -> bool:
    # Field-by-field with exact types: dataclass equality would accept True for 1.
    return type(actual) is ProducerBinding and all(
        type(getattr(actual, f.name)) is type(getattr(expected, f.name))
        and getattr(actual, f.name) == getattr(expected, f.name) for f in fields(ProducerBinding))


class _Verifier:
    def __init__(self, api: _GitHubApi, http: HttpClient, policy: _Policy,
                 producer: ProducerReader | None = None) -> None:
        self._api = api
        self._http = http
        self._policy = policy
        self._producer = producer

    def _run(self, subject: LandingSubject, spec: _CriterionSpec) -> Mapping[str, Any] | None:
        repo, head = subject.repository, subject.head_sha
        matching: list[Mapping[str, Any]] = []
        for page in range(1, _MAX_RUN_PAGES + 1):
            data = self._api.get_json(f"/repos/{repo}/actions/runs?head_sha={head}&event=pull_request"
                                      f"&per_page={_PAGE_SIZE}&page={page}")
            runs = data.get("workflow_runs") if isinstance(data, Mapping) else None
            if not isinstance(runs, list) or len(runs) > _PAGE_SIZE:
                return None
            for run in runs:
                source = run.get("repository") if isinstance(run, Mapping) else None
                if (isinstance(run, Mapping) and run.get("path") == spec.workflow_path and run.get("head_sha") == head
                        and run.get("event") == "pull_request" and isinstance(source, Mapping)
                        and source.get("full_name") == repo):
                    # Exactly one provider PR association (the shadow-evidence and event-identity
                    # rule). Another PR's run at this SHA is not ours; a missing or ambiguous one
                    # might be this PR's newest run, so it fails the selection instead of being skipped.
                    prs = run.get("pull_requests")
                    if (not isinstance(prs, list) or len(prs) != 1 or not isinstance(prs[0], Mapping)
                            or not _positive(prs[0].get("number"))):
                        return None
                    if prs[0]["number"] == subject.pr_number:
                        matching.append(run)
            if len(runs) < _PAGE_SIZE:
                break
        else:
            return None  # pagination incomplete
        if not matching:
            return None
        ids = [run.get("id") for run in matching]
        if any(not _positive(i) for i in ids) or len(set(ids)) != len(ids):
            return None  # duplicate run records are ambiguous
        newest = max(matching, key=lambda run: run["id"])
        if (newest.get("status") != "completed" or newest.get("conclusion") != "success"
                or not _positive(newest.get("run_attempt"))):
            return None
        return newest

    def _job(self, subject: LandingSubject, run: Mapping[str, Any], spec: _CriterionSpec) -> int | None:
        data = self._api.get_json(f"/repos/{subject.repository}/actions/runs/{run['id']}/attempts/"
                                  f"{run['run_attempt']}/jobs?per_page={_PAGE_SIZE}")
        jobs = data.get("jobs") if isinstance(data, Mapping) else None
        if not isinstance(jobs, list) or len(jobs) >= _PAGE_SIZE:
            return None
        named = [job for job in jobs if isinstance(job, Mapping) and job.get("name") == spec.job_name]
        if len(named) != 1:
            return None
        job = named[0]
        if (job.get("run_id") != run["id"] or job.get("run_attempt") != run["run_attempt"]
                or job.get("head_sha") != subject.head_sha or job.get("status") != "completed"
                or job.get("conclusion") != "success" or not _positive(job.get("id"))):
            return None
        return job["id"]

    def _artifact(self, subject: LandingSubject, run: Mapping[str, Any], spec: _CriterionSpec) -> Mapping[str, Any] | None:
        name = spec.artifact_name.replace("{run_attempt}", str(run["run_attempt"]))
        data = self._api.get_json(f"/repos/{subject.repository}/actions/runs/{run['id']}/artifacts"
                                  f"?per_page={_PAGE_SIZE}&name={quote(name, safe='')}")
        artifacts = data.get("artifacts") if isinstance(data, Mapping) else None
        if not isinstance(artifacts, list) or len(artifacts) >= _PAGE_SIZE:
            return None
        named = [a for a in artifacts if isinstance(a, Mapping) and a.get("name") == name]
        if len(named) != 1:
            return None
        artifact = named[0]
        origin = artifact.get("workflow_run")
        size = artifact.get("size_in_bytes")
        if (artifact.get("expired") is not False or not _positive(artifact.get("id"))
                or not isinstance(origin, Mapping) or origin.get("id") != run["id"]
                or origin.get("head_sha") != subject.head_sha
                or type(size) is not int or not 0 < size <= _MAX_ARTIFACT_BYTES):
            return None
        return artifact

    def _download(self, subject: LandingSubject, artifact: Mapping[str, Any]) -> bytes | None:
        response = self._api.get_raw(f"/repos/{subject.repository}/actions/artifacts/{artifact['id']}/zip")
        if response.status in _REDIRECTS:
            location = response.headers.get("location")
            parts = urlsplit(location) if type(location) is str else None
            if parts is None or parts.scheme != "https" or not parts.hostname:
                return None
            try:  # blob storage URL is pre-signed: the GitHub credential is never forwarded
                response = self._http.request("GET", location, headers={"User-Agent": _READ_HEADERS["User-Agent"]})
            except HttpTransportError:
                return None
        if response.status != 200 or not 0 < len(response.body) <= _MAX_ARTIFACT_BYTES:
            return None
        if len(response.body) != artifact["size_in_bytes"]:
            return None
        return response.body

    def _evaluate(self, spec: _CriterionSpec, criterion_id: str, payload: bytes) -> bool:
        source = self._policy.verifier_bytes(spec.verifier_name)
        if hashlib.sha256(source).hexdigest() != spec.verifier_sha256:
            return False
        namespace: dict[str, Any] = {"__name__": "ckr6_policy_verifier_" + spec.verifier_name[:-3]}
        exec(compile(source, spec.verifier_name, "exec"), namespace)  # noqa: S102 - pinned, hash-checked trusted code
        verify = namespace.get("verify")
        if not callable(verify):
            return False
        return verify(payload, criterion_id, dict(spec.arguments)) is True

    def __call__(self, lookup: LookupEvidence, lesson: SelectedLesson,
                 criterion: ApprovedCriterion) -> CriterionProof | None:
        try:
            if self._producer is None:
                return None  # producer identity unestablished: run-scoped metadata alone is never proof
            spec = self._policy.specs.get((lesson.lesson_id, criterion.criterion_id))
            if spec is None or spec.verifier_sha256 != criterion.verifier_sha256:
                return None
            subject = lookup.subject
            run = self._run(subject, spec)
            if run is None:
                return None
            job_id = self._job(subject, run, spec)
            artifact = self._artifact(subject, run, spec) if job_id is not None else None
            payload = self._download(subject, artifact) if artifact is not None else None
            if payload is None:
                return None
            digest = hashlib.sha256(payload).hexdigest()
            reported = artifact.get("digest")
            if reported is not None and reported != "sha256:" + digest:
                return None
            expected = ProducerBinding(subject.repository, subject.pr_number, subject.head_sha, spec.workflow_path,
                                       run["id"], run["run_attempt"], job_id, artifact["id"], digest)
            if not _same_binding(self._producer(subject.repository, run["id"], run["run_attempt"], artifact["id"]),
                                 expected):
                return None  # another job, attempt, PR/head or digest, or no authenticated record
            if not self._evaluate(spec, criterion.criterion_id, payload):
                return None
            return CriterionProof(lookup=lookup, lesson=lesson, criterion=criterion, workflow_run_id=run["id"],
                                  run_attempt=run["run_attempt"], job_id=job_id, artifact_id=artifact["id"],
                                  artifact_sha256=digest)
        except Exception:  # noqa: BLE001 - not independently verified
            return None


@dataclass(frozen=True, slots=True)
class CiAdapters:
    read_complete_lookup: Callable[[LandingSubject], LookupEvidence | None]
    read_approved_requirements: Callable[[SelectedLesson], RequirementPlan | None]
    verify_criterion: Callable[[LookupEvidence, SelectedLesson, ApprovedCriterion], CriterionProof | None]


_MODULE_RELATIVE_PATH = POLICY_RELATIVE_PATH.parent / "src" / "agent_os_execution_service" / "ckr6_fulfillment_ci.py"


def _checkout_policy_root(policy_root: str | os.PathLike[str], *, module_file: str = __file__) -> Path:
    """Return the fixed policy directory of the checkout this module was imported from.

    ``policy_root`` confirms that location and never overrides it; a relative path
    resolves against the working directory (the launcher runs from the checkout
    root). The policy therefore shares the trust of the code judging with it. The
    directory, policy file and verifier directory must not be symlinks. An installed
    copy has no checkout policy. This does not authenticate a Git revision: the
    protected launcher must still execute default-branch code.
    """
    try:
        module = Path(module_file).resolve(strict=True)
        parts = _MODULE_RELATIVE_PATH.parts
        if module.parts[-len(parts):] == parts:
            expected = module.parents[len(parts) - 1] / POLICY_RELATIVE_PATH
            policy_file, verifiers = expected / POLICY_FILE, expected / VERIFIER_DIR
            if (Path(policy_root).absolute() == expected
                    and all(path.resolve(strict=True) == path for path in (expected, policy_file, verifiers))
                    and expected.is_dir() and policy_file.is_file() and verifiers.is_dir()):
                return expected
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    raise FulfillmentUnavailable("policy-root-untrusted")


def run_fulfillment(http: HttpClient, token: str | None, *, repository: str, event: Mapping[str, Any],
                    policy_root: str | os.PathLike[str],
                    api_base: str = GITHUB_API_BASE_URL) -> tuple[LessonCheck, LandingSubject | None]:
    """Evaluate the landing check with this checkout's fixed policy, before any network access.

    No producer reader is composed: an authenticated job-to-artifact source does not
    exist yet, so a selected lesson's criterion cannot be proven.
    """
    if type(api_base) is not str or api_base != GITHUB_API_BASE_URL:
        return LessonCheck(False, "github-api-base-untrusted"), None
    try:
        root = _checkout_policy_root(policy_root)
    except FulfillmentUnavailable as exc:
        return LessonCheck(False, exc.reason), None
    return _run_fulfillment(http, token, repository=repository, event=event, policy_root=root)


def _run_fulfillment(http: HttpClient, token: str | None, *, repository: str, event: Mapping[str, Any],
                     policy_root: Path, api_base: str = GITHUB_API_BASE_URL,
                     producer: ProducerReader | None = None) -> tuple[LessonCheck, LandingSubject | None]:
    api = _GitHubApi(http, token, api_base=api_base)
    try:
        subject, pull = _acquire(api, repository=repository, event=event)
    except FulfillmentUnavailable as exc:
        return LessonCheck(False, exc.reason), None
    policy = _Policy(policy_root)
    adapters = CiAdapters(_Lookup(api, pull), policy, _Verifier(api, http, policy, producer))
    check = check_lesson_fulfillment(
        subject, read_complete_lookup=adapters.read_complete_lookup,
        read_approved_requirements=adapters.read_approved_requirements, verify_criterion=adapters.verify_criterion,
    )
    return check, subject


_REASON = re.compile(r"[a-z0-9][a-z0-9:-]{0,95}")


def verdict_line(check: LessonCheck, subject: LandingSubject | None) -> str:
    reason = check.reason if _match(_REASON, check.reason) else "fulfillment-runtime-error"
    return json.dumps({
        "passed": check.passed is True,
        "reason": reason,
        "head_sha": subject.head_sha if subject is not None else None,
        "lessons": len({p.lesson.lesson_id for p in check.proofs}),
        "proofs": len(check.proofs),
    }, sort_keys=True)


def _load_event(path: str) -> Mapping[str, Any]:
    if os.path.getsize(path) > _MAX_EVENT_BYTES:
        raise ValueError("event too large")
    with open(path, encoding="utf-8") as handle:
        event = json.load(handle)
    if not isinstance(event, Mapping):
        raise ValueError("event must be an object")
    return event


def main(argv: Sequence[str] | None = None, *, http: HttpClient | None = None) -> int:
    parser = argparse.ArgumentParser(description="Trusted CKR6 lesson-fulfillment landing check.")
    parser.add_argument("--event", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--policy-root", required=True)
    args = parser.parse_args(argv)
    try:
        client = http if http is not None else UrllibHttpClient(timeout=30, max_response_bytes=_MAX_ARTIFACT_BYTES)
        check, subject = run_fulfillment(client, os.environ.get("GITHUB_TOKEN"), repository=args.repository,
                                         event=_load_event(args.event), policy_root=args.policy_root)
    except Exception:  # noqa: BLE001 - nothing unbounded leaves this process
        print(json.dumps({"passed": False, "reason": "fulfillment-runtime-error", "head_sha": None,
                          "lessons": 0, "proofs": 0}, sort_keys=True))
        return 1
    print(verdict_line(check, subject))
    return 0 if check.passed is True else 1


if __name__ == "__main__":
    sys.exit(main())
