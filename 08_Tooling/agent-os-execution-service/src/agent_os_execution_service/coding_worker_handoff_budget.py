"""Phase 4: prelaunch proof of bounded, exactly-carried coding guidance.

This module checks actual UTF-8 argv bytes and the native prompt serialization.
It does not execute a provider, attest provider receipt, alter guidance, create
an alternative transport, or authorize a task. The Scheduler and CKR6 remain
the only admission and selection authorities.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from workflow_scheduler.execution.posix_process_adapter import (
    MAX_ARGUMENT_BYTES, MAX_ARGV_ITEMS, MAX_COMMAND_BYTES,
)

_PACKET_MARKER = "implementation_packet="


@dataclass(frozen=True, slots=True)
class HandoffBudgetEvidence:
    """Text-free prelaunch measurements, not proof of provider reception."""

    argv_count: int
    max_argument_utf8_bytes: int
    total_argument_utf8_bytes: int
    prompt_sha256: str
    advisory_context_sha256: str | None = None
    provider_received: bool = False
    execution_authorized: bool = False


def measure_native_argv(argv: object) -> HandoffBudgetEvidence:
    """Refuse noncanonical or oversized native argv before process I/O."""
    if type(argv) is not tuple or not 1 <= len(argv) <= MAX_ARGV_ITEMS:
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
    if len(argv) < 3 or argv[1] != "-p":
        raise ValueError("Claude invocation missing native prompt")
    return HandoffBudgetEvidence(
        argv_count=len(argv),
        max_argument_utf8_bytes=max(sizes),
        total_argument_utf8_bytes=sum(sizes),
        prompt_sha256=hashlib.sha256(argv[2].encode("utf-8")).hexdigest(),
    )


def verify_guided_native_handoff(
    argv: object, *, verified_advisory_context: str,
) -> HandoffBudgetEvidence:
    """Require the approved CKR6 guidance to be byte-exact in native prompt.

    A successful prelaunch check proves only that the exact context was bound
    to the argv about to be submitted. Independent provider-received evidence
    must still be checked by the existing guidance delivery verifier.
    """
    budget = measure_native_argv(argv)
    if type(verified_advisory_context) is not str or not verified_advisory_context:
        raise ValueError("guided-Claude-handoff-unbound")
    _, marker, serialized = argv[2].partition(_PACKET_MARKER)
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
    return HandoffBudgetEvidence(
        argv_count=budget.argv_count,
        max_argument_utf8_bytes=budget.max_argument_utf8_bytes,
        total_argument_utf8_bytes=budget.total_argument_utf8_bytes,
        prompt_sha256=budget.prompt_sha256,
        advisory_context_sha256=hashlib.sha256(
            verified_advisory_context.encode("utf-8"),
        ).hexdigest(),
    )
