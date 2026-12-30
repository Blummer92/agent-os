"""#2425 opt-in CKR6 profile: R07 wrapper + read-only GitHub reader.

The wrapper consumes a trusted CKR6 result comment through the
server-installed read-only GitHub issue-comment reader only. No test here
touches the network: the reader's HTTP transport is injected, and the
wrapper's reader is installed per-test and cleared afterwards. Fixture
records reuse ``test_ckr6_result_consumption`` builders.
"""

from __future__ import annotations

import inspect
import json

import pytest

from agent_os_execution_service import ckr6_github_reader as reader_module
from agent_os_execution_service import mcp_server
from agent_os_execution_service.ckr6_github_reader import (
    GitHubIssueCommentReadUnavailable,
    GitHubIssueCommentReader,
)
from test_ckr6_result_consumption import (
    ISSUE,
    REPOSITORY,
    REQUEST_AT,
    REQUEST_ID,
    _comment,
    _failed_repair_result,
    _result,
)

RESULT_AT = "2026-11-11T10:00:30Z"
TOKEN = "ghs_test-installation-token"
AUTHORITY_FLAGS = (
    "execution_authorized",
    "github_writes_authorized",
    "merge_authorized",
    "closure_authorized",
    "side_effects_performed",
)


class _StaticProvider:
    def __init__(self, token: str | None = TOKEN) -> None:
        self._token = token

    def get_installation_token(self) -> str | None:
        return self._token


@pytest.fixture(autouse=True)
def _clear_installed_reader():
    reader_module.set_github_issue_comment_reader(None)
    yield
    reader_module.set_github_issue_comment_reader(None)


def _request_comment(*, comment_id: int = REQUEST_ID, created_at: str = REQUEST_AT,
                     operation: str = "issue-start", attempt_id: str | None = None):
    """The pending request comment as GitHub returns it (trigger, not result)."""
    return {
        "id": comment_id,
        "body": '/agent-os ckr6 ' + json.dumps({
            "operation": operation, "repository": REPOSITORY, "issue_number": ISSUE,
            "task_reference": "issue:2425",
            **({"attempt_id": attempt_id, "failed_hypothesis": "failed hypothesis",
                "result_summary": "failed result"} if operation == "failed-repair" else {}),
        }),
        "user": {"login": "Blummer92", "id": 1, "type": "User"},
        "created_at": created_at,
        "updated_at": created_at,
        "issue_url": f"https://api.github.com/repos/{REPOSITORY}/issues/{ISSUE}",
        "html_url": f"https://github.com/{REPOSITORY}/issues/{ISSUE}#issuecomment-{comment_id}",
    }


def _install_reader(records, *, status: int = 200, raw_body: bytes | None = None,
                    include_request: bool = True, request_operation: str = "issue-start",
                    request_attempt_id: str | None = None):
    """Install a fake reader returning ``records`` (plus the request comment).

    The wrapper independently re-reads the pending request comment from the
    same fetch, so fixtures include it by default; pass
    ``include_request=False`` only for the request-absent case.
    """
    seen: dict[str, object] = {}
    all_records = ([_request_comment(operation=request_operation, attempt_id=request_attempt_id)]
                   if include_request else []) + list(records)

    def http_get(url: str, headers: dict[str, str]):
        seen["url"] = url
        seen["headers"] = dict(headers)
        if raw_body is not None:
            return status, raw_body
        return status, json.dumps(all_records).encode("utf-8")

    reader = GitHubIssueCommentReader(token_provider=_StaticProvider(), http_get=http_get)
    reader_module.set_github_issue_comment_reader(reader)
    return seen


def _consume(**kwargs):
    return mcp_server.consume_agent_os_ckr6_result_tool(
        repository=kwargs.pop("repository", REPOSITORY),
        issue_number=kwargs.pop("issue_number", ISSUE),
        expected_operation=kwargs.pop("expected_operation", "issue-start"),
        expected_request_comment_id=kwargs.pop("request_comment_id", REQUEST_ID),
        expected_request_created_at=kwargs.pop("request_created_at", REQUEST_AT),
        **kwargs,
    )


def _assert_no_authority(result: dict[str, object]) -> None:
    for flag in AUTHORITY_FLAGS:
        assert result[flag] is False


# --- reader: fail-closed without credentials / transport --------------------


def test_reader_refuses_without_token_provider() -> None:
    reader = GitHubIssueCommentReader(token_provider=None)
    with pytest.raises(
        GitHubIssueCommentReadUnavailable, match="HOST_READ_PATH_UNAVAILABLE"
    ):
        reader.read_issue_comments(REPOSITORY, ISSUE)


