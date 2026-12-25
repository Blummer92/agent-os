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



def test_native_argv_exact_limits_and_complete_accounting():
    from workflow_scheduler.execution.posix_process_adapter import (
        MAX_ARGV_ITEMS, MAX_ARGUMENT_BYTES, MAX_COMMAND_BYTES,
    )
    arguments = ("/usr/local/bin/claude", "-p", "x" * MAX_ARGUMENT_BYTES)
    evidence = measure_native_argv(arguments)
    assert evidence.argv_count == 3
    assert evidence.max_argument_utf8_bytes == MAX_ARGUMENT_BYTES
    assert evidence.total_argument_utf8_bytes == sum(
        len(item.encode("utf-8")) for item in arguments)
    assert evidence.prompt_sha256 == hashlib.sha256(
        arguments[2].encode("utf-8")).hexdigest()
    assert evidence.advisory_context_sha256 is None
    assert evidence.provider_received is False
    assert evidence.execution_authorized is False
    for arguments in (
        ("claude", "-p", "x" * (MAX_ARGUMENT_BYTES + 1)),
        ("claude", "-p", "é" * 2049),
        ("claude", "-p", "ok") + ("x" * MAX_ARGUMENT_BYTES,) * 16,
        ("claude", "-p", "ok") + ("x",) * MAX_ARGV_ITEMS,
    ):
        with pytest.raises(ValueError, match="Claude invocation exceeds bounded POSIX argv limits"):
            measure_native_argv(arguments)


@pytest.mark.parametrize("bad", [
    ("claude", "-p", 123),
    ("claude", "-p", False),
    ("claude", "-p", None),
    ("claude", "-p", "ok", ""),
    ("claude", "-p", "ok", "has\x00nul"),
    ("claude", "-p", "ok", "\ud800"),
])
def test_invalid_non_prompt_arguments_fail_closed(bad):
    with pytest.raises(ValueError, match="bounded POSIX argv limits"):
        measure_native_argv(bad)


def test_argv_identity_is_byte_sensitive_and_no_receipt_claim():
    one = measure_native_argv(("claude", "-p", "é"))
    two = measure_native_argv(("claude", "-p", "e"))
    assert one.prompt_sha256 != two.prompt_sha256
    assert one.total_argument_utf8_bytes == two.total_argument_utf8_bytes + 1
    assert one.max_argument_utf8_bytes >= 2
    assert one.provider_received is False
    assert one.execution_authorized is False


def test_guided_handoff_exact_bound_packet_and_text_free_evidence():
    context = "<<<ADVISORY-LESSON id=LL-2>>>\nGuardrail: do not widen scope"
    arguments = argv(context)
    result = verify_guided_native_handoff(
        arguments, verified_advisory_context=context)
    assert result.argv_count == len(arguments)
    assert result.max_argument_utf8_bytes == max(
        len(item.encode("utf-8")) for item in arguments)
    assert result.total_argument_utf8_bytes == sum(
        len(item.encode("utf-8")) for item in arguments)
    assert result.prompt_sha256 == hashlib.sha256(
        arguments[2].encode("utf-8")).hexdigest()
    assert result.advisory_context_sha256 == hashlib.sha256(
        context.encode("utf-8")).hexdigest()
    assert result.provider_received is False
    assert result.execution_authorized is False
    assert not hasattr(result, "guidance_text")


def test_guided_handoff_rejects_wrong_packet_types_and_repeated_markers():
    context = "verified guidance"
    for serialized in (
        "[]", "null", '"verified guidance"', "42",
        '{"advisory_context":null}', '{"advisory_context":true}',
        '{"advisory_context":12}', '{"advisory_context":[]}',
        '{"advisory_context":"different"}',
    ):
        with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
            verify_guided_native_handoff(
                ("claude", "-p", "implementation_packet=" + serialized),
                verified_advisory_context=context)
    with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
        verify_guided_native_handoff(
            ("claude", "-p", "implementation_packet="),
            verified_advisory_context=context)


def test_guided_handoff_exact_utf8_context_and_prompt_sha():
    context = "Guardrail: do not expose résumé text"
    arguments = argv(context)
    result = verify_guided_native_handoff(
        arguments, verified_advisory_context=context)
    assert result.advisory_context_sha256 == hashlib.sha256(
        context.encode("utf-8")).hexdigest()
    with pytest.raises(ValueError, match="guided-Claude-handoff-unbound"):
        verify_guided_native_handoff(
            arguments,
            verified_advisory_context="Guardrail: do not expose resume text")



def test_exact_native_error_contract_for_all_distinct_refusal_sites():
    import re

    invalid = [
        (), ("claude", "-p", "x") + ("a",) * 65,
        ("claude", "-p", None), ("claude", "-p", "\ud800"),
        ("claude", "-p", "x" * 4097),
        ("claude", "-p", "ok") + ("x" * 4096,) * 16,
    ]
    for arguments in invalid:
        with pytest.raises(ValueError) as exc:
            measure_native_argv(arguments)
        assert str(exc.value) == "Claude invocation exceeds bounded POSIX argv limits"
    for arguments in (("claude", "-p", "ok"), ("claude", "-p", "ok", "x")):
        assert measure_native_argv(arguments).argv_count == len(arguments)
    for arguments in (("claude", "--prompt", "ok"), ("claude", "-P", "ok")):
        with pytest.raises(ValueError) as exc:
            measure_native_argv(arguments)
        assert str(exc.value) == "Claude invocation missing native prompt"


