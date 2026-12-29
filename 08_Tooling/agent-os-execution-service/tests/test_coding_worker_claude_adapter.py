from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent_os_execution_service import coding_worker_claude_adapter as adapter
from agent_os_execution_service.coding_worker_claude_adapter import (
    ClaudeCodingWorkerAdapterError,
    build_claude_coding_worker_invocation,
    normalize_claude_coding_worker_result,
)
from agent_os_execution_service.coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION,
    CodingWorkerOperation,
    CodingWorkerRequest,
    CodingWorkerResult,
    CodingWorkerStatus,
    coding_worker_result_id,
)

BASE_SHA = "a" * 40
REQUEST_IDENTITY = "packet:source:2319"
INVOCATION_ID = "claude-code-invocation:" + "b" * 64


def _request(*, operation: CodingWorkerOperation = CodingWorkerOperation.IMPLEMENT) -> CodingWorkerRequest:
    return CodingWorkerRequest(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        task_id="issue-2319",
        repository="Blummer92/agent-os",
        issue_or_handoff_identity="issue:2319",
        base_sha=BASE_SHA,
        workspace_identity="workspace:issue-2319",
        operation=operation,
        implementation_packet_source_identity=REQUEST_IDENTITY,
        executor_handoff_id="executor-handoff:2319",
        allowed_paths=("08_Tooling/agent-os-execution-service",),
        forbidden_paths=(".github", "00_Governance"),
    )


def _result(
    request: CodingWorkerRequest,
    *,
    status: CodingWorkerStatus = CodingWorkerStatus.COMPLETED,
    files_inspected: tuple[str, ...] = (
        "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/coding_worker_contract.py",
    ),
    files_changed: tuple[str, ...] = (
        "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/example.py",
    ),
    commands_run: tuple[str, ...] = (),
    tests_run: tuple[str, ...] = (),
) -> CodingWorkerResult:
    return CodingWorkerResult(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        request_id=request.request_id,
        task_id=request.task_id,
        repository=request.repository,
        base_sha=request.base_sha,
        workspace_identity=request.workspace_identity,
        status=status,
        summary="bounded provider result",
        files_inspected=files_inspected,
        files_changed=files_changed,
        commands_run=commands_run,
        tests_run=tests_run,
        test_result_ids=(),
        diagnostic_ids=(),
        assumption_ids=(),
        unresolved_question_ids=(),
        scope_violation_paths=(),
        blocked_reason_or_none=None,
        patch_identity_or_none="patch:2319",
        result_sha_or_none="c" * 40,
    )


def _stdout(result: CodingWorkerResult, *, is_error: bool = False) -> bytes:
    return json.dumps(
        {"result": json.dumps(result.to_dict(), sort_keys=True), "is_error": is_error}
    ).encode("utf-8")


def test_build_translates_canonical_request_into_existing_claude_invocation() -> None:
    request = _request()
    invocation = build_claude_coding_worker_invocation(
        request=request,
        implementation_packet={"objective": "add one bounded adapter"},
        packet_source_fingerprint="1" * 64,
        source_identity_fingerprint="2" * 64,
        executable_path="/usr/local/bin/claude",
        observed_version="2.1.233",
        authenticated=True,
        working_directory="/workspace/agent-os",
        max_turns=8,
    )

    assert invocation.request_id == request.request_id
    assert invocation.provider == "claude-code"
    assert invocation.native_invocation.argv[0] == "/usr/local/bin/claude"
    assert invocation.native_invocation.argv[1] == "-p"
    prompt = invocation.native_invocation.prompt
    assert request.request_id in prompt
    assert '"operation":"implement"' in prompt
    assert '"validation_authorized":"boolean, exactly false"' in prompt
    assert "exactly one bare JSON object" in prompt
    assert invocation.native_invocation.provider_execution_authorized is False


def test_test_operation_fails_closed_because_existing_claude_adapter_disables_bash() -> None:
    with pytest.raises(ClaudeCodingWorkerAdapterError, match="cannot satisfy the test operation"):
        build_claude_coding_worker_invocation(
            request=_request(operation=CodingWorkerOperation.TEST),
            implementation_packet={"objective": "run tests"},
            packet_source_fingerprint="1" * 64,
            source_identity_fingerprint="2" * 64,
            executable_path="/usr/local/bin/claude",
            observed_version="2.1.233",
            authenticated=True,
            working_directory="/workspace/agent-os",
        )