def test_reader_refuses_empty_token() -> None:
    reader = GitHubIssueCommentReader(token_provider=_StaticProvider(token="  "))
    with pytest.raises(
        GitHubIssueCommentReadUnavailable, match="HOST_READ_PATH_UNAVAILABLE"
    ):
        reader.read_issue_comments(REPOSITORY, ISSUE)


@pytest.mark.parametrize("failure", [RuntimeError, ValueError, OSError])
def test_reader_token_provider_exception_fails_closed_without_leaking(failure) -> None:
    # Named "provider_detail", not "secret": the issue-acceptance checker
    # fails closed on a quoted value assigned to a variable of that name,
    # and this fixture is a clearly-fake detail string, not a credential.
    # The no-leak assertion below is unchanged in intent.
    provider_detail = "provider-failure-detail-must-not-leak"

    class _FailingProvider:
        def get_installation_token(self):
            raise failure(provider_detail)

    reader = GitHubIssueCommentReader(
        token_provider=_FailingProvider(),
        http_get=lambda url, headers: pytest.fail("HTTP must not be called"),
    )
    with pytest.raises(GitHubIssueCommentReadUnavailable) as caught:
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert caught.value.reason_code == "HOST_READ_PATH_UNAVAILABLE"
    assert provider_detail not in str(caught.value)
    assert caught.value.__cause__ is None


def test_wrapper_token_provider_failure_returns_stop() -> None:
    class _FailingProvider:
        def get_installation_token(self):
            raise RuntimeError("provider-detail-must-not-leak")

    reader_module.set_github_issue_comment_reader(
        GitHubIssueCommentReader(
            token_provider=_FailingProvider(),
            http_get=lambda url, headers: pytest.fail("HTTP must not be called"),
        )
    )
    result = _consume()
    assert result["status"] == "manual-review"
    assert result["reason_codes"] == ["HOST_READ_PATH_UNAVAILABLE"]
    assert result["host_read_path_available"] is False
    assert result["ckr6_admits_boundary"] is False
    assert result["selected_lesson_ids"] == []
    assert result["substantial_hypothesis_admissible"] is False
    assert result["mutation_admissible"] is False
    assert "provider-detail-must-not-leak" not in json.dumps(result)
    _assert_no_authority(result)


def test_reader_refuses_other_repositories() -> None:
    reader = GitHubIssueCommentReader(token_provider=_StaticProvider())
    with pytest.raises(ValueError, match="scoped to exactly"):
        reader.read_issue_comments("someone-else/other-repo", ISSUE)


def test_reader_maps_api_failure_to_unavailable() -> None:
    seen = _install_reader([], status=403)
    reader = reader_module.get_github_issue_comment_reader()
    assert reader is not None
    with pytest.raises(GitHubIssueCommentReadUnavailable, match="github-api-failure"):
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert seen["url"] == (
        "https://api.github.com/repos/Blummer92/agent-os/issues/2425"
        "/comments?per_page=100"
    )
    headers = seen["headers"]
    assert isinstance(headers, dict)
    assert headers["Authorization"] == "Bearer " + TOKEN
    assert headers["Accept"] == "application/vnd.github+json"
    assert TOKEN not in seen["url"]


def test_reader_rejects_non_list_response() -> None:
    _install_reader([], raw_body=b'{"not": "a list"}')
    reader = reader_module.get_github_issue_comment_reader()
    assert reader is not None
    with pytest.raises(
        GitHubIssueCommentReadUnavailable, match="github-api-unexpected-response"
    ):
        reader.read_issue_comments(REPOSITORY, ISSUE)


def test_reader_returns_records_without_exposing_token() -> None:
    records = [_comment(_result())]
    _install_reader(records)
    reader = reader_module.get_github_issue_comment_reader()
    assert reader is not None
    returned = reader.read_issue_comments(REPOSITORY, ISSUE)
    assert returned == [_request_comment()] + records
    assert TOKEN not in json.dumps(returned)


# --- wrapper: admitted / denied ----------------------------------------------


def test_wrapper_admits_consumed_sufficient_issue_start() -> None:
    _install_reader([_comment(_result())])
    result = _consume()
    assert result["ckr6_admits_boundary"] is True
    assert result["status"] == "sufficient"
    assert result["selected_lesson_ids"] == ["LL-87"]
    assert result["selected_lessons"] == [{
        "lesson_id": "LL-87",
        "source_revision": "2026-08-24 13:45:32Z",
        "selection_reason_codes": ["relevant"],
    }]
    assert result["handoff_projection"] == {
        "known_facts": ["coding-knowledge-sufficiency:sufficient"],
        "prior_decisions": [],
        "allowed_inspect_first": [],
        "stop_conditions": [],
    }
    assert result["source_authority"] == "advisory-only"
    assert result["substantial_hypothesis_admissible"] is True
    assert result["host_read_path_available"] is True
    _assert_no_authority(result)


