"""Phase 4: prelaunch proof of bounded, exactly-carried coding guidance.

This module checks actual UTF-8 argv bytes, the bytes of the prompt the worker
reads from standard input, and the native prompt serialization.
It does not execute a provider, attest provider receipt, alter guidance, create
an alternative transport, or authorize a task. The Scheduler and CKR6 remain
the only admission and selection authorities.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from workflow_scheduler.execution.posix_process_adapter import (
    MAX_ARGUMENT_BYTES, MAX_ARGV_ITEMS, MAX_COMMAND_BYTES, MAX_STDIN_BYTES,
)

_PACKET_MARKER = "implementation_packet="


@dataclass(frozen=True, slots=True)
class HandoffBudgetEvidence:
    """Text-free prelaunch measurements, not proof of provider reception."""

    argv_count: int
    max_argument_utf8_bytes: int
    total_argument_utf8_bytes: int
    prompt_utf8_bytes: int
    prompt_sha256: str
    advisory_context_sha256: str | None = None
    advisory_context_utf8_bytes: int = 0
    provider_received: bool = False
    execution_authorized: bool = False


def measure_native_argv(argv: object, prompt: object) -> HandoffBudgetEvidence:
    """Refuse a noncanonical or oversized native argv or prompt before process I/O."""
    if type(argv) is not tuple or not 2 <= len(argv) <= MAX_ARGV_ITEMS:
        raise ValueError("Claude invocation exceeds bounded POSIX argv limits")
    sizes: list[int] = []
    for item in argv:
        if type(item) is not str or not item or "\x00" in item:
            raise ValueError("Claude invocation exceeds bounded POSIX argv limits")
        try:
            size = len(item.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("Claude invocation exceeds bounded POSIX argv limits") from None
        if size > MAX_ARGUMENT_BYTES:
            raise ValueError("Claude invocation exceeds bounded POSIX argv limits")
        sizes.append(size)
    if sum(sizes) > MAX_COMMAND_BYTES:
        raise ValueError("Claude invocation exceeds bounded POSIX argv limits")
    if argv[1] != "-p" or type(prompt) is not str or not prompt or "\x00" in prompt:
        raise ValueError("Claude invocation missing native prompt")
    try:
        prompt_bytes = prompt.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Claude invocation missing native prompt") from None
    if len(prompt_bytes) > MAX_STDIN_BYTES:
        raise ValueError(
            f"Claude prompt exceeds the bounded input: {len(prompt_bytes)} bytes, "
            f"limit {MAX_STDIN_BYTES}")
    return HandoffBudgetEvidence(
        argv_count=len(argv),
        max_argument_utf8_bytes=max(sizes),
        total_argument_utf8_bytes=sum(sizes),
        prompt_utf8_bytes=len(prompt_bytes),
        prompt_sha256=hashlib.sha256(prompt_bytes).hexdigest(),
    )


def verify_guided_native_handoff(
    argv: object, prompt: object, *, verified_advisory_context: str,
) -> HandoffBudgetEvidence:
    """Require the approved CKR6 guidance to be byte-exact in native prompt.

    A successful prelaunch check proves only that the exact context was bound
    to the prompt about to be submitted. Independent provider-received evidence
    must still be checked by the existing guidance delivery verifier.
    """
    budget = measure_native_argv(argv, prompt)
    if type(verified_advisory_context) is not str or not verified_advisory_context:
        raise ValueError("guided-Claude-handoff-unbound")
    _, marker, serialized = prompt.partition(_PACKET_MARKER)
    if not marker:
        raise ValueError("guided-Claude-handoff-unbound")
    try:
        packet: Any = json.loads(serialized)
    except (TypeError, ValueError):
        raise ValueError("guided-Claude-handoff-unbound") from None
    if (type(packet) is not dict
            or type(packet.get("advisory_context")) is not str
            or packet["advisory_context"] != verified_advisory_context):
        raise ValueError("guided-Claude-handoff-unbound")
    context = verified_advisory_context.encode()
    return replace(
        budget,
        advisory_context_sha256=hashlib.sha256(context).hexdigest(),
        advisory_context_utf8_bytes=len(context),
    )
