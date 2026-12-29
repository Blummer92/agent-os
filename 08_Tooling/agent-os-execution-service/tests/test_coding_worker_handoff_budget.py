"""Phase 4: exact bytes and prelaunch refusal; no provider execution.

The arguments keep the POSIX runner's per-argument and whole-command bounds.
The prompt is standard input and has its own, larger bound.
"""
import hashlib
import json

import pytest

from agent_os_execution_service.coding_worker_handoff_budget import (
    measure_native_argv, verify_guided_native_handoff,
)
from workflow_scheduler.execution.posix_process_adapter import (
    MAX_ARGUMENT_BYTES, MAX_ARGV_ITEMS, MAX_COMMAND_BYTES, MAX_STDIN_BYTES,
)

ARGV = ("/usr/local/bin/claude", "-p", "--output-format", "json")
ARGV_REFUSED = "Claude invocation exceeds bounded POSIX argv limits"
PROMPT_MISSING = "Claude invocation missing native prompt"


def prompt(advisory="<<<ADVISORY-LESSON id=LL-1>>>"):
    packet = json.dumps(
        {"advisory_context": advisory, "implementation_packet": {"task": "safe"}},
        sort_keys=True, separators=(",", ":"),
    )
    return "Agent OS bounded implementation task.\nimplementation_packet=" + packet


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sizes(arguments):
    return [len(item.encode("utf-8")) for item in arguments]


def refusal(*call, **options):
    with pytest.raises(ValueError) as error:
        (verify_guided_native_handoff if options else measure_native_argv)(*call, **options)
    return str(error.value)


def test_exact_guidance_receipt_is_prelaunch_only():
    context = "<<<ADVISORY-LESSON id=LL-1>>>"
    evidence = verify_guided_native_handoff(
        ARGV, prompt(context), verified_advisory_context=context)
    assert evidence.prompt_sha256 == digest(prompt(context))
    assert evidence.prompt_utf8_bytes == len(prompt(context).encode("utf-8"))
    assert evidence.advisory_context_sha256 == digest(context)
    assert evidence.advisory_context_utf8_bytes == len(context)
    assert evidence.argv_count == len(ARGV)
    assert evidence.max_argument_utf8_bytes == max(sizes(ARGV))
    assert evidence.total_argument_utf8_bytes == sum(sizes(ARGV))
    assert evidence.provider_received is False
    assert evidence.execution_authorized is False


@pytest.mark.parametrize("context", [
    "different", "<<<ADVISORY-LESSON id=LL-1>>> ", "",
])
def test_mismatched_or_empty_context_is_refused(context):
    with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
        verify_guided_native_handoff(ARGV, prompt(), verified_advisory_context=context)


@pytest.mark.parametrize("bad", [
    ((), "ok"), (list(ARGV), "ok"), (("claude",), "ok"), (("claude", "--not-prompt"), "ok"),
    (("claude", "-p"), ""), (("claude", "-p"), "x\x00y"),
    (("claude", "-p"), "\ud800"),
    (("claude", "-p"), "x" * (MAX_STDIN_BYTES + 1)),
    (("claude", "-p") + ("x",) * 65, "ok"),
])
def test_invalid_native_arguments_fail_before_process(bad):
    with pytest.raises(ValueError):
        measure_native_argv(*bad)