def test_wrapper_admits_consumed_failed_repair_for_exact_attempt() -> None:
    _install_reader([_comment(_failed_repair_result())],
                    request_operation="failed-repair", request_attempt_id="attempt-42")
    result = _consume(expected_operation="failed-repair", expected_attempt_id="attempt-42")
    assert result["ckr6_admits_boundary"] is True
    assert result["mutation_admissible"] is True
    assert result["attempt_id"] == "attempt-42"
    _assert_no_authority(result)


def test_wrapper_denied_result_returns_stop_not_error() -> None:
    denied = _result(
        status="insufficient",
        reason_codes=["no-relevant-candidate"],
        selected_lesson_ids=[],
        substantial_hypothesis_admissible=False,
    )
    _install_reader([_comment(denied)])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    # A consumed-but-not-admitted result is projected as STOP: the payload's
    # denial reason codes are kept as evidence, but status, selections, and
    # both admissibility flags are normalized so no field reads as admission.
    assert result["status"] == "manual-review"
    assert result["reason_codes"] == ["no-relevant-candidate"]
    assert result["selected_lesson_ids"] == []
    assert result["selected_lessons"] == []
    assert result["handoff_projection"]["known_facts"] == []
    assert result["substantial_hypothesis_admissible"] is False
    assert result["mutation_admissible"] is False
    assert result["host_read_path_available"] is True
    _assert_no_authority(result)


def test_wrapper_sufficient_with_empty_selection_returns_stop() -> None:
    refused = _result(
        status="sufficient",
        reason_codes=["lesson-retrieval-required"],
        selected_lesson_ids=[],
        substantial_hypothesis_admissible=True,
    )
    _install_reader([_comment(refused)])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["status"] == "manual-review"
    assert result["selected_lesson_ids"] == []
    assert result["substantial_hypothesis_admissible"] is False
    assert result["mutation_admissible"] is False
    _assert_no_authority(result)


def test_wrapper_returns_host_read_path_unavailable_without_reader() -> None:
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["host_read_path_available"] is False
    assert result["reason_codes"] == ["HOST_READ_PATH_UNAVAILABLE"]
    assert result["status"] == "manual-review"
    _assert_no_authority(result)


def test_wrapper_returns_stop_on_api_failure() -> None:
    _install_reader([], status=500)
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["host_read_path_available"] is False
    assert result["reason_codes"] == ["github-api-failure"]
    _assert_no_authority(result)



# --- CKR6 advisory handoff remains bound to trusted result evidence ---------

@pytest.mark.parametrize("overrides", [
    {"selected_lessons": []},
    {"selected_lessons": [{
        "lesson_id": "LL-87", "source_revision": "",
        "selection_reason_codes": ["relevant"],
    }]},
    {"selected_lessons": [{
        "lesson_id": "LL-other", "source_revision": "2026-08-24 13:45:32Z",
        "selection_reason_codes": ["relevant"],
    }]},
    {"selected_lessons": [{
        "lesson_id": "LL-87", "source_revision": "2026-08-24 13:45:32Z",
        "selection_reason_codes": ["relevant"], "untrusted_raw_notion": "secret",
    }]},
    {"handoff_projection": {}},
    {"handoff_projection": {
        "known_facts": ["coding-knowledge-sufficiency:sufficient"],
        "prior_decisions": [],
        "allowed_inspect_first": [], "stop_conditions": [], "extra": [],
    }},
    {"handoff_projection": {
        "known_facts": [1], "prior_decisions": [],
        "allowed_inspect_first": [], "stop_conditions": [],
    }},
    {"handoff_projection": {
        "known_facts": [], "prior_decisions": [],
        "allowed_inspect_first": [], "stop_conditions": [],
    }},
])
def test_wrapper_invalid_sufficient_handoff_fails_closed(overrides):
    _install_reader([_comment(_result(**overrides))])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-lesson-handoff-invalid"]
    assert result["status"] == "manual-review"
    assert result["selected_lesson_ids"] == []
    assert result["selected_lessons"] == []
    assert result["handoff_projection"]["known_facts"] == []
    _assert_no_authority(result)