def test_successful_provider_result_reconstructs_canonical_worker_result() -> None:
    request = _request()
    expected = _result(request)

    result = normalize_claude_coding_worker_result(
        request=request,
        invocation_id=INVOCATION_ID,
        exit_code=0,
        stdout=_stdout(expected),
        stderr=b"",
        timed_out=False,
    )

    assert result == expected
    assert result.execution_authorized is False
    assert result.validation_authorized is False
    assert result.merge_authorized is False


def test_nonzero_provider_exit_maps_to_execution_failure_without_provider_prose() -> None:
    request = _request()

    result = normalize_claude_coding_worker_result(
        request=request,
        invocation_id=INVOCATION_ID,
        exit_code=2,
        stdout=b"",
        stderr=b"provider failed",
        timed_out=False,
    )

    assert result.status is CodingWorkerStatus.EXECUTION_FAILURE
    assert result.files_changed == ()
    assert result.commands_run == ()
    assert len(result.diagnostic_ids) == 1
    assert "nonzero-exit" in result.summary


def test_provider_binding_mismatch_is_rejected() -> None:
    request = _request()
    payload = _result(request).to_dict()
    payload["repository"] = "other/repo"
    payload["result_id"] = ""
    forged = CodingWorkerResult.from_dict(payload)

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="repository does not match"):
        normalize_claude_coding_worker_result(
            request=request,
            invocation_id=INVOCATION_ID,
            exit_code=0,
            stdout=_stdout(forged),
            stderr=b"",
            timed_out=False,
        )


def test_out_of_scope_provider_paths_are_preserved_as_scope_violation() -> None:
    request = _request()
    provider_result = _result(
        request,
        files_inspected=("08_Tooling/agent-os-execution-service/README.md",),
        files_changed=("00_Governance/write-authorization-policy.md",),
    )

    result = normalize_claude_coding_worker_result(
        request=request,
        invocation_id=INVOCATION_ID,
        exit_code=0,
        stdout=_stdout(provider_result),
        stderr=b"",
        timed_out=False,
    )

    assert result.status is CodingWorkerStatus.SCOPE_VIOLATION
    assert result.scope_violation_paths == ("00_Governance/write-authorization-policy.md",)
    assert result.files_changed == provider_result.files_changed
    assert result.merge_authorized is False


def test_provider_cannot_claim_shell_commands_or_tests_on_bounded_claude_route() -> None:
    request = _request()
    provider_result = _result(
        request,
        commands_run=("pytest -q",),
        tests_run=("pytest -q",),
    )

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="disables Bash"):
        normalize_claude_coding_worker_result(
            request=request,
            invocation_id=INVOCATION_ID,
            exit_code=0,
            stdout=_stdout(provider_result),
            stderr=b"",
            timed_out=False,
        )


def test_malformed_semantic_result_fails_closed_after_native_success() -> None:
    request = _request()
    stdout = json.dumps({"result": "not-json", "is_error": False}).encode("utf-8")

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="not canonical CodingWorkerResult JSON"):
        normalize_claude_coding_worker_result(
            request=request,
            invocation_id=INVOCATION_ID,
            exit_code=0,
            stdout=stdout,
            stderr=b"",
            timed_out=False,
        )


# --- PR4394 mutmut survivors: exact tuples / exact error messages ---

def test_scope_violations_exact_tuples() -> None:
    # A valid CodingWorkerRequest forbids allowed/forbidden overlap, so
    # the allowed-and-forbidden legs are pinned with a duck-typed
    # request: the function itself must still report such paths.
    request = SimpleNamespace(
        allowed_paths=("src",), forbidden_paths=("src/secret",))
    actual = adapter._scope_violations(request, (
        "src/ok.py",          # allowed, not forbidden: excluded
        "src/secret/x.py",    # allowed and under a forbidden root
        "src/secret",         # allowed and exactly the forbidden root
        "other.py",           # neither allowed nor forbidden
        "src",                # allowed, but an ancestor of a forbidden root
    ))
    assert actual == ("src/secret/x.py", "src/secret", "other.py", "src")

    # Duplicates collapse, order is first-seen, empty stays empty.
    assert adapter._scope_violations(
        request, ("other.py", "other.py", "src/ok.py")) == ("other.py",)
    assert adapter._scope_violations(request, ()) == ()
    assert adapter._scope_violations(request, ("src/ok.py",)) == ()


