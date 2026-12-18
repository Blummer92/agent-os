"""Option B host preflight: positive and negative storage-identity controls."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import sqlite3

import pytest

from scripts.agent_os_scheduler_host_storage_preflight import (
    MOUNT_PATH, DB_PATH, StorageFacts, assess, _fstab_has_uuid,
    _read_mountinfo, _schema_exists,
)


def good() -> StorageFacts:
    return StorageFacts(
        mount_is_exact=True, mount_fstype="ext4", mount_read_write=True,
        fstab_uuid_binding=True,
        trusted_ancestors=True, mount_uid=1001, mount_mode=0o700,
        database_uid=1001, database_mode=0o600, service_uid=1001,
        process_uid=1001, database_regular=True, database_device_matches_mount=True,
        existing_scheduler_schema=True,
    )


def test_positive_preflight_still_does_not_authorize_execution():
    result = assess(good())
    assert result["status"] == "filesystem-preflight-pass"
    assert result["failed_checks"] == []
    for key in (
        "restart_persistence_verified", "cloud_resource_identity_verified",
        "independent_host_approval_verified", "github_oidc_access_verified",
        "cross_runner_claim_verified", "execution_authorized",
        "provider_invoked", "production_activated",
    ):
        assert result[key] is False
    digest = result.pop("evidence_sha256")
    raw = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    assert digest == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize(("field", "bad"), [
    ("mount_is_exact", False),
    ("mount_read_write", False),
    ("process_uid", 0),
    ("mount_fstype", "tmpfs"),
    ("mount_fstype", "overlay"),
    ("mount_fstype", "nfs"),
    ("fstab_uuid_binding", False),
    ("trusted_ancestors", False),
    ("mount_uid", 0),
    ("mount_mode", 0o755),
    ("mount_mode", 0o770),
    ("database_uid", 0),
    ("database_mode", 0o644),
    ("database_mode", 0o777),
    ("service_uid", 0),
    ("database_regular", False),
    ("database_device_matches_mount", False),
    ("existing_scheduler_schema", False),
])
def test_unsafe_storage_never_passes(field, bad):
    output = assess(replace(good(), **{field: bad}))
    assert output["status"] == "blocked"
    assert output["failed_checks"]
    assert output["execution_authorized"] is False


def test_explicit_mountinfo_only_not_root_or_parent_mount():
    root_only = "12 1 8:1 / / rw,relatime - ext4 /dev/vda1 rw\n"
    assert _read_mountinfo(MOUNT_PATH, root_only) == (False, "", False)
    disk = f"13 12 8:2 / {MOUNT_PATH} rw - ext4 /dev/vdb rw\n"
    assert _read_mountinfo(MOUNT_PATH, root_only + disk) == (True, "ext4", True)
    assert _read_mountinfo(MOUNT_PATH, disk + disk) == (False, "", False)


@pytest.mark.parametrize(("fstab", "pass_expected"), [
    (f"UUID=12345678-1234-1234-1234-123456789abc {MOUNT_PATH} ext4 defaults,nofail 0 2\n", True),
    (f"/dev/sdb {MOUNT_PATH} ext4 defaults 0 2\n", False),
    (f"UUID=12345678-1234-1234-1234-123456789abc {MOUNT_PATH} ext4 noauto 0 2\n", False),
    (f"UUID=12345678-1234-1234-1234-123456789abc {MOUNT_PATH} ext4 ro 0 2\n", False),
    (f"UUID=12345678-1234-1234-1234-123456789abc {MOUNT_PATH} xfs defaults 0 2\n", False),
    (f"UUID=12345678-1234-1234-1234-123456789abc /tmp ext4 defaults 0 2\n", False),
    ("", False),
])
def test_fstab_requires_exact_persistent_uuid_mount(fstab, pass_expected):
    assert _fstab_has_uuid(MOUNT_PATH, "ext4", fstab) is pass_expected


def test_readonly_mount_does_not_pass(tmp_path):
    mount = f"13 12 8:2 / {MOUNT_PATH} ro - ext4 /dev/vdb ro\n"
    assert _read_mountinfo(MOUNT_PATH, mount) == (True, "ext4", False)


def test_duplicate_fstab_target_refuses():
    row = f"UUID=12345678-1234-1234-1234-123456789abc {MOUNT_PATH} ext4 defaults 0 2"
    assert _fstab_has_uuid(MOUNT_PATH, "ext4", row + "\n" + row) is False


def test_database_reader_does_not_initialize_missing_file(tmp_path):
    path = tmp_path / "absent.sqlite"
    assert _schema_exists(path) is False
    assert not path.exists()


def test_database_reader_requires_original_scheduler_schema(tmp_path):
    path = tmp_path / "db.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE unrelated(name TEXT)")
    assert _schema_exists(path) is False
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE tasks(id TEXT)")
        db.execute("CREATE TABLE workflows(id TEXT)")
    # Mere table names are insufficient evidence of canonical claim columns.
    assert _schema_exists(path) is False
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE tasks")
        db.execute("DROP TABLE workflows")
        db.execute(
            "CREATE TABLE tasks(id TEXT, workflow_id TEXT, owner TEXT, "
            "action TEXT, idempotency_key TEXT, status TEXT, mode TEXT, "
            "payload TEXT, lease_lock TEXT, execution_claim_token TEXT, "
            "approval_required INTEGER, production_ready INTEGER)"
        )
        db.execute("CREATE TABLE workflows(workflow_id TEXT, status TEXT, mode TEXT)")
    assert _schema_exists(path) is True


def test_storage_facts_exact_type_required():
    with pytest.raises(TypeError):
        assess({"mount_is_exact": True})


def test_fixed_storage_paths_are_not_caller_selected():
    assert str(MOUNT_PATH) == "/var/lib/agent-os/ckr6-scheduler"
    assert str(DB_PATH) == "/var/lib/agent-os/ckr6-scheduler/scheduler.sqlite"



def test_cli_emits_stdout_only_never_creates_a_file(monkeypatch, capsys, tmp_path):
    import scripts.agent_os_scheduler_host_storage_preflight as mod
    monkeypatch.setattr(mod, "collect", good)
    before = tuple(tmp_path.iterdir())
    assert mod.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "filesystem-preflight-pass"
    assert payload["execution_authorized"] is False
    assert tuple(tmp_path.iterdir()) == before


def test_cli_refuses_when_host_storage_is_absent(monkeypatch, capsys):
    import scripts.agent_os_scheduler_host_storage_preflight as mod

    def absent():
        raise ValueError("storage-source-unavailable")

    monkeypatch.setattr(mod, "collect", absent)
    assert mod.main() == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "blocked"
    assert payload["production_activated"] is False
