"""Secret-free admission, then one separately authorized write/readback."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

# Only known developer-authored reasons may reach public receipts. Share the
# sanitizer's complete finite vocabulary (single owner, no dual maintenance)
# so known admission / lesson-approval / live-construction refusals raised
# outside writer.execute() survive instead of collapsing to
# "bounded-request-unavailable"; unknown codes still fail closed to it.
from .sanitize_receipt import REASONS as _ADMISSION_REASONS
from .sanitize_receipt import STATES as _WRITER_STATES
from .sanitize_receipt import VERIFY_REASONS as _VERIFY_REASONS
from .sanitize_receipt import VERIFY_STATES as _VERIFY_STATES


def parse_table_args(description, arguments, argv):
    parser = argparse.ArgumentParser(description=description)
    pairs = arguments.items() if type(arguments) is dict else arguments
    [parser.add_argument(flag, **options) for flag, options in pairs]
    return parser.parse_args(argv)


def _bounded_reason(exc: WriteBlocked) -> str:
    code = exc.args[0] if len(exc.args) == 1 else None
    return code if type(code) is str and code in _ADMISSION_REASONS else "bounded-request-unavailable"


def _save_receipt(path: Path, value: dict) -> bool:
    # Serialize first: a non-serializable receipt (TypeError/ValueError)
    # fails closed exactly like an I/O error, never crashes after a write.
    try:
        payload = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Unique O_EXCL temp file (mode 0o600) in the same directory: a
        # pre-planted symlink at a predictable .tmp name is never followed,
        # and a killed process never leaves a partially overwritten receipt.
        fd, pending = tempfile.mkstemp(
            dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    except (OSError, TypeError, ValueError):
        return False
    try:
        with os.fdopen(fd, "wb") as sink:
            sink.write(payload)
            sink.flush()
            os.fsync(sink.fileno())
        os.replace(pending, path)
    except OSError:
        try:
            os.unlink(pending)
        except OSError:
            pass
        return False
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        return False
    return True


def _unverified(reason: str) -> dict:
    return {
        "status": "unverified", "reason_code": reason,
        "independent_readback_verified": False,
        "persisted_state_verified": False, "write_causality_established": False,
        "read_performed": False, "verification_write_performed": False,
        "publication_authorized": False, "activation_authorized": False,
    }

from .admission import MAX_EVENT_BYTES, WriteBlocked, admit, verify_current_request


_ARGUMENTS = {
    "--phase": {"choices": ("admit", "execute"), "required": True},
    "--event": {"type": Path, "required": True},
    "--output": {"type": Path, "required": True},
}


def main(argv: list[str] | None = None) -> int:
    args = parse_table_args(__doc__, _ARGUMENTS, argv)
    # No reason_code placeholder: every return path sets it explicitly
    # (admit success, provisional, candidate, or a handler below).
    result = {"request_id": None, "status": "blocked",
              "write_attempts": 0, "readback_verified": False}
    admitted_request_id = None
    approved_draft = None
    phase = "transport"
    context = {}
    try:
        with args.event.open("rb") as source:
            raw = source.read(MAX_EVENT_BYTES + 1)
        if len(raw) > MAX_EVENT_BYTES:
            raise WriteBlocked("event-byte-bound-exceeded")
        try:
            event = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise WriteBlocked("event-invalid-json") from exc
        except UnicodeDecodeError as exc:
            raise WriteBlocked("event-invalid-encoding") from exc
        if type(event) is not dict:
            raise WriteBlocked("event-invalid-structure")
        phase = "admission"
        context = dict(event_name=os.environ.get("GITHUB_EVENT_NAME", ""),
                       ref=os.environ.get("GITHUB_REF", ""),
                       workflow_ref=os.environ.get("GITHUB_WORKFLOW_REF", ""),
                       run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""))
        if (context["event_name"] == "issue_comment"
                and event.get("issue", {}).get("pull_request") is not None
                and args.phase == "execute"):
            from .lesson_approval import _pull
            if _pull(event["issue"]["number"]).get("merged") is not True:
                raise WriteBlocked("lesson-pr-not-merged")
        request = admit(event, **context)
        admitted_request_id = request.request_id
        result["request_id"] = request.request_id
        if args.phase == "admit":
            # Owner approval before merge is pending, never a failed write.
            if (context["event_name"] == "issue_comment"
                    and event.get("issue", {}).get("pull_request") is not None
                    and request.request_id.startswith("pr-lesson-")):
                from .lesson_approval import _pull
                if _pull(request.issue_number).get("merged") is not True:
                    result.update(status="pending", reason_code="lesson-pr-not-merged",
                                  comment_id=request.comment_id, stage="admission")
                else:
                    result.update(status="admitted", reason_code="explicit-bounded-owner-request",
                                  comment_id=request.comment_id, stage="admission")
            else:
                result.update(status="admitted", reason_code="explicit-bounded-owner-request",
                              comment_id=request.comment_id, stage="admission")
        else:
            phase = "current-request"
            verify_current_request(event, request, context=context)
            from .lesson_approval import approved_lesson
            from .live import LiveLessonsClient, ProtectedNovelLessonsClient
            from .writer import execute
            approved_draft = approved_lesson(request.request_id)
            if approved_draft is None:
                client, approval = LiveLessonsClient(request.request_id), {}
            else:
                client = ProtectedNovelLessonsClient(
                    request.request_id, approved_draft,
                    reservation_token=os.environ.get("GITHUB_TOKEN", ""),
                    reservation_sha=os.environ.get("GITHUB_SHA", ""))
                approval = {"approved_draft": approved_draft,
                            "recheck_approval": lambda: approved_lesson(request.request_id)}
            # A credential-bearing execution can terminate abruptly after the
            # remote mutation. Persist a fail-closed provisional receipt BEFORE
            # invoking the writer; never fall back to "admitted, zero writes".
            # readback_verified stays False from the initial receipt; the
            # provisional snapshot tests pin the exact dict.
            result.update(status="uncertain", reason_code="execution-incomplete",
                          comment_id=request.comment_id, write_attempts=1,
                          stage="current-request")
            if not _save_receipt(args.output, result):
                return 1  # No write if the provisional receipt cannot be stored.
            phase = "execution"
            candidate = execute(request, client, **approval)
            # B-5: a malformed candidate shape after a possible write is an
            # uncertain outcome, never a crash. Extra fields (page_id,
            # lesson_id, revision, ...) pass through untouched.
            if (type(candidate) is not dict
                    or type(candidate.get("status")) is not str
                    or candidate.get("status") not in _WRITER_STATES
                    or type(candidate.get("request_id")) is not str
                    or candidate.get("reason_code") not in _ADMISSION_REASONS
                    or type(candidate.get("write_attempts")) is not int
                    or type(candidate.get("readback_verified")) is not bool):
                # Keep the provisional uncertain receipt; only the stage
                # advances to execution.
                result["stage"] = "execution"
            else:
                result = candidate
                result["stage"] = "execution"
    # Handlers only set reason/stage: before execution the receipt is the
    # blocked zero-attempt initial dict, and during execution it is the
    # provisional uncertain one-attempt receipt, so no status repair is
    # needed here. admitted_request_id is likewise left as-is: the
    # verification gate below only calls the verifier for a persisted /
    # unchanged candidate bound to it, which no handler path can produce.
    except WriteBlocked as exc:
        if (args.phase == "admit" and context.get("event_name") == "pull_request"
                and str(exc) == "lesson-approval-missing"):
            result["status"] = "skipped"
        result["reason_code"] = _bounded_reason(exc)
        result["stage"] = phase
    except OSError:
        result["reason_code"] = "event-unreadable" if phase == "transport" else "bounded-request-unavailable"
        result["stage"] = phase
    except Exception:
        result["reason_code"] = "bounded-request-unavailable"
        result["stage"] = phase
    # This read-only second GET stays inside the SINGLE credential-bearing
    # execute step. A failure never retries the original mutation.
    verification = None
    if args.phase == "execute":
        from .verify_live_write import verify_persisted_write

        def live_client(request_id: str):
            from .live import LiveLessonsClient
            return LiveLessonsClient(request_id)

        if (result.get("status") in ("persisted", "unchanged")
                and admitted_request_id is not None
                and result.get("request_id") == admitted_request_id):
            try:
                # require_independent_read: an unchanged receipt must be
                # confirmed by an actual independent GET, not the writer's
                # own no-read self-attestation (B-2). It does not impose
                # the dormant/reader-compatible gates, which unchanged
                # catalog or approved-draft lessons may not satisfy.
                verify_kwargs = {"expected_request_id": admitted_request_id,
                                 "require_independent_read": True}
                if approved_draft is not None:
                    verify_kwargs["approved_draft"] = approved_draft
                raw_verification = verify_persisted_write(
                    result, live_client, **verify_kwargs)
            except Exception:
                verification = _unverified("independent-verifier-unavailable")
            else:
                # B-5: a malformed verifier shape is unverified, never a
                # crash and never a success claim.
                if (type(raw_verification) is not dict
                        or type(raw_verification.get("status")) is not str
                        or raw_verification.get("status") not in _VERIFY_STATES
                        or raw_verification.get("reason_code") not in _VERIFY_REASONS
                        or type(raw_verification.get("persisted_state_verified")) is not bool
                        or type(raw_verification.get("read_performed")) is not bool):
                    verification = _unverified("independent-verifier-unavailable")
                else:
                    verification = raw_verification
        else:
            verification = _unverified(
                "writer-request-binding-mismatch"
                if result.get("status") in ("persisted", "unchanged")
                else "writer-did-not-confirm-persistence"
            )
        # Bind the verification record to the admitted request so the
        # sanitizer can reject a stale/forged pair (B-2). This overwrites
        # any verifier-supplied value with the admitted identity.
        verification["request_id"] = admitted_request_id
    if verification is not None and not _save_receipt(args.output.with_name("verification.json"), verification):
        return 1
    if not _save_receipt(args.output, result):
        return 1
    if args.phase == "admit":
        return 0 if result["status"] in ("admitted", "pending", "skipped") else 1
    # Exit 0 requires the same independently-read success pair the
    # sanitizer certifies: persisted needs the persisted-state flag and an
    # actual read; unchanged needs an independent reused-state read, not
    # writer self-attestation.
    return 0 if (
        (result["status"] == "persisted"
         and verification["status"] == "verified-current-state"
         and verification["persisted_state_verified"] is True
         and verification["read_performed"] is True
         and result["write_attempts"] == 1
         and result["readback_verified"] is True
         and result["reason_code"] == "exact-canonical-readback-confirmed"
         and verification["reason_code"] in (
             "independent-exact-canonical-state-confirmed",
             "independent-active-readback-and-cases-confirmed"))
        or (result["status"] == "unchanged"
            and verification["status"] == "no-new-write"
            and verification["read_performed"] is True
            and verification["reason_code"] == "independent-reused-state-confirmed"
            and result["write_attempts"] == 0
            and result["readback_verified"] is True
            and result["reason_code"] in (
                "identical-canonical-content", "direct-duplicate-reused"))
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