@pytest.mark.parametrize("stdout", [
    b"not json", b"\xff\xfe", b"",
    b'{"result": "\xc3\x28"}',  # invalid UTF-8 sequence inside the JSON
    '{"result": "x"}'.encode("utf-16"),  # strict UTF-8, never UTF-16
])
def test_extract_provider_result_invalid_json_exact_message(stdout) -> None:
    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        adapter._extract_provider_result(stdout)
    assert str(excinfo.value) == "Claude Code stdout is not valid JSON"


@pytest.mark.parametrize("stdout", [
    b'{"result": 123}',     # dict envelope, non-string result
    b'{"result": null}',
    b'{"x": 1}',            # dict envelope, result missing
    b"[]",                  # non-dict envelope
    b'"hi"',
    b"7",
])
def test_extract_provider_result_missing_result_exact_message(stdout) -> None:
    # Either leg alone (non-dict envelope OR non-string result) refuses.
    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        adapter._extract_provider_result(stdout)
    assert str(excinfo.value) == "Claude Code output is missing the result string"


def test_extract_provider_result_semantic_error_truncated_at_exactly_300() -> None:
    request = _request()
    payload = _result(request).to_dict()
    payload["status"] = "x" * 400
    payload["result_id"] = ""
    stdout = json.dumps({"result": json.dumps(payload)}).encode("utf-8")

    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        adapter._extract_provider_result(stdout)

    # The from_dict error is "'xxx...x' is not a valid CodingWorkerStatus";
    # exactly its first 300 characters ride in the adapter message, so
    # the message ends with the opening quote plus 299 x's and nothing else.
    expected = (
        "Claude Code result does not satisfy CodingWorkerResult: '"
        + "x" * 299
    )
    assert str(excinfo.value) == expected
    assert len(str(excinfo.value)) == 356


# --- PR4394 mutmut kill3: exact refusals, identities, and result dicts ---
# Survivors were exact-message mutations (None / XX..XX / case), or->and
# guard legs, identity values replaced by None, and unpinned summaries.
# Every assertion below pins the exact full value, one item per line.

def test_provider_payload_exact_refusal_messages() -> None:
    request = _request()
    cases = [
        # 1-2. Request must be the exact type, not a duck-typed stand-in.
        (
            lambda: adapter._provider_payload(None, {"objective": "x"}),
            "request must be an exact CodingWorkerRequest",
        ),
        (
            lambda: adapter._provider_payload(
                SimpleNamespace(operation=CodingWorkerOperation.IMPLEMENT),
                {"objective": "x"},
            ),
            "request must be an exact CodingWorkerRequest",
        ),
        # 3. The test operation refuses with this exact full message.
        (
            lambda: adapter._provider_payload(
                _request(operation=CodingWorkerOperation.TEST),
                {"objective": "run tests"},
            ),
            "Claude Code adapter cannot satisfy the test operation "
            "because #722 disables Bash; capability routing must "
            "select another surface",
        ),
        # 4. A truthy non-mapping packet refuses (first `or` leg alone).
        (
            lambda: adapter._provider_payload(request, "packet"),
            "implementation_packet must be a non-empty mapping",
        ),
        (
            lambda: adapter._provider_payload(request, ["objective"]),
            "implementation_packet must be a non-empty mapping",
        ),
        # 5. An empty mapping refuses (second `or` leg alone).
        (
            lambda: adapter._provider_payload(request, {}),
            "implementation_packet must be a non-empty mapping",
        ),
        (
            lambda: adapter._provider_payload(request, None),
            "implementation_packet must be a non-empty mapping",
        ),
        # 6. Non-string advisory context refuses (first `or` leg alone).
        (
            lambda: adapter._provider_payload(
                request, {"objective": "x"}, advisory_context=123),
            "advisory_context must be a non-empty string when supplied",
        ),
        (
            lambda: adapter._provider_payload(
                request, {"objective": "x"}, advisory_context=b"lesson"),
            "advisory_context must be a non-empty string when supplied",
        ),
        # 7. A str subclass is not an exact str, even when non-blank.
        (
            lambda: adapter._provider_payload(
                request,
                {"objective": "x"},
                advisory_context=type("AdvisoryText", (str,), {})(" lesson "),
            ),
            "advisory_context must be a non-empty string when supplied",
        ),
        # 8. A blank exact string refuses (second `or` leg alone).
        (
            lambda: adapter._provider_payload(
                request, {"objective": "x"}, advisory_context="   "),
            "advisory_context must be a non-empty string when supplied",
        ),
        (
            lambda: adapter._provider_payload(
                request, {"objective": "x"}, advisory_context=""),
            "advisory_context must be a non-empty string when supplied",
        ),
    ]
    for step, (call, expected_message) in enumerate(cases, start=1):
        with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
            call()
        actual_message = str(excinfo.value)
        assert actual_message == expected_message, (
            f"step {step}: expected {expected_message!r}, "
            f"got {actual_message!r}"
        )


