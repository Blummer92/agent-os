"""Round-3 QA regression tests for the §13 Claude adapter result contract.

Real coder output was refused 35/35 because the provider contract never listed
the required 27 fields and the parser accepted bare JSON only. These tests pin
both sides: the contract text names every required field with its type and a
defaults (parity with the contract dataclass), and the parser tolerates
exactly one fenced block while still refusing missing/extra/wrong-typed fields
by name.
"""

from __future__ import annotations

import json
from dataclasses import fields as dataclass_fields

import pytest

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
)

BASE_SHA = "a" * 40
INVOCATION_ID = "claude-code-invocation:" + "b" * 64


def _request() -> CodingWorkerRequest:
    return CodingWorkerRequest(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        task_id="issue-2319",
        repository="Blummer92/agent-os",
        issue_or_handoff_identity="issue:2319",
        base_sha=BASE_SHA,
        workspace_identity="workspace:issue-2319",
        operation=CodingWorkerOperation.IMPLEMENT,
        implementation_packet_source_identity="packet:source:2319",
        executor_handoff_id="executor-handoff:2319",
        allowed_paths=("08_Tooling/agent-os-execution-service",),
        forbidden_paths=(".github", "00_Governance"),
    )


def _coder_payload(request: CodingWorkerRequest) -> dict[str, object]:
    """Hand-written payload shaped like real coder output (result_id left "")."""

    return {
        "schema_version": "1.0",
        "request_id": request.request_id,
        "task_id": "issue-2319",
        "repository": "Blummer92/agent-os",
        "base_sha": BASE_SHA,
        "workspace_identity": "workspace:issue-2319",
        "status": "completed",
        "summary": "Added the bounded adapter change.",
        "files_inspected": [
            "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/coding_worker_contract.py"
        ],
        "files_changed": [
            "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/example.py"
        ],
        "commands_run": [],
        "tests_run": [],
        "test_result_ids": [],
        "diagnostic_ids": [],
        "assumption_ids": [],
        "unresolved_question_ids": [],
        "scope_violation_paths": [],
        "blocked_reason_or_none": None,
        "patch_identity_or_none": None,
        "result_sha_or_none": None,
        "result_id": "",
        "execution_authorized": False,
        "validation_authorized": False,
        "ready_for_review_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "external_writes_authorized": False,
    }


def _stdout(result_text: str) -> bytes:
    return json.dumps({"result": result_text, "is_error": False}).encode("utf-8")


def _normalize(request: CodingWorkerRequest, result_text: str) -> CodingWorkerResult:
    return normalize_claude_coding_worker_result(
        request=request,
        invocation_id=INVOCATION_ID,
        exit_code=0,
        stdout=_stdout(result_text),
        stderr=b"",
        timed_out=False,
    )


def _provider_contract(request: CodingWorkerRequest) -> tuple[str, dict[str, object]]:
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
    prompt = invocation.native_invocation.argv[2]
    packet = json.loads(prompt.split("implementation_packet=", 1)[1])
    return prompt, packet["provider_response_contract"]


def test_provider_contract_lists_exactly_the_required_result_fields() -> None:
    request = _request()
    prompt, contract = _provider_contract(request)

    required_names = {item.name for item in dataclass_fields(CodingWorkerResult)}
    assert len(required_names) == 27
    assert contract["required_field_count"] == 27
    assert set(contract["required_fields"]) == required_names
    for name in required_names:
        assert name in prompt
        assert contract["required_fields"][name]  # every field carries a type

    output_rule = contract["output_rule"]
    assert "bare JSON object" in output_rule
    assert "no prose" in output_rule
    assert "no markdown code fence" in output_rule
    assert "no extra keys" in output_rule
    for status in CodingWorkerStatus:
        assert status.value in contract["required_fields"]["status"]


def test_provider_contract_states_safe_defaults_for_every_field_kind() -> None:
    request = _request()
    prompt, contract = _provider_contract(request)
    types = contract["required_fields"]

    # Bound identity fields are copied from coding_worker_request in the packet.
    assert request.request_id in prompt
    for name in ("request_id", "task_id", "repository", "base_sha", "workspace_identity"):
        assert types[name] == "string, copy exactly", name
    assert types["result_id"].startswith('string, exactly ""')  # server-computed
    for name in (
        "test_result_ids",
        "diagnostic_ids",
        "assumption_ids",
        "unresolved_question_ids",
    ):
        assert types[name].endswith("[] if none"), name
    for name in ("commands_run", "tests_run"):
        assert types[name].endswith("must be []"), name
    for name in ("blocked_reason_or_none", "patch_identity_or_none", "result_sha_or_none"):
        assert "or null" in types[name], name
    for name in (
        "execution_authorized",
        "validation_authorized",
        "ready_for_review_authorized",
        "merge_authorized",
        "closure_authorized",
        "external_writes_authorized",
    ):
        assert types[name] == "boolean, exactly false", name


