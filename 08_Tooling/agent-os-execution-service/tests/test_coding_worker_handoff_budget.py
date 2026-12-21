"""Phase 4: exact bytes and prelaunch refusal; no provider execution."""
import hashlib
import json

import pytest

from agent_os_execution_service.coding_worker_handoff_budget import (
    measure_native_argv, verify_guided_native_handoff,
)
from workflow_scheduler.execution.posix_process_adapter import (
    MAX_ARGUMENT_BYTES, MAX_COMMAND_BYTES,
)


def argv(advisory="<<<ADVISORY-LESSON id=LL-1>>>"):
    packet = json.dumps(
        {"advisory_context": advisory, "implementation_packet": {"task": "safe"}},
        sort_keys=True, separators=(",", ":"),
    )
    return ("/usr/local/bin/claude", "-p",
            "Agent OS bounded implementation task.\nimplementation_packet=" + packet,
            "--output-format", "json")


def test_exact_guidance_receipt_is_prelaunch_only():
    context = "<<<ADVISORY-LESSON id=LL-1>>>"
    arguments = argv(context)
    evidence = verify_guided_native_handoff(
        arguments, verified_advisory_context=context)
    assert evidence.prompt_sha256 == hashlib.sha256(
        arguments[2].encode("utf-8")).hexdigest()
    assert evidence.advisory_context_sha256 == hashlib.sha256(
        context.encode("utf-8")).hexdigest()
    assert evidence.argv_count == len(arguments)
    assert evidence.max_argument_utf8_bytes == max(
        len(a.encode("utf-8")) for a in arguments)
    assert evidence.total_argument_utf8_bytes == sum(
        len(a.encode("utf-8")) for a in arguments)
    assert evidence.provider_received is False
    assert evidence.execution_authorized is False


@pytest.mark.parametrize("context", [
    "different", "<<<ADVISORY-LESSON id=LL-1>>> ", "",
])
def test_mismatched_or_empty_context_is_refused(context):
    with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
        verify_guided_native_handoff(argv(), verified_advisory_context=context)


@pytest.mark.parametrize("bad", [
    (), [], ("claude",), ("claude", "--not-prompt", "x"),
    ("claude", "-p", ""), ("claude", "-p", "x\x00y"),
    ("claude", "-p", "\ud800"),
    ("claude", "-p", "x" * (MAX_ARGUMENT_BYTES + 1)),
    ("claude", "-p", "ok") + tuple("x" for _ in range(65)),
])
def test_invalid_native_arguments_fail_before_process(bad):
    with pytest.raises(ValueError):
        measure_native_argv(bad)


def test_utf8_multibyte_size_not_character_count():
    with pytest.raises(ValueError, match="bounded POSIX argv limits"):
        measure_native_argv(("claude", "-p", "é" * 2049))


def test_aggregate_budget_is_enforced():
    arguments = ("claude", "-p", "valid") + ("x" * 4096,) * 16
    with pytest.raises(ValueError, match="bounded POSIX argv limits"):
        measure_native_argv(arguments)


def test_json_lookalike_cannot_satisfy_exact_carriage():
    context = "selected verified guidance"
    prompt = (
        "Agent OS\nimplementation_packet="
        + json.dumps({"advisory_context": "untrusted replacement",
                      "other": context})
    )
    with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
        verify_guided_native_handoff(
            ("claude", "-p", prompt), verified_advisory_context=context)


def test_non_json_and_missing_marker_fail_closed():
    for prompt in ("Agent OS", "implementation_packet={invalid",
                   'implementation_packet={"other":"x"}'):
        with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
            verify_guided_native_handoff(
                ("claude", "-p", prompt),
                verified_advisory_context="verified",
            )