def test_provider_payload_exact_shape_with_and_without_advisory() -> None:
    request = _request()
    packet = {"objective": "add one bounded adapter"}

    # 1. Without advisory context there is no advisory_context key.
    actual = adapter._provider_payload(request, packet)
    assert list(actual) == [
        "implementation_packet",
        "coding_worker_request",
        "provider_response_contract",
    ]
    assert actual["implementation_packet"] == packet
    assert actual["implementation_packet"] is not packet
    assert actual["coding_worker_request"] == request.to_dict()

    # 2. With advisory context it rides verbatim under its own key.
    actual = adapter._provider_payload(
        request, packet, advisory_context="Pin the seed first.")
    assert list(actual) == [
        "implementation_packet",
        "coding_worker_request",
        "provider_response_contract",
        "advisory_context",
    ]
    assert actual["advisory_context"] == "Pin the seed first."


def test_build_invocation_default_max_turns_and_exact_identity() -> None:
    request = _request()

    # 1. max_turns omitted: the adapter default is exactly 16.
    invocation = build_claude_coding_worker_invocation(
        request=request,
        implementation_packet={"objective": "add one bounded adapter"},
        packet_source_fingerprint="1" * 64,
        source_identity_fingerprint="2" * 64,
        executable_path="/usr/local/bin/claude",
        observed_version="2.1.233",
        authenticated=True,
        working_directory="/workspace/agent-os",
    )

    # 2. The binding identity is exact, never None.
    assert invocation.schema_version == "1.0"
    assert invocation.provider == "claude-code"
    assert invocation.request_id == request.request_id
    assert invocation.native_invocation.max_turns == 16
    argv = invocation.native_invocation.argv
    assert argv[argv.index("--max-turns") + 1] == "16"


def test_normalize_exact_request_type_refusal() -> None:
    for bad_request in (None, SimpleNamespace(task_id="issue-2319")):
        with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
            normalize_claude_coding_worker_result(
                request=bad_request,
                invocation_id=INVOCATION_ID,
                exit_code=0,
                stdout=b"{}",
                stderr=b"",
                timed_out=False,
            )
        assert str(excinfo.value) == (
            "request must be an exact CodingWorkerRequest")


def test_normalize_wrapped_native_error_exact_message_and_cause() -> None:
    request = _request()
    cases = [
        (
            {"invocation_id": "bogus", "stdout": b"{}"},
            "invocation_id is not a Claude Code invocation identity",
        ),
        (
            {"invocation_id": INVOCATION_ID, "stdout": "text"},
            "stdout and stderr must be exact bytes",
        ),
    ]
    for overrides, expected_message in cases:
        with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
            normalize_claude_coding_worker_result(
                request=request,
                exit_code=0,
                stderr=b"",
                timed_out=False,
                **overrides,
            )
        # The native message rides verbatim, chained to its cause.
        assert str(excinfo.value) == expected_message
        assert type(excinfo.value.__cause__).__name__ == (
            "ClaudeCodeAdapterError")


def _expected_failure_dict(
    request: CodingWorkerRequest,
    *,
    summary: str,
    diagnostic_id: str,
    result_id: str,
) -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "request_id": request.request_id,
        "task_id": "issue-2319",
        "repository": "Blummer92/agent-os",
        "base_sha": BASE_SHA,
        "workspace_identity": "workspace:issue-2319",
        "status": "execution-failure",
        "summary": summary,
        "files_inspected": [],
        "files_changed": [],
        "commands_run": [],
        "tests_run": [],
        "test_result_ids": [],
        "diagnostic_ids": [diagnostic_id],
        "assumption_ids": [],
        "unresolved_question_ids": [],
        "scope_violation_paths": [],
        "blocked_reason_or_none": None,
        "patch_identity_or_none": None,
        "result_sha_or_none": None,
        "result_id": result_id,
        "execution_authorized": False,
        "validation_authorized": False,
        "ready_for_review_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "external_writes_authorized": False,
    }


