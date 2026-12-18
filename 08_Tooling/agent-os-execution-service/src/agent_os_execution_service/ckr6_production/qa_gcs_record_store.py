"""Private cloud-object QA-v2 record store shared across isolated executions.

Use only from an independently protected host. Credential source is ADC on
that host, not an untrusted PR checkout or a GitHub Actions workflow. The
GCS bucket must be private, uniform-access and retention-locked; this code
never creates buckets, grants IAM, deletes or replaces objects, or signs QA.

The atomic generation-0 write is the *single* remote linearization point.
No query-then-create, local SQLite copy, or runner-local lock is authoritative.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .protected_state import ProtectedStateBlocked

_NAMESPACE = "agent-os/qa-v2/v1"
_BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,221}[a-z0-9]\Z")
_TASK = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_HEAD = re.compile(r"[a-f0-9]{40}\Z")
_MAX_BYTES = 64 * 1024


def _name(task: str, head: str) -> str:
    """Opaque task hash, exact head and fixed namespace prevent collisions."""
    if (type(task) is not str or _TASK.fullmatch(task) is None
            or type(head) is not str or _HEAD.fullmatch(head) is None):
        raise ProtectedStateBlocked("independent-qa-record-invalid")
    return f"{_NAMESPACE}/{hashlib.sha256(task.encode('utf-8')).hexdigest()}/{head}.json"


class GCSQARecordStore:
    """Create-once QA-v2 records in a single pre-provisioned protected bucket.

    Identical to ProtectedQARecordStore's put/get/bootstrap contract.
    The current QA-v2 verifier is still required to authenticate MAC, grant,
    run, job and exact head after the record is read. GCS is durable storage,
    not independent QA authority.
    """

    def __init__(self, bucket: Any, *, expected_bucket: str) -> None:
        if (type(expected_bucket) is not str
                or _BUCKET_NAME.fullmatch(expected_bucket) is None
                or getattr(bucket, "name", None) != expected_bucket):
            raise ProtectedStateBlocked("independent-qa-gcs-bucket-invalid")
        self._bucket = bucket

    @classmethod
    def from_bucket_name(cls, bucket_name: str) -> "GCSQARecordStore":
        """Use installed host ADC; never receive a token through task data."""
        if type(bucket_name) is not str or _BUCKET_NAME.fullmatch(bucket_name) is None:
            raise ProtectedStateBlocked("independent-qa-gcs-bucket-invalid")
        try:
            from google.cloud import storage
            bucket = storage.Client().get_bucket(bucket_name)
        except Exception:
            raise ProtectedStateBlocked("independent-qa-gcs-unavailable") from None
        result = cls(bucket, expected_bucket=bucket_name)
        result.bootstrap()
        return result

    def bootstrap(self) -> None:
        """Verify storage safety; NEVER create a bucket or change its policy."""
        try:
            policy = self._bucket.iam_configuration
            uniform = policy.uniform_bucket_level_access_enabled
            prevention = policy.public_access_prevention
            locked = self._bucket.retention_policy_locked
            retention = self._bucket.retention_period
        except Exception:
            raise ProtectedStateBlocked("independent-qa-gcs-policy-unavailable") from None
        if (uniform is not True or prevention != "enforced"
                or locked is not True or type(retention) is not int
                or retention < 365 * 86400):
            raise ProtectedStateBlocked("independent-qa-gcs-policy-untrusted")

    def _read(self, task: str, head: str) -> dict | None:
        self.bootstrap()
        name = _name(task, head)
        try:
            from google.api_core.exceptions import NotFound, PreconditionFailed
            blob = self._bucket.blob(name)
            try:
                blob.reload(timeout=30)
            except NotFound:
                return None
            generation = blob.generation
            size = blob.size
            if (type(generation) is not int or generation <= 0
                    or type(size) is not int or not 0 < size <= _MAX_BYTES):
                raise ProtectedStateBlocked("independent-qa-gcs-record-invalid")
            data = blob.download_as_bytes(if_generation_match=generation, timeout=30)
            if type(data) is not bytes or len(data) != size:
                raise ProtectedStateBlocked("independent-qa-gcs-record-invalid")
            blob.reload(timeout=30)
            if blob.generation != generation or blob.size != size:
                raise ProtectedStateBlocked("independent-qa-gcs-record-changed")
        except ProtectedStateBlocked:
            raise
        except Exception:
            # Includes 404 mid-read, 412 drift, expired creds, 5xx or a
            # transient disconnection: never reinterpret as "not stored".
            raise ProtectedStateBlocked("independent-qa-gcs-read-unavailable") from None

        def unique(pairs):
            keys = [key for key, _ in pairs]
            if len(keys) != len(set(keys)):
                raise ValueError("duplicate key")
            return dict(pairs)

        try:
            result = json.loads(data.decode("utf-8"), object_pairs_hook=unique,
                                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            from .qa_producer import _record_key
            stored_task, stored_head, encoded = _record_key(result)
            if (stored_task != task or stored_head != head
                    or encoded.encode("utf-8") != data):
                raise ValueError("record identity or canonical bytes differ")
        except (ValueError, TypeError, UnicodeError, ProtectedStateBlocked):
            raise ProtectedStateBlocked("independent-qa-gcs-record-invalid") from None
        return result

    def get(self, task_id: str, head_sha: str) -> dict | None:
        if (type(task_id) is not str or _TASK.fullmatch(task_id) is None
                or type(head_sha) is not str or _HEAD.fullmatch(head_sha) is None):
            return None
        return self._read(task_id, head_sha)

    def put(self, record: dict) -> bool:
        """Global create-once. An uncertain outcome MUST NOT be blindly retried."""
        from .qa_producer import _record_key
        task, head, encoded = _record_key(record)
        data = encoded.encode("utf-8")
        if len(data) > _MAX_BYTES:
            raise ProtectedStateBlocked("independent-qa-record-invalid")
        self.bootstrap()
        try:
            from google.api_core.exceptions import PreconditionFailed
            blob = self._bucket.blob(_name(task, head))
            # Generation 0 means the remote service only admits the FIRST
            # live record, atomically across independent clients/runners.
            blob.upload_from_string(
                data, content_type="application/json", if_generation_match=0,
                checksum="crc32c", timeout=30,
            )
        except PreconditionFailed:
            prior = self._read(task, head)
            if prior == record:
                return False
            raise ProtectedStateBlocked("independent-qa-record-conflict") from None
        except Exception:
            # Upload might have committed even when the response was lost.
            # Reconciliation can invoke put with the IDENTICAL signed record,
            # but this call never asserts success on an uncertain response.
            raise ProtectedStateBlocked("independent-qa-gcs-write-uncertain") from None
        if self._read(task, head) != record:
            raise ProtectedStateBlocked("independent-qa-gcs-readback-mismatch")
        return True


__all__ = ["GCSQARecordStore"]