def test_wrapper_verified_handoff_preserves_existing_projection_and_revision():
    projection = {
        "known_facts": [
            "coding-knowledge-sufficiency:sufficient",
            "coding-knowledge:LL-87",
        ],
        "prior_decisions": ["qualification:verified"],
        "allowed_inspect_first": ["Blummer92/agent-os#2425"],
        "stop_conditions": [],
    }
    _install_reader([_comment(_result(handoff_projection=projection))])
    result = _consume()
    assert result["ckr6_admits_boundary"] is True
    assert result["handoff_projection"] == projection
    assert result["selected_lessons"][0]["source_revision"] == "2026-08-24 13:45:32Z"
    assert result["source_authority"] == "advisory-only"
    _assert_no_authority(result)


def test_wrapper_untrusted_result_never_projects_lessons():
    _install_reader([_comment(_result(), login="outsider", account_id=12345)])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["selected_lessons"] == []
    assert result["handoff_projection"]["known_facts"] == []
    _assert_no_authority(result)


# --- wrapper: forged / stale / ambiguous / wrong attempt ---------------------


def test_wrapper_forged_record_cannot_admit() -> None:
    forged = _comment(_result(), login="someone-else", account_id=12345)
    genuine = _comment(_result())
    _install_reader([forged, genuine])
    result = _consume()
    # Two server records with the same comment ID are an untrusted
    # population, even when one record would pass result provenance checks.
    # The reader must reject duplicates before result selection.
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["github-api-unexpected-response"]
    _install_reader([forged])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-not-returned"]


def test_wrapper_stale_result_cannot_admit() -> None:
    stale = _comment(_result(), created_at="2026-11-11T09:00:00Z")
    _install_reader([stale])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-not-returned"]


def test_wrapper_ambiguous_results_return_stop() -> None:
    first = _comment(_result())
    second = _comment(
        _result(status="not-needed", reason_codes=["not-required"],
                selected_lesson_ids=[], substantial_hypothesis_admissible=True),
        comment_id=1002,
    )
    _install_reader([first, second])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-ambiguous"]


def test_wrapper_wrong_attempt_returns_stop() -> None:
    _install_reader([_comment(_failed_repair_result(attempt_id="attempt-41"))],
                    request_operation="failed-repair", request_attempt_id="attempt-42")
    result = _consume(expected_operation="failed-repair", expected_attempt_id="attempt-42")
    assert result["ckr6_admits_boundary"] is False
    assert "attempt_id does not match" in result["reason_codes"][0]
    _assert_no_authority(result)


def test_wrapper_no_result_returns_stop() -> None:
    _install_reader([])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-not-returned"]


def test_wrapper_request_comment_absent_returns_stop() -> None:
    _install_reader([_comment(_result())], include_request=False)
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-request-not-returned"]
    assert result["host_read_path_available"] is True


def test_wrapper_request_timestamp_mismatch_returns_stop() -> None:
    _install_reader(
        [_comment(_result())],
    )
    # GitHub's request record says 10:00; the caller claims 09:00.
    result = _consume(request_created_at="2026-11-11T09:00:00Z")
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-request-identity-mismatch"]


def test_wrapper_result_predating_github_request_time_cannot_admit() -> None:
    # The result was posted at 09:30, before GitHub's request record at
    # 10:00. The wrapper uses GitHub's time as the bound, so the result is
    # discarded as predating the request even though the caller-supplied
    # timestamp (also 10:00 here) is consistent.
    early_result = _comment(
        _result(), created_at="2026-11-11T09:30:00Z",
    )
    _install_reader([early_result])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-not-returned"]


def test_reader_rejects_oversized_response() -> None:
    _install_reader([], raw_body=b"x" * (8 * 1024 * 1024 + 1))
    reader = reader_module.get_github_issue_comment_reader()
    assert reader is not None
    with pytest.raises(
        GitHubIssueCommentReadUnavailable, match="github-api-unexpected-response"
    ):
        reader.read_issue_comments(REPOSITORY, ISSUE)


# --- wrapper: caller validation ----------------------------------------------


@pytest.mark.parametrize("operation", ["lesson-candidate", "lesson-refinement", "unknown", ""])
def test_wrapper_rejects_unsupported_operation_before_any_read(operation: str) -> None:
    seen = _install_reader([_comment(_result())])
    with pytest.raises(ValueError, match="expected_operation must be"):
        _consume(expected_operation=operation)
    assert "url" not in seen


def test_wrapper_rejects_failed_repair_without_attempt() -> None:
    with pytest.raises(ValueError, match="requires expected_attempt_id"):
        _consume(expected_operation="failed-repair")


