"""Authenticated but non-authorizing GitHub PR wake and recovery sweep.

The trusted host owns webhook credentials and original assignment registry.
A webhook can only queue the CURRENT provider-read SHA; it cannot grant a task,
choose protected state, run code, or publish a verdict.
"""
from __future__ import annotations

from dataclasses import dataclass
import hmac
import json
import re
from typing import Any, Callable, Iterable, Mapping

from ..ckr6_github_bridge import GITHUB_REPOSITORY as _REPO
from .autonomous_runner import CycleOutcome, enqueue_live_pr

_SIG = re.compile(r"sha256=[0-9a-f]{64}\Z")
_EVENTS = frozenset({"opened", "synchronize", "reopened", "edited"})
_MAX_PAYLOAD = 256 * 1024
_MAX_ASSIGNMENTS = 100


class WakeBlocked(ValueError):
    """Finite reason; no event body, credential or provider text exposed."""


@dataclass(frozen=True, slots=True)
class TrustedPrAssignment:
    """A trusted registry enumeration record, never a webhook-derived grant."""
    repository: str
    pr_number: int
    linked_issue_numbers: tuple[int, ...]

    def validate(self):
        if (self.repository != _REPO or type(self.pr_number) is not int
                or self.pr_number < 1
                or type(self.linked_issue_numbers) is not tuple
                or len(self.linked_issue_numbers) != 1
                or type(self.linked_issue_numbers[0]) is not int
                or self.linked_issue_numbers[0] < 1):
            raise WakeBlocked("ckr6-wake-assignment-invalid")


def _json(body: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    try:
        parsed = json.loads(
            body, object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except (UnicodeError, ValueError, TypeError):
        raise WakeBlocked("ckr6-wake-event-invalid") from None
    if type(parsed) is not dict:
        raise WakeBlocked("ckr6-wake-event-invalid")
    return parsed


def receive_pr_webhook(
    *, body: bytes, signature: str, webhook_secret: bytes,
    original_assignment: Callable[[str, int], Any],
    dispatcher: Any, transport: Any, now: int,
) -> CycleOutcome:
    """Verify original GitHub webhook HMAC, then enqueue verified live SHA."""
    if (type(body) is not bytes or not 0 < len(body) <= _MAX_PAYLOAD
            or type(signature) is not str or _SIG.fullmatch(signature) is None
            or type(webhook_secret) is not bytes or len(webhook_secret) < 32):
        raise WakeBlocked("ckr6-wake-input-invalid")
    expected = "sha256=" + hmac.digest(webhook_secret, body, "sha256").hex()
    if not hmac.compare_digest(signature, expected):
        raise WakeBlocked("ckr6-wake-unauthenticated")
    event = _json(body)
    if type(event.get("action")) is not str or event["action"] not in _EVENTS:
        return CycleOutcome("ignored", None)
    repo = event.get("repository")
    pull = event.get("pull_request")
    if (not isinstance(repo, Mapping) or repo.get("full_name") != _REPO
            or not isinstance(pull, Mapping)
            or type(pull.get("number")) is not int or pull["number"] < 1):
        raise WakeBlocked("ckr6-wake-target-invalid")
    pr = pull["number"]
    try:
        # Original assignment identity is ONLY obtained from trusted host
        # registry, never from webhook issue links or PR text.
        metadata = original_assignment(_REPO, pr)
        metadata.validate()
        linked = metadata.linked_issue_numbers
        if (metadata.repository != _REPO or type(linked) is not tuple
                or len(linked) != 1 or type(linked[0]) is not int
                or linked[0] < 1):
            raise ValueError
    except Exception:
        raise WakeBlocked("ckr6-wake-original-grant-unavailable") from None
    try:
        return enqueue_live_pr(
            dispatcher, transport=transport, repository=_REPO,
            pr_number=pr, issue_number=linked[0], now=now)
    except Exception:
        raise WakeBlocked("ckr6-wake-current-head-unavailable") from None


def reconcile_known_assignments(
    *, original_assignments: Callable[[], Iterable[Any]],
    dispatcher: Any, transport: Any, now: int,
) -> tuple[CycleOutcome, ...]:
    """Bounded sweep for lost webhook deliveries after restart/network loss.

    The input enumeration MUST come from the original trusted grant registry.
    Each entry contains only repository/PR/issue IDs; actual current SHA is
    always fetched from GitHub. This queues work; a separate authenticated
    host pump handles evaluation and aggregate publication.
    """
    try:
        assignments = list(original_assignments())
    except Exception:
        raise WakeBlocked("ckr6-wake-registry-unavailable") from None
    if len(assignments) > _MAX_ASSIGNMENTS:
        raise WakeBlocked("ckr6-wake-registry-oversized")
    results = []
    seen = set()
    for metadata in assignments:
        try:
            metadata.validate()
            repo, pr = metadata.repository, metadata.pr_number
            linked = metadata.linked_issue_numbers
            if (repo != _REPO or type(pr) is not int or pr < 1
                    or type(linked) is not tuple or len(linked) != 1
                    or type(linked[0]) is not int or linked[0] < 1):
                raise ValueError
            key = (repo, pr)
            if key in seen:
                continue
            seen.add(key)
            results.append(enqueue_live_pr(
                dispatcher, transport=transport, repository=repo,
                pr_number=pr, issue_number=linked[0], now=now))
        except Exception:
            # One malformed/revoked entry must never produce a partial
            # successful reconciliation report for the assignment batch.
            raise WakeBlocked("ckr6-wake-reconcile-blocked") from None
    return tuple(results)