def test_exact_full_command_boundary_is_allowed():
    from workflow_scheduler.execution.posix_process_adapter import MAX_COMMAND_BYTES
    # The command contains exactly 16 full 4096-byte fields, plus a bounded
    # prefix. A max-size command is accepted, while one byte more is refused.
    # We use an explicit argv with 16 fields and a final byte-precise prefix.
    prefix = ("claude", "-p", "ok")
    size = sum(len(x.encode("utf-8")) for x in prefix)
    # 16 fields at 4096 exceed the total cap because of prefix; fit the
    # last field to the exact remaining allowance.
    remaining = MAX_COMMAND_BYTES - size
    blocks = ["x" * 4096] * (remaining // 4096)
    if remaining % 4096:
        blocks.append("x" * (remaining % 4096))
    args = prefix + tuple(blocks)
    assert sum(len(x.encode("utf-8")) for x in args) == MAX_COMMAND_BYTES
    assert measure_native_argv(args).total_argument_utf8_bytes == MAX_COMMAND_BYTES


def test_guided_refusals_are_exact_and_nonstring_context_fails_closed():
    for bad in (None, False, 0, [], {}, "", "different"):
        with pytest.raises(ValueError) as exc:
            verify_guided_native_handoff(argv(), verified_advisory_context=bad)
        assert str(exc.value) == "guided-Claude-handoff-unbound"
    for prompt in (
        "not-a-guided-prompt",
        "implementation_packet={",
        'implementation_packet={"advisory_context":"wrong"}',
    ):
        with pytest.raises(ValueError) as exc:
            verify_guided_native_handoff(
                ("claude", "-p", prompt),
                verified_advisory_context="verified")
        assert str(exc.value) == "guided-Claude-handoff-unbound"


def test_multiple_packet_markers_do_not_change_verified_payload():
    context = "verified"
    packet = json.dumps({"advisory_context": context}, sort_keys=True)
    prompt = (
        "prefix implementation_packet="
        + json.dumps({"advisory_context": "forged"})
        + " suffix implementation_packet=" + packet
    )
    with pytest.raises(ValueError) as exc:
        verify_guided_native_handoff(
            ("claude", "-p", prompt),
            verified_advisory_context=context)
    assert str(exc.value) == "guided-Claude-handoff-unbound"



def test_invalid_argv_tuple_bounds_have_exact_message():
    from workflow_scheduler.execution.posix_process_adapter import MAX_ARGV_ITEMS
    for args in ([], (), ("claude", "-p", "ok") + ("x",) * MAX_ARGV_ITEMS):
        with pytest.raises(ValueError) as error:
            measure_native_argv(args)
        assert str(error.value) == "Claude invocation exceeds bounded POSIX argv limits"


def test_nonstring_guidance_and_missing_marker_have_exact_reason():
    for bad in (None, 0, False, {}, [], ""):
        with pytest.raises(ValueError) as error:
            verify_guided_native_handoff(
                argv(), verified_advisory_context=bad)
        assert str(error.value) == "guided-Claude-handoff-unbound"
    for prompt in ("no marker", "implementation_packet=", "implementation_packet={"):
        with pytest.raises(ValueError) as error:
            verify_guided_native_handoff(
                ("claude", "-p", prompt),
                verified_advisory_context="verified")
        assert str(error.value) == "guided-Claude-handoff-unbound"


def test_invalid_guided_json_types_fail_exactly():
    for payload in ("null", "false", "[]", "123", '{"advisory_context":null}',
                    '{"advisory_context":123}', '{"advisory_context":true}'):
        with pytest.raises(ValueError) as error:
            verify_guided_native_handoff(
                ("claude", "-p", "implementation_packet=" + payload),
                verified_advisory_context="verified")
        assert str(error.value) == "guided-Claude-handoff-unbound"


def test_maximum_argv_item_count_is_inclusive():
    """The bounded launcher accepts exactly MAX_ARGV_ITEMS, not one fewer."""
    from workflow_scheduler.execution.posix_process_adapter import MAX_ARGV_ITEMS
    arguments = ("claude", "-p", "valid") + ("x",) * (MAX_ARGV_ITEMS - 3)
    assert len(arguments) == MAX_ARGV_ITEMS
    result = measure_native_argv(arguments)
    assert result.argv_count == MAX_ARGV_ITEMS
    assert result.total_argument_utf8_bytes == sum(
        len(argument.encode("utf-8")) for argument in arguments
    )
    with pytest.raises(ValueError, match="exceeds bounded POSIX argv limits"):
        measure_native_argv(arguments + ("x",))


def test_truthy_string_subclass_cannot_impersonate_verified_guidance():
    """Even equality- and UTF-8-compatible subclasses fail the exact type gate."""
    class AdvisoryStringSubclass(str):
        pass

    context = "<<<ADVISORY-LESSON id=LL-1>>>"
    impostor = AdvisoryStringSubclass(context)
    assert type(impostor) is not str
    assert impostor and impostor == context
    with pytest.raises(ValueError) as exc:
        verify_guided_native_handoff(
            argv(context), verified_advisory_context=impostor
        )
    assert str(exc.value) == "guided-Claude-handoff-unbound"