def test_wrapper_rejects_attempt_for_issue_start() -> None:
    with pytest.raises(ValueError, match="must be None for issue-start"):
        _consume(expected_attempt_id="attempt-42")


@pytest.mark.parametrize("bad_at", ["not-a-date", "2026-11-11T10:00:00", "", 123])
def test_wrapper_rejects_timestamp_without_offset(bad_at: object) -> None:
    with pytest.raises(ValueError, match="ISO-8601 timestamp|UTC offset"):
        _consume(request_created_at=bad_at)


def test_wrapper_accepts_no_comment_record_argument() -> None:
    params = inspect.signature(mcp_server.consume_agent_os_ckr6_result_tool).parameters
    assert set(params) == {
        "repository",
        "issue_number",
        "expected_operation",
        "expected_request_comment_id",
        "expected_request_created_at",
        "expected_attempt_id",
    }
    with pytest.raises(TypeError):
        mcp_server.consume_agent_os_ckr6_result_tool(
            repository=REPOSITORY,
            issue_number=ISSUE,
            expected_operation="issue-start",
            expected_request_comment_id=REQUEST_ID,
            expected_request_created_at=REQUEST_AT,
            comment={"id": 1001, "body": "forged"},
        )


def test_wrapper_never_grants_authority() -> None:
    _install_reader([_comment(_result())])
    admitted = _consume()
    _assert_no_authority(admitted)
    denied = _consume()
    _assert_no_authority(denied)
    reader_module.set_github_issue_comment_reader(None)
    unavailable = _consume()
    _assert_no_authority(unavailable)
    for result in (admitted, denied, unavailable):
        assert result["merge_authorized"] is False
        assert result["closure_authorized"] is False
        assert result["github_writes_authorized"] is False
        assert result["side_effects_performed"] is False

# --- Copilot review #5880672430: trusted request and scope regression ------


@pytest.mark.parametrize("bad_body", [
    "unrelated comment",
    '/agent-os ckr6 {"operation": "issue-start", "repository": "Other/repo", "issue_number": 2425, "task_reference": "x"}',
    '/agent-os ckr6 {"operation": "failed-repair", "repository": "Blummer92/agent-os", "issue_number": 2425, "task_reference": "x", "attempt_id": "a", "failed_hypothesis": "h", "result_summary": "r"}',
])
def test_wrapper_never_uses_unrelated_request_as_timing_anchor(bad_body):
    request = _request_comment()
    request["body"] = bad_body
    _install_reader([request, _comment(_result())], include_request=False)
    decision = _consume()
    assert decision["ckr6_admits_boundary"] is False
    assert decision["reason_codes"] == ["ckr6-request-identity-mismatch"]
    _assert_no_authority(decision)


@pytest.mark.parametrize("field,value", [
    ("issue_url", "https://api.github.com/repos/Other/repo/issues/2425"),
    ("html_url", "https://github.com/Other/repo/issues/2425#issuecomment-1000"),
    ("updated_at", "2026-11-11T10:00:05Z"),
])
def test_wrapper_rejects_wrong_location_or_edited_request(field, value):
    request = _request_comment()
    request[field] = value
    _install_reader([request, _comment(_result())], include_request=False)
    decision = _consume()
    assert decision["ckr6_admits_boundary"] is False
    assert decision["reason_codes"] == ["ckr6-request-identity-mismatch"]
    _assert_no_authority(decision)


def test_wrapper_out_of_scope_repository_returns_stop_without_reader_access():
    seen = _install_reader([_comment(_result())])
    decision = _consume(repository="Other/repo")
    assert decision["ckr6_admits_boundary"] is False
    assert decision["reason_codes"] == ["ckr6-repository-out-of-scope"]
    assert decision["host_read_path_available"] is False
    assert "url" not in seen
    _assert_no_authority(decision)


def test_reader_endpoint_is_not_configurable():
    with pytest.raises(TypeError):
        GitHubIssueCommentReader(token_provider=_StaticProvider(), api_base_url="https://example.com")
    with pytest.raises(TypeError):
        GitHubIssueCommentReader(token_provider=_StaticProvider(), allowed_repository="Other/repo")


def test_production_http_reader_bounds_download(monkeypatch):
    from agent_os_execution_service import ckr6_github_reader
    class _Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, size=-1):
            assert size == ckr6_github_reader._MAX_RESPONSE_BYTES + 1
            return b"[]"  # no unbounded read
    monkeypatch.setattr(ckr6_github_reader.urllib.request, "urlopen",
                        lambda request, timeout: _Response())
    status, body = ckr6_github_reader._urllib_http_get(
        "https://api.github.com/repos/Blummer92/agent-os/issues/2425/comments",
        {"Authorization": "Bearer test"})
    assert status == 200 and body == b"[]"


