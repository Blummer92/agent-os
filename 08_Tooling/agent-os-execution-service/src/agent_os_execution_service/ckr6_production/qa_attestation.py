"""Fail-closed protected reader for independently signed QA outcome evidence.

This is a host-side verification adapter, not a QA executor, authorization
grant, publisher, or deployment. An independent QA service (not a coding
worker) must own the signing secret, persist the original signed record, and
expose a separate protected GitHub run/job readback port.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import hmac
import json
import re
from typing import Any

from .learning import VerifiedEngineeringOutcome


_SCHEMA = "agent-os-independent-qa-v1"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAC = re.compile(r"[0-9a-f]{64}\Z")
_EVENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_MAX_BYTES = 32 * 1024
_FIELDS = frozenset({
    "schema_version", "assignment_id", "repository", "issue_number",
    "pr_number", "head_sha", "event_id", "qa_workflow_id", "qa_run_id",
    "qa_run_attempt", "qa_job_id", "candidate",
})


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _text(value: object, maximum: int = 256) -> bool:
    return type(value) is str and 0 < len(value) <= maximum and bool(value.strip())


class AuthenticatedQAOutcomeReader:
    """A trusted-host read port verifying independent QA evidence at the live PR head.

    The record reader, live GitHub readbacks, and secret are installed outside
    the PR checkout by the protected host. None may come from a task payload,
    coding-worker result, or GitHub comment. HMAC authenticates the separate QA
    issuer, while run/job readbacks establish its exact successful workflow.
    """

    def __init__(
        self, *,
        read_signed_record: Callable[[str], object],
        read_run: Callable[[int], object],
        read_job: Callable[[int], object],
        read_current_head: Callable[[int], str],
        qa_key: bytes,
        trusted_workflow_id: int,
        trusted_job_name: str,
        expected_repository: str,
    ) -> None:
        if (not all(callable(x) for x in
                    (read_signed_record, read_run, read_job, read_current_head))
                or type(qa_key) is not bytes or len(qa_key) < 32
                or not _positive(trusted_workflow_id)
                or not _text(trusted_job_name)
                or not _text(expected_repository)):
            raise ValueError("independent-qa-source-unconfigured")
        self._record = read_signed_record
        self._run = read_run
        self._job = read_job
        self._head = read_current_head
        self._key = qa_key
        self._workflow_id = trusted_workflow_id
        self._job_name = trusted_job_name
        self._repository = expected_repository

    def __call__(self, task_id: str) -> VerifiedEngineeringOutcome | None:
        """Return only independently authenticated evidence; never a guessed pass."""
        if not _text(task_id):
            return None
        try:
            signed = self._record(task_id)
            if (type(signed) is not dict or set(signed) != {"payload", "mac"}
                    or type(signed["payload"]) is not dict
                    or set(signed["payload"]) != _FIELDS
                    or type(signed["mac"]) is not str
                    or _MAC.fullmatch(signed["mac"]) is None):
                return None
            payload = signed["payload"]
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            if len(encoded) > _MAX_BYTES:
                return None
            expected_mac = hmac.new(self._key, encoded, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signed["mac"], expected_mac):
                return None
            if (payload["schema_version"] != _SCHEMA
                    or payload["assignment_id"] != task_id
                    or payload["repository"] != self._repository
                    or not _positive(payload["issue_number"])
                    or not _positive(payload["pr_number"])
                    or type(payload["head_sha"]) is not str
                    or _SHA.fullmatch(payload["head_sha"]) is None
                    or type(payload["event_id"]) is not str
                    or _EVENT.fullmatch(payload["event_id"]) is None
                    or payload["qa_workflow_id"] != self._workflow_id
                    or not all(_positive(payload[k]) for k in (
                        "qa_run_id", "qa_run_attempt", "qa_job_id"))
                    or type(payload["candidate"]) is not dict):
                return None
            ref = (f"https://github.com/{self._repository}/pull/"
                   f"{payload['pr_number']}/commits/{payload['head_sha']}")
            if (type(payload["candidate"].get("evidence_refs")) is not list
                    or ref not in payload["candidate"]["evidence_refs"]):
                return None
            if self._head(payload["pr_number"]) != payload["head_sha"]:
                return None
            run = self._run(payload["qa_run_id"])
            job = self._job(payload["qa_job_id"])
            if (not isinstance(run, Mapping) or not isinstance(job, Mapping)
                    or run.get("id") != payload["qa_run_id"]
                    or run.get("workflow_id") != self._workflow_id
                    or run.get("run_attempt") != payload["qa_run_attempt"]
                    or run.get("head_sha") != payload["head_sha"]
                    or run.get("repository") != self._repository
                    or run.get("status") != "completed"
                    or run.get("conclusion") != "success"
                    or job.get("id") != payload["qa_job_id"]
                    or job.get("run_id") != payload["qa_run_id"]
                    or job.get("name") != self._job_name
                    or job.get("status") != "completed"
                    or job.get("conclusion") != "success"):
                return None
            # Recheck currentness and immutable record before returning evidence
            # to the intake, which re-reads it again before durable staging.
            if (self._head(payload["pr_number"]) != payload["head_sha"]
                    or self._record(task_id) != signed):
                return None
            return VerifiedEngineeringOutcome(
                assignment_id=task_id, repository=self._repository,
                issue_number=payload["issue_number"], pr_number=payload["pr_number"],
                head_sha=payload["head_sha"], event_id=payload["event_id"],
                candidate=payload["candidate"],
            )
        except (Exception,):
            # Including readback failures and malformed provider data. No
            # worker-controlled detail is allowed across the learning seam.
            return None


def qa_outcome_schema_version() -> str:
    return _SCHEMA


__all__ = ["AuthenticatedQAOutcomeReader", "qa_outcome_schema_version"]
