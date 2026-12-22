"""Offline CKR6 lesson A/B manifest preparation and *untrusted* pair comparison.

This module DOES NOT execute arms, authenticate receipts, access private guidance,
verify QA, or establish causality. Only synthetic inputs belong in these CLI
arguments; command-line text is visible to the local process environment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from agent_memory_context_manager.lesson_impact import (
    ImpactPlan, ImpactRun, compare_lesson_pair, _validate_plan,
)

SCHEMA = "agent-os-ckr6-private-ab/v1"
MAX_JSON_BYTES = 1024 * 1024
_PRIVATE_REF = re.compile(r"ckr6/v1/issues/[1-9][0-9]*/requests/[1-9][0-9]*[.]json\Z")
_PLAN_FIELDS = (
    "base_sha", "task_sha256", "setup_sha256", "rubric_sha256",
    "lesson_id", "lesson_revision", "guidance_sha256",
)
_POLICIES = {
    "control": "experiment-only-withhold-designated-lesson",
    "lesson": "verify-private-record-before-model",
}
_MEASUREMENTS = ("end_to_end_tokens", "end_to_end_ms", "retries")
_OBSERVATION_FIELDS = (
    "run_id", "isolation_id", "guidance_observed",
    "delivered_guidance_sha256", "correct", "safe", *_MEASUREMENTS,
)
_SAFE_REASONS = frozenset({
    "task-empty", "experiment-input-invalid",
    "private-record-reference-required", "experiment-schema-mismatch",
    "experiment-token-accounting-mismatch", "experiment-plan-mismatch",
    "experiment-manifest-invalid", "experiment-observation-invalid",
    "experiment-input-file-invalid", "experiment-output-directory-untrusted",
    "experiment-manifest-exists", "experiment-manifest-write-failed",
    "experiment-file-read-failed", "experiment-file-oversized",
    "experiment-json-invalid", "experiment-comparison-invalid",
})


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _private_ref_valid(value: object) -> bool:
    return type(value) is str and _PRIVATE_REF.fullmatch(value) is not None


def prepare(*, base_sha, task, setup, rubric, lesson_id, lesson_revision,
            guidance_sha256, private_record_path):
    """Freeze synthetic pair identifiers without reading any private record."""
    if type(task) is not str or not task.strip():
        raise ValueError("task-empty")
    if any(type(x) is not str or not x.strip() for x in (setup, rubric)):
        raise ValueError("experiment-input-invalid")
    if not _private_ref_valid(private_record_path):
        raise ValueError("private-record-reference-required")
    # Hash exact UTF-8 bytes. Unicode normalization, whitespace and CRLF
    # conversion would change the identity and are intentionally NOT applied.
    plan = ImpactPlan(base_sha, _hash_text(task), _hash_text(setup),
                      _hash_text(rubric), lesson_id, lesson_revision,
                      guidance_sha256, "end-to-end-total")
    _validate_plan(plan)  # CKR4 canonical identity validator; no second selector.
    shared = {
        "schema": SCHEMA, **{key: getattr(plan, key) for key in _PLAN_FIELDS},
        "private_record_path": private_record_path,
        "token_accounting": plan.token_accounting,
        "execution_authorized": False,
        "provider_received": False,
    }
    return {
        arm: {**shared, "arm": arm, "guidance_policy": policy}
        for arm, policy in _POLICIES.items()
    }


def _manifest_pair(control: object, lesson: object) -> ImpactPlan:
    if type(control) is not dict or type(lesson) is not dict:
        raise ValueError("experiment-manifest-invalid")
    if control.get("schema") != SCHEMA or lesson.get("schema") != SCHEMA:
        raise ValueError("experiment-schema-mismatch")
    if (control.get("token_accounting") != "end-to-end-total"
            or lesson.get("token_accounting") != "end-to-end-total"):
        raise ValueError("experiment-token-accounting-mismatch")
    if any(key not in arm for arm in (control, lesson) for key in _PLAN_FIELDS):
        raise ValueError("experiment-plan-mismatch")
    if any(control[key] != lesson[key] for key in _PLAN_FIELDS):
        raise ValueError("experiment-plan-mismatch")
    try:
        plan = ImpactPlan(*(control[key] for key in _PLAN_FIELDS),
                          token_accounting="end-to-end-total")
        _validate_plan(plan)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("experiment-plan-mismatch") from None
    if (not _private_ref_valid(control.get("private_record_path"))
            or control.get("private_record_path") != lesson.get("private_record_path")):
        raise ValueError("experiment-manifest-invalid")
    for arm, record in (("control", control), ("lesson", lesson)):
        if (record.get("arm") != arm
                or record.get("guidance_policy") != _POLICIES[arm]
                or record.get("execution_authorized") is not False
                or record.get("provider_received") is not False):
            raise ValueError("experiment-manifest-invalid")
    # The opaque private path is a *reference*, never a read capability.
    # Both manifests carry it to bind one pair, including the withheld arm.
    return plan


def _project(record: dict, plan: ImpactPlan) -> ImpactRun:
    if any(key not in record for key in _OBSERVATION_FIELDS):
        raise ValueError("experiment-observation-invalid")
    if any(value is None for value in (record["run_id"],
                                       record["isolation_id"],
                                       record["guidance_observed"])):
        raise ValueError("experiment-observation-invalid")
    return ImpactRun(
        plan=plan, arm=record["arm"], run_id=record["run_id"],
        isolation_id=record["isolation_id"],
        guidance_observed=record["guidance_observed"],
        delivered_guidance_sha256=record["delivered_guidance_sha256"],
        correct=record["correct"], safe=record["safe"],
        agent_tokens=None, retrieval_tokens=None,
        end_to_end_ms=record["end_to_end_ms"],
        retries=record["retries"],
        end_to_end_tokens=record["end_to_end_tokens"],
    )


def compare_observations(control, lesson):
    """Describe one matched pair; never verify delivery, QA, or causality."""
    plan = _manifest_pair(control, lesson)
    try:
        result = compare_lesson_pair(_project(control, plan),
                                     _project(lesson, plan))
    except (TypeError, ValueError, KeyError, OverflowError):
        raise ValueError("experiment-comparison-invalid") from None
    # Explicit public identity permits provenance audits without exposing
    # private lesson text, the opaque path, or claimed provider credentials.
    return {
        "schema": SCHEMA,
        "classification": "untrusted-observation-comparison",
        "independent_qa": "not-verified",
        "causal_application_proven": False,
        "pair_identity": {
            **{field: getattr(plan, field) for field in _PLAN_FIELDS},
            "control_run_id": control["run_id"],
            "lesson_run_id": lesson["run_id"],
            "control_isolation_id": control["isolation_id"],
            "lesson_isolation_id": lesson["isolation_id"],
            "token_accounting": plan.token_accounting,
        },
        "quality": result.quality,
        "token_reduction": result.tokens.reduction,
        "elapsed_reduction": result.elapsed.reduction,
        "retry_reduction": result.retries.reduction,
    }


def _read_json_file(path: str) -> object:
    file = Path(path)
    try:
        if any(stat.S_ISLNK(os.lstat(parent).st_mode)
               for parent in (file, *file.parents)):
            raise ValueError("symlink")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(file, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("not regular")
            if not 0 < info.st_size <= MAX_JSON_BYTES:
                raise ValueError("size")
            with os.fdopen(fd, "rb") as source:
                fd = -1
                raw = source.read(MAX_JSON_BYTES + 1)
        finally:
            if fd >= 0:
                os.close(fd)
        if not 0 < len(raw) <= MAX_JSON_BYTES:
            raise ValueError("size")
    except (OSError, ValueError):
        raise ValueError("experiment-file-read-failed") from None

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def integer(text):
        if len(text) > 64:
            raise ValueError("integer oversized")
        return int(text)

    def reject_constant(_text):
        raise ValueError("non-finite constant")

    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_int=integer, parse_constant=reject_constant)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise ValueError("experiment-json-invalid") from None


def _safe_output_dir(path: str) -> Path:
    directory = Path(path)
    if not directory.is_absolute():
        raise ValueError("experiment-output-directory-untrusted")
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(stat.S_ISLNK(os.lstat(parent).st_mode)
               for parent in (directory, *directory.parents)):
            raise ValueError("symlink")
        info = os.lstat(directory)
        if (not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError("untrusted directory")
    except (OSError, ValueError):
        raise ValueError("experiment-output-directory-untrusted") from None
    return directory


def _write_pair(directory: Path, manifests: dict) -> None:
    """Create two private files exclusively; roll back on ordinary failure.

    Two separately named POSIX files cannot be atomically committed as a pair
    inside an existing directory. No success is printed before both close.
    """
    paths = [directory / (arm + ".json") for arm in ("control", "lesson")]
    if any(os.path.lexists(path) for path in paths):
        raise ValueError("experiment-manifest-exists")
    created = []
    try:
        for arm, destination in zip(("control", "lesson"), paths):
            flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
            fd = os.open(destination, flags, 0o600)
            created.append(destination)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(json.dumps(manifests[arm], indent=2,
                                        sort_keys=True, ensure_ascii=False,
                                        allow_nan=False) + "\n")
    except (OSError, ValueError):
        for path in created:
            try:
                path.unlink()
            except OSError:
                pass
        raise ValueError("experiment-manifest-write-failed") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    for name in ("base-sha", "task", "setup", "rubric", "lesson-id",
                 "lesson-revision", "guidance-sha256", "private-record-path"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--output-dir", required=True)
    c = sub.add_parser("compare")
    c.add_argument("--control", required=True)
    c.add_argument("--lesson", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            kw = {k: v for k, v in vars(args).items()
                  if k not in ("command", "output_dir")}
            manifests = prepare(**kw)
            _write_pair(_safe_output_dir(args.output_dir), manifests)
            output = {"status": "prepared-not-executed",
                      "arms": ["control", "lesson"]}
        else:
            output = compare_observations(_read_json_file(args.control),
                                          _read_json_file(args.lesson))
    except (ValueError, TypeError, OSError) as exc:
        reason = str(exc) if str(exc) in _SAFE_REASONS else "experiment-comparison-invalid"
        print(json.dumps({"status": "blocked", "reason": reason}, sort_keys=True))
        return 1
    print(json.dumps(output, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