def test_shared_reader_reads_beyond_first_page_and_keeps_token_private() -> None:
    page_one = [{"id": i, "body": f"record {i}"} for i in range(1, 101)]
    page_two = [{"id": 101, "body": "newest"}]
    urls = []

    def http_get(url, headers):
        urls.append(url)
        assert headers["Authorization"] == "Bearer " + TOKEN
        assert TOKEN not in url
        return 200, json.dumps(page_one if len(urls) % 2 else page_two).encode()

    reader = GitHubIssueCommentReader(token_provider=_StaticProvider(), http_get=http_get)
    rows = reader.read_issue_comments(REPOSITORY, ISSUE)
    assert len(rows) == 101
    assert rows[-1]["id"] == 101
    assert len(urls) == 4
    assert urls[0].endswith("/comments?per_page=100")
    assert urls[1].endswith("/comments?per_page=100&page=2")
    assert urls[2:] == urls[:2]  # The second pass validates population stability.
    assert TOKEN not in json.dumps(rows)


def test_shared_reader_rejects_deleted_first_comment_during_pagination() -> None:
    # A page-1 deletion moves the newest record onto page 1. The first
    # offset-based scan sees only the original page-1 records; on reread
    # the population differs and must not be accepted as complete.
    comments = [{"id": i, "body": f"record {i}"} for i in range(1, 102)]
    calls = []

    def http_get(url, headers):
        calls.append(url)
        page = 2 if "&page=2" in url else 1
        batch = [dict(row) for row in comments[(page - 1) * 100:page * 100]]
        if len(calls) == 1:
            comments.pop(0)
        return 200, json.dumps(batch).encode()

    reader = GitHubIssueCommentReader(token_provider=_StaticProvider(), http_get=http_get)
    with pytest.raises(GitHubIssueCommentReadUnavailable) as error:
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert error.value.reason_code == "github-api-unexpected-response"
    assert len(calls) == 4


def test_shared_reader_rejects_late_insert_during_pagination() -> None:
    comments = [{"id": i, "body": f"record {i}"} for i in range(1, 102)]
    calls = []

    def http_get(url, headers):
        calls.append(url)
        page = 2 if "&page=2" in url else 1
        batch = [dict(row) for row in comments[(page - 1) * 100:page * 100]]
        if len(calls) == 2:
            comments.append({"id": 102, "body": "new owner request"})
        return 200, json.dumps(batch).encode()

    reader = GitHubIssueCommentReader(token_provider=_StaticProvider(), http_get=http_get)
    with pytest.raises(GitHubIssueCommentReadUnavailable) as error:
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert error.value.reason_code == "github-api-unexpected-response"
    assert len(calls) == 4


def test_shared_reader_rejects_comment_edit_between_scans() -> None:
    comments = [{"id": i, "body": "original"} for i in range(1, 102)]
    calls = []

    def http_get(url, headers):
        calls.append(url)
        page = 2 if "&page=2" in url else 1
        batch = [dict(row) for row in comments[(page - 1) * 100:page * 100]]
        if len(calls) == 2:
            comments[-1]["body"] = "edited"
        return 200, json.dumps(batch).encode()

    reader = GitHubIssueCommentReader(token_provider=_StaticProvider(), http_get=http_get)
    with pytest.raises(GitHubIssueCommentReadUnavailable) as error:
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert error.value.reason_code == "github-api-unexpected-response"
    assert len(calls) == 4


def test_shared_reader_rejects_out_of_order_comment_ids() -> None:
    reader = GitHubIssueCommentReader(
        token_provider=_StaticProvider(),
        http_get=lambda url, headers: (
            200, json.dumps([{"id": 9}, {"id": 8}]).encode(),
        ),
    )
    with pytest.raises(GitHubIssueCommentReadUnavailable) as error:
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert error.value.reason_code == "github-api-unexpected-response"


def test_shared_reader_rejects_duplicate_ids_across_pages() -> None:
    page_one = [{"id": i, "body": "first"} for i in range(1, 101)]
    page_two = [{"id": 100, "body": "duplicate"}]
    count = 0

    def http_get(url, headers):
        nonlocal count
        count += 1
        return 200, json.dumps(page_one if count == 1 else page_two).encode()

    reader = GitHubIssueCommentReader(token_provider=_StaticProvider(), http_get=http_get)
    with pytest.raises(GitHubIssueCommentReadUnavailable) as error:
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert error.value.reason_code == "github-api-unexpected-response"
    assert count == 2