def test_nonzero_exit_failure_result_exact_full_dict() -> None:
    request = _request()
    result = normalize_claude_coding_worker_result(
        request=request,
        invocation_id=INVOCATION_ID,
        exit_code=2,
        stdout=b"",
        stderr=b"provider failed",
        timed_out=False,
    )
    # Exact dict: pins the summary text and the diagnostic id, which is
    # hashed from the real invocation_id (never None).
    expected = _expected_failure_dict(
        request,
        summary=(
            "Claude Code execution did not produce canonical worker "
            "evidence: nonzero-exit"
        ),
        diagnostic_id=(
            "claude-code-diagnostic:"
            "6039f3d0016cbfef8323494e30a660886d320700c80448c450cbf84e8f2654be"
        ),
        result_id=(
            "coding-worker-result:"
            "c03f7014d949eebd584d62fa08c3a317bdf1bd9e2e03799d7e146f44692bf547"
        ),
    )
    assert result.to_dict() == expected


def test_timed_out_overrides_valid_stdout_exact_failure() -> None:
    request = _request()
    # timed_out=True wins even over exit 0 with a valid provider result;
    # dropping it to None would return the provider result instead.
    result = normalize_claude_coding_worker_result(
        request=request,
        invocation_id=INVOCATION_ID,
        exit_code=0,
        stdout=_stdout(_result(request)),
        stderr=b"",
        timed_out=True,
    )
    assert result.status is CodingWorkerStatus.EXECUTION_FAILURE
    assert result.summary == (
        "Claude Code execution did not produce canonical worker "
        "evidence: timed-out"
    )
    assert result.diagnostic_ids == (
        "claude-code-diagnostic:"
        "b5e46e28ab9de638298cad7818c1a17d77d8a341527a4cad3fe6c55900eb90e6",
    )
    assert result.files_changed == ()
    assert result.patch_identity_or_none is None
    assert result.result_sha_or_none is None


@pytest.mark.parametrize("field,forged_value", [
    ("request_id", "coding-worker-request:" + "e" * 64),
    ("task_id", "issue-9999"),
    ("repository", "other/repo"),
    ("base_sha", "d" * 40),
    ("workspace_identity", "workspace:other"),
])
def test_binding_mismatch_exact_message_per_field(field, forged_value) -> None:
    request = _request()
    payload = _result(request).to_dict()
    payload[field] = forged_value
    payload["result_id"] = ""
    stdout = json.dumps(
        {"result": json.dumps(payload), "is_error": False}).encode("utf-8")

    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        normalize_claude_coding_worker_result(
            request=request,
            invocation_id=INVOCATION_ID,
            exit_code=0,
            stdout=stdout,
            stderr=b"",
            timed_out=False,
        )
    assert str(excinfo.value) == (
        f"provider result {field} does not match request")


@pytest.mark.parametrize("commands_run,tests_run", [
    (("pytest -q",), ()),
    ((), ("pytest -q",)),
    (("pytest -q",), ("pytest -q",)),
])
def test_commands_or_tests_claim_exact_refusal(commands_run, tests_run) -> None:
    # Either claim alone refuses (pins `or`, not `and`), exact message.
    request = _request()
    provider_result = _result(
        request, commands_run=commands_run, tests_run=tests_run)
    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        normalize_claude_coding_worker_result(
            request=request,
            invocation_id=INVOCATION_ID,
            exit_code=0,
            stdout=_stdout(provider_result),
            stderr=b"",
            timed_out=False,
        )
    assert str(excinfo.value) == (
        "provider claimed command/test execution although the "
        "bounded Claude adapter disables Bash")


