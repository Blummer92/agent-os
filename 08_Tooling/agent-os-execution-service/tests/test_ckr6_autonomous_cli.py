"""Trusted-host CLI contracts: kill switch, credential separation, inert owner record."""
import json

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli, protected_state
from agent_os_execution_service.ckr6_production.autonomous_dispatch import DispatchBlocked
from test_ckr6_autonomous_e2e import A, OWNER, PR, World, registered, world  # noqa: F401


@pytest.fixture
def proposal_file(tmp_path):
    approval = World().proposal()
    raw = {f: getattr(approval, f) for f in approval.__slots__}
    raw["allowed_paths"] = list(raw["allowed_paths"])
    path = tmp_path / "proposal.json"
    path.write_text(json.dumps(raw))
    return path, approval


def _keys(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    witness_dir = tmp_path / "witness"
    witness_dir.mkdir(mode=0o700)
    device = protected_state._device
    monkeypatch.setattr(protected_state, "_device",
                        lambda path: device(path) + (path == witness_dir))
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled", "AGENT_OS_CKR6_STATE_DIR": str(state),
           "AGENT_OS_CKR6_WITNESS_FILE": str(witness_dir / "commitments.db"),
           "GITHUB_TOKEN": "read", "AGENT_OS_CKR6_STATUS_TOKEN": "write",
           "AGENT_OS_CKR6_STATUS_WRITER": "writer[bot]", "AGENT_OS_CKR6_STATUS_WRITER_ID": "87000"}
    for name in ("APPROVAL", "RECEIPT"):
        key = tmp_path / f"{name.lower()}.key"
        key.write_bytes(name[0].encode() * 32)
        key.chmod(0o600)
        env[f"AGENT_OS_CKR6_{name}_KEY_FILE"] = str(key)
    return env


def test_owner_record_is_printed_not_posted(proposal_file, capsys):
    path, approval = proposal_file
    assert cli.main(["owner-record", "--proposal", str(path), "--owner", OWNER], env={}) == 0
    marker, record = capsys.readouterr().out.strip().split("\n")
    assert marker == "agent-os-execution-authorization/v1"
    assert json.loads(record)["authorization_id"] == approval.decision_id


def test_kill_switch_disables_every_runtime_command(tmp_path, capsys):
    for argv in (["bootstrap"], ["reconcile"], ["produce", "--pr", "1", "--run-id", "1", "--artifact", "x"]):
        assert cli.main(argv, env={"AGENT_OS_CKR6_AUTONOMY": "off"}) == 3


def test_group_readable_key_is_refused(tmp_path, monkeypatch, capsys):
    env = _keys(tmp_path, monkeypatch)
    (tmp_path / "receipt.key").chmod(0o640)
    assert cli.main(["reconcile"], env=env) == 4
    assert "untrusted" in capsys.readouterr().out


def test_producer_never_holds_status_writer_credential(tmp_path, monkeypatch):
    env = _keys(tmp_path, monkeypatch)
    service = cli.build_service(env, with_status_writer=False)
    with pytest.raises(DispatchBlocked, match="writer-identity-unavailable"):
        service.publish_status("a" * 40, "ctx", "success", "0" * 64)
    host = cli.build_service(env, with_status_writer=True)
    assert host._status is not host._transport

def test_autonomous_host_rejects_missing_and_shared_status_writer(tmp_path, monkeypatch):
    env = _keys(tmp_path, monkeypatch)
    env.pop("AGENT_OS_CKR6_STATUS_WRITER_ID")
    assert cli.build_service(env, with_status_writer=False)._writer_id is None
    with pytest.raises(cli.ConfigError, match="status_writer_id-invalid"):
        cli.build_service(env, with_status_writer=True)
    env.update(AGENT_OS_CKR6_STATUS_WRITER_ID="41898282")
    with pytest.raises(ValueError, match="writer-identity-invalid"):
        cli.build_service(env, with_status_writer=True)


def test_verify_completed_cli_uses_protected_service_without_writer(world, monkeypatch, capsys):
    registered(world)
    world.cycle()

    def build(_env, *, with_status_writer, verify_status_writer):
        assert not with_status_writer
        assert verify_status_writer
        return world.host

    monkeypatch.setattr(cli, "build_service", build)
    before = list(world.gh.writes)
    assert cli.main(["verify-completed", "--pr", str(PR), "--head", A],
                    env={"AGENT_OS_CKR6_AUTONOMY": "enabled"}) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "protected-completion-verified"
    assert result["head_sha"] == A
    assert result["execution_authorized"] is False
    assert result["merge_authorized"] is False
    assert world.gh.writes == before


def test_protected_verifier_config_requires_writer_identity_but_not_write_credential(tmp_path, monkeypatch):
    class ReadOnlyConfig(dict):
        def get(self, name, *args):
            assert name != "AGENT_OS_CKR6_STATUS_TOKEN"
            return super().get(name, *args)

    env = ReadOnlyConfig(_keys(tmp_path, monkeypatch))
    service = cli.build_service(env, with_status_writer=False, verify_status_writer=True)
    assert service._writer_id == 87000
    with pytest.raises(cli.GitHubTransportError, match="github-status-credential-not-provided"):
        service.publish_status(A, "agent-os/ckr6-direct-aggregate", "success", "0" * 64)
    env.pop("AGENT_OS_CKR6_STATUS_WRITER_ID")
    with pytest.raises(cli.ConfigError, match="status_writer_id-invalid"):
        cli.build_service(env, with_status_writer=False, verify_status_writer=True)


def test_trusted_cli_requires_witness_even_for_read_only_proof(tmp_path, monkeypatch, capsys):
    env = _keys(tmp_path, monkeypatch)
    env.pop("AGENT_OS_CKR6_WITNESS_FILE")
    assert cli.main(["verify-completed", "--pr", str(PR), "--head", A], env=env) == 4
    assert json.loads(capsys.readouterr().out)["reason"] == "ckr6-protected-witness-configuration-required"


def test_bootstrap_does_not_reseed_existing_runtime_state(tmp_path, monkeypatch, capsys):
    from pathlib import Path

    env = _keys(tmp_path, monkeypatch)
    assert cli.main(["bootstrap"], env=env) == 0
    capsys.readouterr()
    witness = Path(env["AGENT_OS_CKR6_WITNESS_FILE"])
    witness.unlink()
    assert cli.main(["bootstrap"], env=env) == 4
    assert json.loads(capsys.readouterr().out)["reason"] == "ckr6-protected-existing-state"
    assert not witness.exists()