def test_utf8_multibyte_size_not_character_count():
    assert refusal(("claude", "-p", "é" * 2049), "ok") == ARGV_REFUSED
    assert refusal(("claude", "-p"), "é" * (MAX_STDIN_BYTES // 2) + "x") == (
        "Claude prompt exceeds the bounded input: 262145 bytes, limit 262144")


def test_aggregate_budget_is_enforced():
    assert refusal(("claude", "-p") + ("x" * MAX_ARGUMENT_BYTES,) * 16, "ok") == ARGV_REFUSED


def test_json_lookalike_cannot_satisfy_exact_carriage():
    context = "selected verified guidance"
    lookalike = "Agent OS\nimplementation_packet=" + json.dumps(
        {"advisory_context": "untrusted replacement", "other": context})
    with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
        verify_guided_native_handoff(ARGV, lookalike, verified_advisory_context=context)


def test_non_json_and_missing_marker_fail_closed():
    for text in ("Agent OS", "implementation_packet={invalid",
                 'implementation_packet={"other":"x"}'):
        with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
            verify_guided_native_handoff(ARGV, text, verified_advisory_context="verified")


def test_native_argv_exact_limits_and_complete_accounting():
    arguments = ("/usr/local/bin/claude", "-p", "x" * MAX_ARGUMENT_BYTES)
    text = "é" * (MAX_STDIN_BYTES // 2)
    evidence = measure_native_argv(arguments, text)
    assert evidence.argv_count == 3
    assert evidence.max_argument_utf8_bytes == MAX_ARGUMENT_BYTES
    assert evidence.total_argument_utf8_bytes == sum(sizes(arguments))
    assert evidence.prompt_utf8_bytes == MAX_STDIN_BYTES
    assert evidence.prompt_sha256 == digest(text)
    assert evidence.advisory_context_sha256 is None
    assert evidence.advisory_context_utf8_bytes == 0
    assert evidence.provider_received is False
    assert evidence.execution_authorized is False
    for arguments in (
        ("claude", "-p", "x" * (MAX_ARGUMENT_BYTES + 1)),
        ("claude", "-p", "é" * 2049),
        ("claude", "-p") + ("x" * MAX_ARGUMENT_BYTES,) * 16,
        ("claude", "-p") + ("x",) * MAX_ARGV_ITEMS,
    ):
        assert refusal(arguments, "ok") == ARGV_REFUSED


@pytest.mark.parametrize("bad", [
    ("claude", "-p", 123),
    ("claude", "-p", False),
    ("claude", "-p", None),
    ("claude", "-p", "ok", ""),
    ("claude", "-p", "ok", "has\x00nul"),
    ("claude", "-p", "ok", "\ud800"),
])
def test_invalid_non_prompt_arguments_fail_closed(bad):
    assert refusal(bad, "ok") == ARGV_REFUSED


@pytest.mark.parametrize("bad", [None, False, 5, b"ok", "", "has\x00nul", "\ud800"])
def test_unusable_prompt_has_exact_reason(bad):
    assert refusal(("claude", "-p"), bad) == PROMPT_MISSING


def test_argv_identity_is_byte_sensitive_and_no_receipt_claim():
    one = measure_native_argv(ARGV, "é")
    two = measure_native_argv(ARGV, "e")
    assert one.prompt_sha256 != two.prompt_sha256
    assert one.prompt_utf8_bytes == two.prompt_utf8_bytes + 1 == 2
    assert one.total_argument_utf8_bytes == two.total_argument_utf8_bytes
    assert one.provider_received is False
    assert one.execution_authorized is False


def test_guided_handoff_exact_bound_packet_and_text_free_evidence():
    context = "<<<ADVISORY-LESSON id=LL-2>>>\nGuardrail: do not widen scope"
    result = verify_guided_native_handoff(
        ARGV, prompt(context), verified_advisory_context=context)
    assert result.argv_count == len(ARGV)
    assert result.max_argument_utf8_bytes == max(sizes(ARGV))
    assert result.total_argument_utf8_bytes == sum(sizes(ARGV))
    assert result.prompt_sha256 == digest(prompt(context))
    assert result.advisory_context_sha256 == digest(context)
    assert result.provider_received is False
    assert result.execution_authorized is False
    assert not hasattr(result, "guidance_text")
    assert "do not widen scope" not in repr(result)


def test_guided_handoff_rejects_wrong_packet_types_and_repeated_markers():
    context = "verified guidance"
    for serialized in (
        "[]", "null", '"verified guidance"', "42", "",
        '{"advisory_context":null}', '{"advisory_context":true}',
        '{"advisory_context":12}', '{"advisory_context":[]}',
        '{"advisory_context":"different"}',
    ):
        with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
            verify_guided_native_handoff(
                ARGV, "implementation_packet=" + serialized, verified_advisory_context=context)


def test_guided_handoff_exact_utf8_context_and_prompt_sha():
    context = "Guardrail: do not expose résumé text"
    result = verify_guided_native_handoff(
        ARGV, prompt(context), verified_advisory_context=context)
    assert result.advisory_context_sha256 == digest(context)
    assert result.advisory_context_utf8_bytes == len(context) + 2
    with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
        verify_guided_native_handoff(
            ARGV, prompt(context),
            verified_advisory_context="Guardrail: do not expose resume text")


def test_exact_native_error_contract_for_all_distinct_refusal_sites():
    for arguments in (
        (), ("claude", "-p") + ("a",) * 65,
        ("claude", "-p", None), ("claude", "-p", "\ud800"),
        ("claude", "-p", "x" * 4097),
        ("claude", "-p") + ("x" * 4096,) * 16,
    ):
        assert refusal(arguments, "ok") == ARGV_REFUSED
    for arguments in (("claude", "-p"), ("claude", "-p", "x")):
        assert measure_native_argv(arguments, "ok").argv_count == len(arguments)
    for arguments in (("claude", "--prompt"), ("claude", "-P")):
        assert refusal(arguments, "ok") == PROMPT_MISSING


def test_exact_full_command_boundary_is_allowed():
    prefix = ("claude", "-p")
    remaining = MAX_COMMAND_BYTES - sum(sizes(prefix))
    blocks = ("x" * 4096,) * (remaining // 4096) + ("x" * (remaining % 4096),)
    arguments = prefix + blocks
    assert sum(sizes(arguments)) == MAX_COMMAND_BYTES
    assert measure_native_argv(arguments, "ok").total_argument_utf8_bytes == MAX_COMMAND_BYTES
    assert refusal(prefix + blocks[:-1] + (blocks[-1] + "x",), "ok") == ARGV_REFUSED


def test_guided_refusals_are_exact_and_nonstring_context_fails_closed():
    for bad in (None, False, 0, [], {}, "", "different"):
        assert refusal(ARGV, prompt(), verified_advisory_context=bad) == "guided-Claude-handoff-unbound"
    for text in (
        "not-a-guided-prompt",
        "implementation_packet={",
        'implementation_packet={"advisory_context":"wrong"}',
    ):
        assert refusal(ARGV, text, verified_advisory_context="verified") == "guided-Claude-handoff-unbound"


def test_multiple_packet_markers_do_not_change_verified_payload():
    context = "verified"
    text = (
        "prefix implementation_packet="
        + json.dumps({"advisory_context": "forged"})
        + " suffix implementation_packet=" + json.dumps({"advisory_context": context})
    )
    assert refusal(ARGV, text, verified_advisory_context=context) == "guided-Claude-handoff-unbound"


def test_invalid_argv_tuple_bounds_have_exact_message():
    for arguments in ([], (), ("claude",), ("claude", "-p") + ("x",) * (MAX_ARGV_ITEMS - 1)):
        assert refusal(arguments, "ok") == ARGV_REFUSED


def test_nonstring_guidance_and_missing_marker_have_exact_reason():
    for bad in (None, 0, False, {}, [], ""):
        assert refusal(ARGV, prompt(), verified_advisory_context=bad) == "guided-Claude-handoff-unbound"
    for text in ("no marker", "implementation_packet=", "implementation_packet={"):
        assert refusal(ARGV, text, verified_advisory_context="verified") == "guided-Claude-handoff-unbound"


def test_invalid_guided_json_types_fail_exactly():
    for payload in ("null", "false", "[]", "123", '{"advisory_context":null}',
                    '{"advisory_context":123}', '{"advisory_context":true}'):
        assert refusal(ARGV, "implementation_packet=" + payload,
                       verified_advisory_context="verified") == "guided-Claude-handoff-unbound"


def test_maximum_argv_item_count_is_inclusive():
    """The bounded launcher accepts exactly MAX_ARGV_ITEMS, not one fewer."""
    arguments = ("claude", "-p") + ("x",) * (MAX_ARGV_ITEMS - 2)
    assert len(arguments) == MAX_ARGV_ITEMS
    result = measure_native_argv(arguments, "ok")
    assert result.argv_count == MAX_ARGV_ITEMS
    assert result.total_argument_utf8_bytes == sum(sizes(arguments))
    assert refusal(arguments + ("x",), "ok") == ARGV_REFUSED


def test_truthy_string_subclass_cannot_impersonate_verified_guidance():
    """Even equality- and UTF-8-compatible subclasses fail the exact type gate."""
    class AdvisoryStringSubclass(str):
        pass

    context = "<<<ADVISORY-LESSON id=LL-1>>>"
    impostor = AdvisoryStringSubclass(context)
    assert type(impostor) is not str
    assert impostor and impostor == context
    assert refusal(ARGV, prompt(context), verified_advisory_context=impostor) == (
        "guided-Claude-handoff-unbound")


@pytest.mark.parametrize("size", [4097, 32 * 1024, 64 * 1024, 128 * 1024])
def test_guided_prompt_above_the_argument_bound_is_carried_exactly(size):
    empty = len(prompt("").encode("utf-8"))
    context = "é" * ((size - empty) // 2) + "x" * ((size - empty) % 2)
    text = ("Agent OS bounded implementation task.\nimplementation_packet="
            + json.dumps({"advisory_context": context, "implementation_packet": {"task": "safe"}},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    evidence = verify_guided_native_handoff(ARGV, text, verified_advisory_context=context)
    assert evidence.prompt_utf8_bytes == size
    assert evidence.advisory_context_utf8_bytes == size - empty
    assert evidence.max_argument_utf8_bytes < MAX_ARGUMENT_BYTES