def test_scope_violation_result_exact_full_dict() -> None:
    request = _request()
    provider_result = _result(
        request,
        files_inspected=("08_Tooling/agent-os-execution-service/README.md",),
        files_changed=("00_Governance/write-authorization-policy.md",),
    )
    result = normalize_claude_coding_worker_result(
        request=request,
        invocation_id=INVOCATION_ID,
        exit_code=0,
        stdout=_stdout(provider_result),
        stderr=b"",
        timed_out=False,
    )
    # Exact dict: pins the summary and that patch_identity / result_sha
    # are preserved from the provider result, never replaced by None.
    assert result.to_dict() == {
        "schema_version": "1.0",
        "request_id": request.request_id,
        "task_id": "issue-2319",
        "repository": "Blummer92/agent-os",
        "base_sha": BASE_SHA,
        "workspace_identity": "workspace:issue-2319",
        "status": "scope-violation",
        "summary": (
            "Claude Code reported repository paths outside the "
            "authorized worker scope"
        ),
        "files_inspected": [
            "08_Tooling/agent-os-execution-service/README.md"],
        "files_changed": ["00_Governance/write-authorization-policy.md"],
        "commands_run": [],
        "tests_run": [],
        "test_result_ids": [],
        "diagnostic_ids": [],
        "assumption_ids": [],
        "unresolved_question_ids": [],
        "scope_violation_paths": [
            "00_Governance/write-authorization-policy.md"],
        "blocked_reason_or_none": None,
        "patch_identity_or_none": "patch:2319",
        "result_sha_or_none": "c" * 40,
        "result_id": (
            "coding-worker-result:"
            "1f5e3066f1f1001589d06c980a2a4266bdb6e6b05f3c90f254776ee81e4f7d0e"
        ),
        "execution_authorized": False,
        "validation_authorized": False,
        "ready_for_review_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "external_writes_authorized": False,
    }


@pytest.mark.parametrize("outside,expected", [
    ("", False),
    ("no braces at all", False),
    ("{}", False),
    # A dict with none of the three result keys is not a result object
    # (pins `and` and `&`: either mutated to or/| makes this True).
    ('{"unrelated": 1}', False),
    ('{"STATUS": 1}', False),
    ('{"statusx": 1}', False),
    # Each single key alone suffices, so mutating any one key string
    # (None / XX..XX / UPPER) flips its row to False.
    ('{"schema_version": "1.0"}', True),
    ('{"request_id": "x"}', True),
    ('{"status": null}', True),
    ('{"schema_version": 1, "x": 2}', True),
    # Scanning continues past non-matching and malformed objects.
    ('{"x": 2} {"status": 1}', True),
    ('{"status": 1} {"x": 2}', True),
    ('{bad} {"request_id": "x"}', True),
    ('{{"status": 1}}', True),
    ('{"outer": {"status": 1}}', True),
    ('[{"status": 1}]', True),
    ('prefix {"status": 1} suffix', True),
    ('{"status": 1} trailing {bad', True),
    # Malformed or unterminated objects never count and never raise.
    ("{not json", False),
    ('{"status": }', False),
    ('{"status": 1', False),
    ("{", False),
    ("}", False),
    ("[1, 2]", False),
    ('"hello"', False),
    ("true", False),
    ('123 {"x": 1}', False),
])
def test_outside_fence_has_result_object_exact_table(outside, expected) -> None:
    actual = adapter._outside_fence_has_result_object(outside)
    assert actual is expected, (
        f"outside={outside!r}: expected {expected!r}, got {actual!r}")


def test_a_refused_admission_is_one_blocked_attempt_that_changed_nothing() -> None:
    request = _request()
    result = adapter.refused_admission_result(
        request=request, invocation_id=INVOCATION_ID, reason="assessment-insufficient")
    assert (result.status, result.blocked_reason_or_none, result.summary) == (
        CodingWorkerStatus.BLOCKED, "ckr6-lesson-assessment-insufficient",
        "The worker's lesson assessment was not admitted, so it could not edit")
    assert (result.request_id, result.task_id, result.repository, result.base_sha, result.workspace_identity) == (
        request.request_id, request.task_id, request.repository, request.base_sha, request.workspace_identity)
    assert result.files_changed == () and result.patch_identity_or_none is None and result.result_sha_or_none is None
    # The provider process itself ended normally; only the admission was refused.
    assert result.diagnostic_ids == (
        adapter._diagnostic_id(INVOCATION_ID, adapter.ClaudeCodeTerminalStatus.SUCCEEDED),)
    assert result.result_id == coding_worker_result_id(result)
