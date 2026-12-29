"""The publisher's four ports, from the owner's standing policy and the staged review.

Default off and not deployed. The owner installs these ports by importing
``load_publication_ports`` in ``publisher_service.PROVIDERS_FILE``. They hold no
credential and write nothing. The policy file is read again for every answer,
so editing or removing it withdraws the authority at once.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

from .admission import WriteBlocked, notion_id

POLICY_ENV = "AGENT_OS_LESSON_STANDING_POLICY_FILE"
SCHEMA = "agent-os/lesson-standing-policy/v1"
_KEYS = {"schema", "policy_revision", "source_id", "expires_at", "reviewers"}
_MAX_BYTES = 16 * 1024
_REVIEWER = re.compile(r"manual|automatic:[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_HEAD = re.compile(r"[0-9a-f]{40}")
# Independent QA runs this repository's Python suite and nothing else.
_ECOSYSTEM = "python"


def _policy():
    """The owner's current standing policy. Raises one finite code for anything else."""
    from agent_os_execution_service.ckr6_actions_protected_host import require_owner_service_file
    from agent_os_execution_service.owner_file_inputs import unique_json_object

    try:
        path = Path(os.environ[POLICY_ENV])
        if not path.is_absolute():
            raise WriteBlocked("standing-policy-invalid")
        require_owner_service_file(path)
        data = path.read_bytes()
        # Duplicate fields are malformed, never last-wins.
        value = json.loads(data, object_pairs_hook=unique_json_object) if len(data) <= _MAX_BYTES else None
        if (type(value) is not dict or set(value) != _KEYS or value["schema"] != SCHEMA
                or type(value["policy_revision"]) is not str or not value["policy_revision"]
                or notion_id(value["source_id"]) != value["source_id"]
                or type(value["reviewers"]) is not list or not value["reviewers"]
                or not all(type(name) is str and _REVIEWER.fullmatch(name) for name in value["reviewers"])
                or type(value["expires_at"]) is not str):
            raise WriteBlocked("standing-policy-invalid")
        expires = datetime.fromisoformat(value["expires_at"])
    except WriteBlocked as exc:
        # One finite vocabulary at this boundary, whatever refused inside.
        if str(exc) in {"standing-policy-invalid", "standing-policy-expired"}:
            raise
        raise WriteBlocked("standing-policy-invalid") from None
    except Exception:
        raise WriteBlocked("standing-policy-invalid") from None
    if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
        raise WriteBlocked("standing-policy-expired")
    return value


def _staged(event_key):
    from . import protected_publisher

    try:
        return protected_publisher.JournalReader(
            os.environ["AGENT_OS_LEARNING_JOURNAL_SOCKET"],
            journal_uid=int(os.environ["AGENT_OS_LEARNING_JOURNAL_UID"])).read_staged_learning(event_key)
    except Exception:
        raise WriteBlocked("staged-learning-unavailable") from None


def _reviewed(stage, policy):
    """The staged draft and the accepted statement behind it, checked against each other."""
    from agent_os_execution_service.ckr6_production import lesson_review

    from .learning_connection import staged_create_entry

    entry, review = staged_create_entry(stage), stage["rule_review"]
    draft, statement = entry["properties"], review["statement"]
    head = (f"https://github.com/{stage['repository']}/pull/{stage['pr_number']}"
            f"/commits/{stage['head_sha']}#regression-")
    if (review["state"] != "accepted" or review["reviewer"] not in policy["reviewers"]
            or (review["reviewer"] != "manual" and not lesson_review.INDEPENDENT_REGRESSION_EVIDENCE)
            or not review["regression_ref"].startswith(head)
            or review["regression_ref"] not in stage["outcome"]["lesson_proposal"]["evidence_refs"]
            or draft["Lesson Learned"] != statement["lesson_summary"]
            or draft["What Happened"] != f"{statement['what_happened']} Diagnosis: {statement['root_cause']}"
            or draft["What To Do Next Time"] != statement["what_to_do_next_time"]
            or draft["Guardrail"] != statement["guardrail"]
            or not statement["positive_tasks"] or not statement["hard_negative_tasks"]):
        raise WriteBlocked("staged-review-unverified")
    return entry, statement, {"Area": statement["area"], "Supporting Cases": "; ".join(statement["supporting_cases"])}


def read_novel_qualification(event_key):
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest

    from .auto_publish import reviewed_entry_digest
    from .learning_connection import VerifiedNovelQualification

    policy, stage = _policy(), _staged(event_key)
    entry, statement, metadata = _reviewed(stage, policy)

    def requests(tasks):
        # The lesson's own learning type is a class every such task shares, so
        # only the case wording can tell a positive from a hard negative.
        return tuple(CodingKnowledgeRequest(
            task_reference=task["task"], ecosystem_hints=(_ECOSYSTEM,),
            capability_keywords=(entry["properties"]["Learning Type"].lower(), *task["keywords"]),
            canonical_rule_refs=(entry["properties"]["Source Link"],),
            specialized_knowledge_required=True) for task in tasks)

    return VerifiedNovelQualification(
        event_key, stage["assignment_id"], stage["repository"], stage["issue_number"], stage["pr_number"],
        stage["head_sha"], reviewed_entry_digest(entry), policy["source_id"], metadata,
        requests(statement["positive_tasks"]), requests(statement["hard_negative_tasks"]),
        # ``staged_create_entry`` admits only a review against the complete existing set.
        True)


def policy_is_current(policy_revision, source_id):
    try:
        policy = _policy()
        return (policy["policy_revision"], policy["source_id"]) == (policy_revision, source_id)
    except Exception:
        return False


def novel_policy_is_current(policy_revision, source_id, _digest):
    """The standing policy covers every reviewed lesson; the grant below binds the content."""
    return policy_is_current(policy_revision, source_id)


def novel_grant_is_current(event_key, stage, head, source_id, digest, policy_revision):
    """The policy authorizes one create of exactly the staged, independently reviewed content.

    ``head`` is the protected main head the caller binds to its configured
    main (``learning_connection._checked_grant``); this port has no expected
    main of its own, so it refuses a malformed head rather than granting
    under one, and reads the policy exactly once so a grant never mixes two
    policy states.
    """
    from .auto_publish import reviewed_entry_digest

    try:
        if type(head) is not str or _HEAD.fullmatch(head) is None:
            return False
        policy = _policy()
        if (policy["policy_revision"], policy["source_id"]) != (policy_revision, source_id):
            return False
        entry, _statement, metadata = _reviewed(stage, policy)
        content = {**entry, "properties": {**entry["properties"], **metadata}}
        return digest == reviewed_entry_digest(content) and _staged(event_key) == stage
    except Exception:
        return False


def load_publication_ports():
    return {"policy_is_current": policy_is_current, "novel_policy_is_current": novel_policy_is_current,
            "novel_grant_is_current": novel_grant_is_current,
            "read_novel_qualification": read_novel_qualification}
