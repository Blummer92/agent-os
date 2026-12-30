"""F3 wiring: lesson-challenge sink, discovery and owner-comment dispatch.

Code-side installation only, DEFAULT OFF. Nothing here deploys, activates
or holds credentials: the owner enables it on the trusted host by setting

* ``AGENT_OS_LESSON_CHALLENGE_MODE=request-review`` (default ``off``), and
* ``AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR`` to the private 0700 journal
  directory shared with ``challenge_review_runner``.

Publication additionally requires the runner's existing
``AGENT_OS_LESSON_CHALLENGE_POLICY`` (``ask-owner``/``preauthorized``);
reject/revoke decisions are recordable while that policy is off. The only
Notion PATCH remains the existing #3305 writer inside
``challenge_revision.publish_approved_challenge``; this module is a
dispatch adapter, not a second publisher.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any

from .journal import FileTaskRequestJournal

MODE_ENV = "AGENT_OS_LESSON_CHALLENGE_MODE"
JOURNAL_ENV = "AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR"
POLICY_ENV = "AGENT_OS_LESSON_CHALLENGE_POLICY"
REVIEW_COMMAND = "/agent-os lesson-review "
WRITE_COMMAND = "/agent-os lesson-challenge-write "


class ChallengeWiringInvalid(ValueError):
    """Finite reason code; the challenge route stays off."""


def challenge_mode(env: Mapping[str, str]) -> str:
    mode = env.get(MODE_ENV, "off")
    if mode not in ("off", "request-review"):
        raise ChallengeWiringInvalid("lesson-challenge-mode-unsupported")
    return mode


def _journal(env: Mapping[str, str]) -> FileTaskRequestJournal:
    directory = env.get(JOURNAL_ENV, "")
    if not os.path.isabs(directory):
        raise ChallengeWiringInvalid("lesson-challenge-journal-dir-required")
    return FileTaskRequestJournal(directory, task_id="private-lesson-challenge")


def challenge_sink_from_env(
    env: Mapping[str, str],
) -> tuple[str, Callable[[Any, tuple[dict, ...]], None] | None]:
    """Host sink settings for ``ProtectedClaudeCodingWorkerHost``.

    Off (the default) returns ``("off", None)`` and changes no behavior.
    Request-review returns a sink staging into the existing private
    journal; the journal is constructed lazily on first use so prompt
    measurement / planning hosts never touch the directory.
    """
    mode = challenge_mode(env)
    if mode == "off":
        return "off", None
    if not os.path.isabs(env.get(JOURNAL_ENV, "")):
        raise ChallengeWiringInvalid("lesson-challenge-journal-dir-required")

    def sink(request: Any, proposals: tuple[dict, ...]) -> None:
        _journal(env).stage_lesson_challenges(
            SimpleNamespace(repository=request.repository), proposals)

    return mode, sink


def host_challenge_settings(env: Mapping[str, str]) -> dict[str, Any]:
    mode, sink = challenge_sink_from_env(env)
    return {"lesson_challenge_mode": mode,
            "lesson_challenge_review_sink": sink}


def list_lesson_challenges(env: Mapping[str, str], *, limit: int = 128,
                           after: str | None = None) -> dict[str, object]:
    """Production discovery caller (owner-private host stdout only)."""
    if challenge_mode(env) == "off":
        return {"state": "disabled", "slots": [], "more": False}
    slots, more = _journal(env).lesson_challenge_page(limit=limit, after=after)
    return {"state": "listed", "slots": list(slots), "more": more}


def dispatch_owner_comment(event: object, env: Mapping[str, str], *,
                           client_factory=None,
                           independent_factory=None) -> dict[str, object]:
    """Route one owner ``issue_comment`` event to the existing bridge.

    ``lesson-review`` records an authenticated decision;
    ``lesson-challenge-write`` runs the exact-grant publish path. Any
    other comment is ignored. Forged/edited/wrong-issue comments are
    refused by the bridge's canonical GitHub reread, never by this router.
    """
    if challenge_mode(env) == "off":
        return {"state": "disabled", "write_attempts": 0}
    comment = event.get("comment") if type(event) is dict else None
    body = comment.get("body") if type(comment) is dict else None
    if type(body) is not str:
        return {"state": "ignored", "write_attempts": 0}
    from scripts.agent_os_notion_lessons_write import challenge_revision

    journal = _journal(env)
    policy = env.get(POLICY_ENV, "off")
    if body.startswith(REVIEW_COMMAND):
        parts = body[len(REVIEW_COMMAND):].split(" ")
        if len(parts) != 3 or parts[2] not in ("approved", "rejected", "revoked"):
            return {"state": "blocked", "reason_code": "challenge-review-command-invalid",
                    "write_attempts": 0}
        slot, _digest, decision = parts
        if decision == "approved" and policy not in ("ask-owner", "preauthorized"):
            return {"state": "blocked", "reason_code": "challenge-update-policy-off",
                    "write_attempts": 0}
        try:
            outcome = challenge_revision.decide_from_owner_review_comment(
                journal, slot, comment_id=comment.get("id"), decision=decision)
        except Exception as exc:
            return {"state": "blocked", "reason_code": str(exc),
                    "write_attempts": 0}
        return {"state": outcome, "reason_code": "owner-review-verified",
                "write_attempts": 0}
    if body.startswith(WRITE_COMMAND):
        parts = body[len(WRITE_COMMAND):].split(" ")
        if len(parts) != 5:
            return {"state": "blocked", "reason_code": "challenge-owner-grant-unverified",
                    "write_attempts": 0}
        context = {
            "event_name": env.get("GITHUB_EVENT_NAME", ""),
            "ref": env.get("GITHUB_REF", ""),
            "workflow_ref": env.get("GITHUB_WORKFLOW_REF", ""),
            "run_attempt": env.get("GITHUB_RUN_ATTEMPT", ""),
        }
        result = challenge_revision.publish_approved_challenge(
            journal, parts[0], event, context=context, policy=policy,
            client_factory=client_factory,
            independent_factory=independent_factory)
        return {"state": result["status"], **result}
    return {"state": "ignored", "write_attempts": 0}