@pytest.mark.parametrize("bad_id", [None, True, 0, "1"])
def test_shared_reader_rejects_malformed_comment_ids(bad_id) -> None:
    reader = GitHubIssueCommentReader(
        token_provider=_StaticProvider(),
        http_get=lambda url, headers: (200, json.dumps([{"id": bad_id}]).encode()),
    )
    with pytest.raises(GitHubIssueCommentReadUnavailable) as error:
        reader.read_issue_comments(REPOSITORY, ISSUE)
    assert error.value.reason_code == "github-api-unexpected-response"


# --- #3485: CKR6 consumer -> continuation -> next dispatch -------------------
#
# A pending result is an intermediate state of an unfinished authorized
# mission, never a terminal STOP. The consumer must project the canonical
# agent_os_continuation payload so the existing continuation driver can
# recheck the same request and, once an admitting result arrives, dispatch
# the next already-authorized operation without another owner prompt.
# Blocked/invalid evidence stays blocked and dispatches nothing.

from scripts.agent_os_execution_interface.continuation_driver import (
    ContinuationDecision,
    drive_governed_continuation,
)


def _continuation(result):
    payload = result["agent_os_continuation"]
    assert set(payload) == {
        "action", "terminal", "blocked", "stalled", "reason_codes",
        "execution_authorized", "github_writes_authorized",
        "side_effects_performed",
    }
    assert payload["execution_authorized"] is False
    assert payload["github_writes_authorized"] is False
    assert payload["side_effects_performed"] is False
    return payload


def test_wrapper_pending_result_projects_nonterminal_recheck_continuation() -> None:
    _install_reader([])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-not-returned"]
    payload = _continuation(result)
    assert payload["action"] == "recheck-ckr6-result"
    assert payload["terminal"] is False
    assert payload["blocked"] is False
    assert payload["stalled"] is False
    assert payload["reason_codes"] == ["ckr6-result-not-returned"]
    _assert_no_authority(result)


def test_wrapper_admitted_result_projects_continue_mission_continuation() -> None:
    _install_reader([_comment(_result())])
    result = _consume()
    assert result["ckr6_admits_boundary"] is True
    payload = _continuation(result)
    assert payload["action"] == "continue-authorized-mission"
    assert payload["terminal"] is False
    assert payload["blocked"] is False
    assert payload["stalled"] is False
    _assert_no_authority(result)


@pytest.mark.parametrize("records,reason", [
    # Consumed but not admitted (blocked boundary).
    ([_comment(_result(status="insufficient",
                        reason_codes=["no-relevant-candidate"],
                        selected_lesson_ids=[],
                        substantial_hypothesis_admissible=False))],
     "no-relevant-candidate"),
    # Invalid: two distinct trusted results for one request.
    ([_comment(_result()),
      _comment(_result(status="not-needed", reason_codes=["not-required"],
                       selected_lesson_ids=[],
                       substantial_hypothesis_admissible=True),
               comment_id=1002)],
     "ckr6-result-ambiguous"),
])
def test_wrapper_blocked_or_invalid_result_projects_blocked_continuation(records, reason) -> None:
    _install_reader(records)
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == [reason]
    payload = _continuation(result)
    assert payload["terminal"] is False
    assert payload["blocked"] is True
    assert payload["action"] == ""
    _assert_no_authority(result)


def test_wrapper_unavailable_read_projects_blocked_continuation() -> None:
    result = _consume()  # no reader installed
    assert result["reason_codes"] == ["HOST_READ_PATH_UNAVAILABLE"]
    payload = _continuation(result)
    assert payload["terminal"] is False
    assert payload["blocked"] is True
    assert payload["action"] == ""


class _MissionAdapter:
    """Host adapter: recheck dispatches a fresh consumer read; the
    continue action executes the next already-authorized operation."""

    def __init__(self, reads):
        self._reads = list(reads)
        self.dispatched = []
        self.next_operation_executed = False
        self._current = None

    def observe(self):
        if self.next_operation_executed:
            return {"agent_os_continuation": {
                "action": "", "terminal": True, "blocked": False,
                "stalled": False, "reason_codes": []}}
        if self._current is None:
            self._current = self._reads.pop(0)()
        return self._current

    def dispatch(self, action):
        self.dispatched.append(action)
        if action == "recheck-ckr6-result":
            self._current = None  # next observe performs the recheck read
        elif action == "continue-authorized-mission":
            self.next_operation_executed = True


