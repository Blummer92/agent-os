"""Read-only preflight for an independently provisioned persistent CKR6 Scheduler store.

This module does NOT create/format disks, mount volumes, initialize databases,
install host packages, provision Google Cloud resources, or activate the Scheduler.
It checks a fixed dedicated mount and the EXISTING SQLiteRepository schema.
A filesystem preflight cannot prove that storage survives a host restart.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat

MOUNT_PATH = Path("/var/lib/agent-os/ckr6-scheduler")
DB_PATH = MOUNT_PATH / "scheduler.sqlite"
SERVICE_ACCOUNT = "agent-os-scheduler"
_ALLOWED_FS = frozenset({"ext4", "xfs"})
_UUID = re.compile(r"UUID=[A-Za-z0-9-]{8,80}\Z", re.ASCII)
_SCHEMA = "agent-os.scheduler-host-storage-preflight/1"


@dataclass(frozen=True)
class StorageFacts:
    """Input facts for testing; in operations collect from the trusted host."""
    mount_is_exact: bool
    mount_fstype: str
    mount_read_write: bool
    fstab_uuid_binding: bool
    trusted_ancestors: bool
    mount_uid: int
    mount_mode: int
    database_uid: int
    database_mode: int
    service_uid: int
    process_uid: int
    database_regular: bool
    database_device_matches_mount: bool
    existing_scheduler_schema: bool


def assess(facts: StorageFacts) -> dict[str, object]:
    """Deterministic refusal. Passing is NOT execution or deployment approval."""
    if type(facts) is not StorageFacts:
        raise TypeError("storage-facts-invalid")
    checks = {
        "dedicated_mount": facts.mount_is_exact,
        "local_persistent_disk_filesystem": facts.mount_fstype in _ALLOWED_FS,
        "mount_read_write": facts.mount_read_write,
        "boot_mount_uuid_entry": facts.fstab_uuid_binding,
        "trusted_ancestor_chain": facts.trusted_ancestors,
        "unprivileged_service_account": type(facts.service_uid) is int and facts.service_uid > 0,
        "running_as_service_account": facts.process_uid == facts.service_uid,
        "private_mount_owner": facts.mount_uid == facts.service_uid,
        "private_mount_mode": facts.mount_mode == 0o700,
        "database_regular": facts.database_regular,
        "database_owner": facts.database_uid == facts.service_uid,
        "database_private_mode": facts.database_mode == 0o600,
        "database_on_dedicated_mount": facts.database_device_matches_mount,
        "existing_scheduler_schema": facts.existing_scheduler_schema,
    }
    # Protect against truthy non-booleans supplied by a bug or test fixture.
    checks = {key: value is True for key, value in checks.items()}
    failed = sorted(key for key, ok in checks.items() if not ok)
    report: dict[str, object] = {
        "schema": _SCHEMA,
        "store_path": str(DB_PATH),
        "mount_path": str(MOUNT_PATH),
        "checks": checks,
        "failed_checks": failed,
        "status": "filesystem-preflight-pass" if not failed else "blocked",
        "restart_persistence_verified": False,
        "cloud_resource_identity_verified": False,
        "independent_host_approval_verified": False,
        "github_oidc_access_verified": False,
        "cross_runner_claim_verified": False,
        "execution_authorized": False,
        "provider_invoked": False,
        "production_activated": False,
    }
    payload = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    report["evidence_sha256"] = hashlib.sha256(payload).hexdigest()
    return report


def _lstat(path: Path) -> os.stat_result:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode):
        raise ValueError("storage-symlink-refused")
    return metadata


def _trusted_ancestors() -> bool:
    for path in (Path("/"), Path("/var"), Path("/var/lib"), Path("/var/lib/agent-os")):
        try:
            info = _lstat(path)
        except (OSError, ValueError):
            return False
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            return False
    return True


def _read_mountinfo(path: Path, raw: str) -> tuple[bool, str, bool]:
    """Exact mountpoint only, never accept a parent/root filesystem by proxy."""
    matches = []
    for line in raw.splitlines():
        parts = line.split(" - ", 1)
        if len(parts) != 2:
            continue
        before, after = parts
        left, right = before.split(), after.split()
        if len(left) > 5 and len(right) >= 3 and left[4] == str(path):
            writable = ("rw" in left[5].split(",")
                        and "rw" in right[2].split(","))
            matches.append((right[0], writable))
    if len(matches) != 1:
        return False, "", False
    return True, matches[0][0], matches[0][1]


def _fstab_has_uuid(path: Path, fs: str, raw: str) -> bool:
    matches = []
    for line in raw.splitlines():
        fields = line.split("#", 1)[0].split()
        if len(fields) >= 4 and fields[1] == str(path):
            matches.append(fields)
    return (len(matches) == 1
            and _UUID.fullmatch(matches[0][0]) is not None
            and matches[0][2] == fs
            and "noauto" not in matches[0][3].split(",")
            and "ro" not in matches[0][3].split(","))


def _schema_exists(path: Path) -> bool:
    """No SQLiteRepository constructor: it would initialize/migrate the store."""
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            # Confirm the existing Scheduler's claim-bearing schema, not just
            # table names. Never run CREATE TABLE or schema migrations here.
            required = {
                "tasks": {
                    "id", "workflow_id", "owner", "action", "idempotency_key",
                    "status", "mode", "payload", "lease_lock",
                    "execution_claim_token", "approval_required",
                    "production_ready",
                },
                "workflows": {"workflow_id", "status", "mode"},
            }
            for name, fields in required.items():
                existing = {row[1] for row in db.execute(f"PRAGMA table_info({name})")}
                if not fields.issubset(existing):
                    return False
            return True
    except (OSError, sqlite3.Error):
        return False


def collect() -> StorageFacts:
    """Inspect only the fixed local host paths, without creating any state."""
    try:
        service_uid = pwd.getpwnam(SERVICE_ACCOUNT).pw_uid
        mount = _lstat(MOUNT_PATH)
        database = _lstat(DB_PATH)
        with open("/proc/self/mountinfo", "r", encoding="utf-8") as stream:
            mount_raw = stream.read(1024 * 1024 + 1)
        with open("/etc/fstab", "r", encoding="utf-8") as stream:
            fstab_raw = stream.read(1024 * 1024 + 1)
        if max(len(mount_raw), len(fstab_raw)) > 1024 * 1024:
            raise ValueError("storage-mount-evidence-oversized")
    except (KeyError, OSError, ValueError) as exc:
        raise ValueError("storage-source-unavailable") from exc
    exact, fs, writable = _read_mountinfo(MOUNT_PATH, mount_raw)
    return StorageFacts(
        mount_is_exact=exact and stat.S_ISDIR(mount.st_mode),
        mount_fstype=fs,
        mount_read_write=writable,
        fstab_uuid_binding=_fstab_has_uuid(MOUNT_PATH, fs, fstab_raw),
        trusted_ancestors=_trusted_ancestors(),
        mount_uid=mount.st_uid,
        mount_mode=stat.S_IMODE(mount.st_mode),
        database_uid=database.st_uid,
        database_mode=stat.S_IMODE(database.st_mode),
        service_uid=service_uid,
        process_uid=os.geteuid(),
        database_regular=stat.S_ISREG(database.st_mode),
        database_device_matches_mount=mount.st_dev == database.st_dev,
        existing_scheduler_schema=_schema_exists(DB_PATH),
    )


def main() -> int:
    """Only stdout output; no caller-selected filesystem write path."""
    try:
        report = assess(collect())
    except (OSError, ValueError, TypeError):
        print(json.dumps({
            "schema": _SCHEMA, "status": "blocked",
            "reason": "storage-source-unavailable",
            "execution_authorized": False, "production_activated": False,
        }, sort_keys=True))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "filesystem-preflight-pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