def test_prompt_stays_inside_the_bounded_posix_argv_argument_limit() -> None:
    # The scheduler host refuses any argv argument over 4096 bytes; the result
    # contract rides in the prompt argument with the packet and advisory
    # lessons, so its size is a launch-blocking budget, not free prose.
    prompt, _contract = _provider_contract(_request())
    assert len(prompt.encode("utf-8")) <= 4096


def test_prose_plus_single_json_fence_with_all_fields_parses() -> None:
    request = _request()
    payload = _coder_payload(request)
    result_text = (
        "Implemented the bounded change and inspected the contract module.\n\n"
        "```json\n" + json.dumps(payload, indent=2) + "\n```\n\n"
        "Let me know if you want anything else."
    )

    result = _normalize(request, result_text)

    assert result.status is CodingWorkerStatus.COMPLETED
    assert result.files_changed == tuple(payload["files_changed"])
    assert result.result_id.startswith("coding-worker-result:")
    assert result.validation_authorized is False
    assert result.ready_for_review_authorized is False


def test_bare_json_and_unlabelled_fence_still_parse() -> None:
    request = _request()
    payload = _coder_payload(request)

    bare = _normalize(request, json.dumps(payload))
    fenced = _normalize(request, "```\n" + json.dumps(payload) + "\n```")

    assert bare == fenced


def test_missing_fields_are_refused_by_name() -> None:
    request = _request()
    payload = _coder_payload(request)
    for name in ("result_id", "diagnostic_ids", "validation_authorized"):
        del payload[name]
    result_text = "Done.\n\n```json\n" + json.dumps(payload) + "\n```"

    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        _normalize(request, result_text)

    message = str(excinfo.value)
    assert "missing required fields" in message
    for name in ("result_id", "diagnostic_ids", "validation_authorized"):
        assert name in message


def test_extra_keys_are_refused_by_name() -> None:
    request = _request()
    payload = _coder_payload(request)
    payload["notes"] = "also refactored a helper"
    payload["confidence"] = 0.9

    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        _normalize(request, json.dumps(payload))

    message = str(excinfo.value)
    assert "unknown fields" in message
    assert "confidence" in message
    assert "notes" in message


def test_wrong_types_are_refused_by_name() -> None:
    request = _request()
    payload = _coder_payload(request)
    payload["files_changed"] = "example.py"  # string, not an array
    payload["validation_authorized"] = "false"  # string, not boolean false
    payload["blocked_reason_or_none"] = 7

    with pytest.raises(ClaudeCodingWorkerAdapterError) as excinfo:
        _normalize(request, json.dumps(payload))

    message = str(excinfo.value)
    assert "files_changed must be an array of strings" in message
    assert "validation_authorized must be boolean false" in message
    assert "blocked_reason_or_none must be a string or null" in message


def test_multiple_fences_are_refused_as_ambiguous() -> None:
    request = _request()
    payload = json.dumps(_coder_payload(request))
    result_text = f"First attempt:\n```json\n{payload}\n```\nCorrected:\n```json\n{payload}\n```"

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="ambiguous provider result: 2 fenced"):
        _normalize(request, result_text)


def test_second_result_object_outside_fence_is_refused_as_ambiguous() -> None:
    request = _request()
    payload = json.dumps(_coder_payload(request))
    result_text = f"{payload}\n\n```json\n{payload}\n```"

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="second result object"):
        _normalize(request, result_text)


def test_non_json_and_unterminated_fences_are_refused_by_name() -> None:
    request = _request()
    payload = json.dumps(_coder_payload(request))

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="is not json"):
        _normalize(request, f"```python\n{payload}\n```")
    with pytest.raises(ClaudeCodingWorkerAdapterError, match="unterminated markdown fence"):
        _normalize(request, f"```json\n{payload}")


def test_prose_without_json_is_refused_with_the_bare_json_rule() -> None:
    request = _request()

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="bare JSON object"):
        _normalize(request, "All done, the change is in place.")


def test_invalid_status_inside_fence_is_refused_by_name() -> None:
    request = _request()
    payload = _coder_payload(request)
    payload["status"] = "done"
    result_text = "```json\n" + json.dumps(payload) + "\n```"

    with pytest.raises(ClaudeCodingWorkerAdapterError, match="CodingWorkerStatus"):
        _normalize(request, result_text)