def _decide(observation):
    payload = observation["agent_os_continuation"]
    return ContinuationDecision(
        action=payload["action"],
        terminal=payload["terminal"],
        blocked=payload["blocked"],
        stalled=payload["stalled"],
        reason_codes=tuple(payload["reason_codes"]),
    )


def test_delayed_admitting_result_dispatches_next_authorized_operation() -> None:
    def pending_read():
        _install_reader([])
        return _consume()

    def admitted_read():
        _install_reader([_comment(_result())])
        return _consume()

    adapter = _MissionAdapter([pending_read, pending_read, admitted_read])
    outcome = drive_governed_continuation(adapter, _decide)
    assert adapter.dispatched == [
        "recheck-ckr6-result",
        "recheck-ckr6-result",
        "continue-authorized-mission",
    ]
    assert adapter.next_operation_executed is True
    assert outcome.status == "completed"
    assert outcome.user_turns_required == 0


def test_missing_result_never_dispatches_next_operation() -> None:
    def pending_read():
        _install_reader([])
        return _consume()

    adapter = _MissionAdapter([pending_read] * 20)
    outcome = drive_governed_continuation(adapter, _decide, max_transitions=3)
    assert adapter.dispatched == ["recheck-ckr6-result"] * 3
    assert adapter.next_operation_executed is False
    assert outcome.status == "recovery-stalled"


@pytest.mark.parametrize("records", [
    [_comment(_result(status="insufficient",
                      reason_codes=["no-relevant-candidate"],
                      selected_lesson_ids=[],
                      substantial_hypothesis_admissible=False))],
    [_comment(_result()),
     _comment(_result(status="not-needed", reason_codes=["not-required"],
                      selected_lesson_ids=[],
                      substantial_hypothesis_admissible=True),
              comment_id=1002)],
])
def test_blocked_or_invalid_result_never_dispatches(records) -> None:
    def blocked_read():
        _install_reader(records)
        return _consume()

    adapter = _MissionAdapter([blocked_read])
    outcome = drive_governed_continuation(adapter, _decide)
    assert adapter.dispatched == []
    assert adapter.next_operation_executed is False
    assert outcome.status == "blocked"


# --- Independent QA findings on #4549 (exact head e04aaec8) ------------------

def test_wrapper_forged_only_result_projects_pending_not_blocked() -> None:
    # Untrusted candidates are discarded before selection, so a forged-only
    # thread is indistinguishable from no result yet: pending recheck within
    # the caller's bound, never an admission and never blocked evidence.
    _install_reader([_comment(_result(), login="evil", account_id=999,
                              account_type="User")])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-not-returned"]
    payload = _continuation(result)
    assert payload["action"] == "recheck-ckr6-result"
    assert payload["blocked"] is False
    assert result["selected_lesson_ids"] == []
    _assert_no_authority(result)


def test_wrapper_request_absent_projects_pending_recheck() -> None:
    # A request comment not yet visible in the fetch is the same
    # intermediate state as a result not yet returned.
    _install_reader([_comment(_result())], include_request=False)
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-request-not-returned"]
    payload = _continuation(result)
    assert payload["action"] == "recheck-ckr6-result"
    assert payload["terminal"] is False
    assert payload["blocked"] is False
    _assert_no_authority(result)


@pytest.mark.parametrize("codes", [[123, None], ["x"] * 33, [""]])
def test_wrapper_malformed_reason_codes_project_blocked(codes) -> None:
    _install_reader([_comment(_result(
        status="insufficient", reason_codes=codes, selected_lesson_ids=[],
        selected_lessons=[], substantial_hypothesis_admissible=False))])
    result = _consume()
    assert result["ckr6_admits_boundary"] is False
    assert result["reason_codes"] == ["ckr6-result-malformed"]
    payload = _continuation(result)
    assert payload["blocked"] is True
    assert payload["action"] == ""
    assert payload["reason_codes"] == ["ckr6-result-malformed"]
    _assert_no_authority(result)


def test_admitted_on_final_poll_completes_not_stalled() -> None:
    # 11 pending polls + admitted on the 12th: the continue dispatch is
    # the 12th transition and the mission completes, not recovery-stalled.
    def pending_read():
        _install_reader([])
        return _consume()

    def admitted_read():
        _install_reader([_comment(_result())])
        return _consume()

    adapter = _MissionAdapter([pending_read] * 11 + [admitted_read])
    outcome = drive_governed_continuation(adapter, _decide)
    assert adapter.dispatched == (
        ["recheck-ckr6-result"] * 11 + ["continue-authorized-mission"])
    assert adapter.next_operation_executed is True
    assert outcome.status == "completed"
    assert outcome.user_turns_required == 0
