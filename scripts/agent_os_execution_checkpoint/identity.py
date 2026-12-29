"""Canonical serialization and content-addressed identity primitives.

Reuses the byte-exact serialization rule from
``00_Governance/architecture-decisions/adr-0002-details-01b-serialization-and-digest.md``
verbatim -- this module does not restate a variant. Digests are SHA-256,
lowercase hex, domain-separated by a fixed string prefix so no two distinct
Agent OS identity domains can ever collide on the same hash.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

CHECKPOINT_ID_DOMAIN = "agent-os.execution-checkpoint"
REUSE_KEY_DOMAIN = "agent-os.execution-checkpoint.reuse-key"
RESUME_PLAN_ID_DOMAIN = "agent-os.execution-checkpoint.resume-plan"


_TIMESTAMP_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$", re.ASCII)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")


def canonical_identifier(
    value: object, *, max_length: int, allow_namespace: bool = True
) -> str:
    if type(value) is not str:
        raise TypeError("identifier must be exact text")
    if (
        len(value) > max_length
        or _IDENTIFIER.fullmatch(value) is None
        or (not allow_namespace and (":" in value or "/" in value))
    ):
        raise ValueError("identifier is not canonical")
    return value


def parse_canonical_utc(value: object) -> datetime:
    if type(value) is not str:
        raise TypeError("timestamp must be exact text")
    if not _TIMESTAMP_RE.fullmatch(value):
        raise ValueError("timestamp must be canonical UTC seconds ending in Z")
    parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise ValueError("timestamp is not canonical")
    return parsed


def canonical_content_id(value: object, prefix: str, name: str) -> str:
    """Validate a typed, domain-prefixed SHA-256 identity without coercion."""
    if type(value) is not str:
        raise TypeError(f"{name} must be exact text")
    if re.fullmatch(re.escape(prefix) + r":[0-9a-f]{64}", value) is None:
        raise ValueError(f"{name} must be {prefix}:<64-lowercase-hex>")
    return value


def canonical_handoff_id(value: object) -> str:
    return canonical_content_id(value, "executor-handoff", "handoff_id")


def handoff_filename(handoff_id: object) -> str:
    return canonical_handoff_id(handoff_id).split(":", 1)[1] + ".json"


def canonical_json_bytes(payload: object) -> bytes:
    """The one canonical, byte-exact encoding (ADR-0002 details-01b)."""

    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def domain_digest(domain: str, payload: object, *, prefix: str | None = None) -> str:
    """Domain-separated SHA-256 over a canonical JSON payload.

    Every distinct identity domain in this package (checkpoint id, reuse
    key, resume-plan id, mutation-intent id) goes through this single
    function with its own fixed domain string, so no two domains can ever
    collide on the same hash even given identical payload content.
    """

    material = domain.encode("utf-8") + b":v1\0" + canonical_json_bytes(payload)
    return f"{domain if prefix is None else prefix}:{hashlib.sha256(material).hexdigest()}"


def compute_checkpoint_id(identity_payload: dict[str, object]) -> str:
    """Domain-separated SHA-256 over one checkpoint's semantic identity."""

    return domain_digest(CHECKPOINT_ID_DOMAIN, identity_payload)


def compute_reuse_key(reuse_payload: dict[str, object]) -> str:
    """Domain-separated SHA-256 identifying interchangeable evidence.

    Two checkpoints from separate invocations that carry an identical
    reuse payload (same repository/issue/branch/SHA roles/dependency and
    environment fingerprints/command plan/stage) are interchangeable
    evidence, even though their own ``checkpoint_id`` values differ because
    ``invocation_id``/``execution_id`` are excluded here.
    """

    return domain_digest(REUSE_KEY_DOMAIN, reuse_payload)


def compute_resume_plan_id(plan_payload: dict[str, object]) -> str:
    """Domain-separated SHA-256 for one deterministic resume plan."""

    return domain_digest(RESUME_PLAN_ID_DOMAIN, plan_payload)
