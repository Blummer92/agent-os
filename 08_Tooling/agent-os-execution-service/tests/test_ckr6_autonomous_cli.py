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
    for argv in (["bootstrap"], ["reconcile"], ["receive-webhook", "--event", "event.json", "--signature", "sha256=" + "0" * 64], ["produce", "--pr", "1", "--run-id", "1", "--artifact", "x"]):
        assert cli.main(argv, env={"AGENT_OS_CKR6_AUTONOMY": "off"}) == 3



def test_register_dispatches_initial_head_without_second_owner_command(
    world, proposal_file, monkeypatch, capsys,
):
    path, approval = proposal_file
    world.authorize(approval)
    monkeypatch.setattr(cli, "build_service", lambda *_a, **_k: world.host)
    assert cli.main(
        ["register", "--proposal", str(path)],
        env={"AGENT_OS_CKR6_AUTONOMY": "enabled"},
    ) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["state"] == "registered"
    assert response["head_sha"] == A
    assert response["ckr6_head_state"] == "producer-dispatched"
    assert response["ckr6_head_sha"] == A
    assert world.gh.dispatches == [{"ref": "main", "inputs": {"pr_number": str(PR)}}]
    assert len(world.gh.comments) == 1  # original verified grant only
    assert world.host.reconcile_registered_pr(PR).state == "idle"
    assert len(world.gh.dispatches) == 1


def test_register_without_owner_record_never_dispatches(
    world, proposal_file, monkeypatch, capsys,
):
    path, _ = proposal_file
    monkeypatch.setattr(cli, "build_service", lambda *_a, **_k: world.host)
    assert cli.main(
        ["register", "--proposal", str(path)],
        env={"AGENT_OS_CKR6_AUTONOMY": "enabled"},
    ) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "blocked"
    assert world.gh.dispatches == [] and world.store.active_targets() == ()


def test_authenticated_webhook_cli_wakes_existing_live_head(
    world, tmp_path, monkeypatch, capsys,
):
    from test_ckr6_autonomous_wake import webhook, sign, SECRET
    import json as _json

    approval = world.proposal()
    world.authorize(approval)
    world.host.register(approval)
    payload = webhook(sha="d" * 40)  # untrusted event SHA, live PR is A
    event = tmp_path / "event.json"
    event.write_bytes(payload)
    key = tmp_path / "webhook.key"
    key.write_bytes(SECRET)
    key.chmod(0o600)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled",
           "AGENT_OS_CKR6_WEBHOOK_SECRET_FILE": str(key)}
    monkeypatch.setattr(cli, "build_service", lambda *_a, **_k: world.host)
    args = ["receive-webhook", "--event", str(event), "--signature", sign(payload)]
    assert cli.main(args, env=env) == 0
    receipt = _json.loads(capsys.readouterr().out)
    assert receipt["state"] == "queued" and receipt["head_sha"] == A
    assert len(world.gh.dispatches) == 1
    assert cli.main(args, env=env) == 0
    capsys.readouterr()
    assert len(world.gh.dispatches) == 1


def test_webhook_cli_rejects_forgery_and_missing_secret(
    world, tmp_path, monkeypatch, capsys,
):
    from test_ckr6_autonomous_wake import webhook, sign, SECRET

    approval = world.proposal()
    world.authorize(approval)
    world.host.register(approval)
    event = tmp_path / "event.json"
    body = webhook()
    event.write_bytes(body)
    key = tmp_path / "webhook.key"
    key.write_bytes(SECRET)
    key.chmod(0o600)
    monkeypatch.setattr(cli, "build_service", lambda *_a, **_k: world.host)
    args = ["receive-webhook", "--event", str(event),
            "--signature", sign(webhook(sha="e" * 40))]
    assert cli.main(args, env={"AGENT_OS_CKR6_AUTONOMY": "enabled",
                               "AGENT_OS_CKR6_WEBHOOK_SECRET_FILE": str(key)}) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "ckr6-wake-unauthenticated"
    assert not world.gh.dispatches
    assert cli.main(args, env={"AGENT_OS_CKR6_AUTONOMY": "enabled"}) == 4
    assert json.loads(capsys.readouterr().out)["state"] == "config-invalid"
    assert not world.gh.dispatches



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


def test_reconcile_intake_one_approval_and_repeat(world, monkeypatch, capsys):
    """One owner grant enrolls and advances the existing durable queue once."""
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    approval = world.proposal()
    world.authorize(approval)
    monkeypatch.setattr(protected, '_load_protected_host', lambda: SimpleNamespace(
        list_autonomous_intake_proposals=lambda: (approval,)))
    monkeypatch.setattr(cli, 'build_service', lambda *_a, **_k: world.host)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled", "AGENT_OS_CKR6_INTAKE": "enabled"}
    assert cli.main(["reconcile"], env=env) == 0
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert [row["state"] for row in rows] == ["registered", "producer-dispatched"]
    assert len(world.gh.dispatches) == 1 and len(world.gh.comments) == 1
    assert cli.main(["reconcile"], env=env) == 0
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert [row["state"] for row in rows] == ["already-registered", "idle"]
    assert len(world.gh.dispatches) == 1 and len(world.gh.comments) == 1


def test_reconcile_intake_absent_owner_never_registers(world, monkeypatch, capsys):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    approval = world.proposal()
    monkeypatch.setattr(protected, '_load_protected_host', lambda: SimpleNamespace(
        list_autonomous_intake_proposals=lambda: (approval,)))
    monkeypatch.setattr(cli, 'build_service', lambda *_a, **_k: world.host)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled", "AGENT_OS_CKR6_INTAKE": "enabled"}
    assert cli.main(["reconcile"], env=env) == 1
    row = json.loads(capsys.readouterr().out)
    assert row["state"] == "blocked"
    assert world.gh.dispatches == [] and world.store.active_targets() == ()


def test_reconcile_intake_revoked_owner_does_not_advance(world, monkeypatch, capsys):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    approval = world.proposal()
    world.authorize(approval)
    world.host.reconcile_owner_intake(approval)
    world.authorize(approval, active=False)
    monkeypatch.setattr(protected, '_load_protected_host', lambda: SimpleNamespace(
        list_autonomous_intake_proposals=lambda: (approval,)))
    monkeypatch.setattr(cli, 'build_service', lambda *_a, **_k: world.host)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled", "AGENT_OS_CKR6_INTAKE": "enabled"}
    assert cli.main(["reconcile"], env=env) == 1
    row = json.loads(capsys.readouterr().out)
    assert row["state"] == "blocked" and world.gh.dispatches == []


def test_reconcile_intake_refuses_invalid_or_missing_host_inventory(world, monkeypatch):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    monkeypatch.setattr(protected, '_load_protected_host', lambda: SimpleNamespace())
    with pytest.raises(cli.ConfigError, match="listing-not-installed"):
        cli._reconcile_owner_intake(world.host, {"AGENT_OS_CKR6_INTAKE": "enabled"})
    monkeypatch.setattr(protected, '_load_protected_host', lambda: SimpleNamespace(
        list_autonomous_intake_proposals=lambda: [dict(task_id='fake')]))
    with pytest.raises(cli.ConfigError, match="proposal-invalid"):
        cli._reconcile_owner_intake(world.host, {"AGENT_OS_CKR6_INTAKE": "enabled"})
    assert world.gh.dispatches == []


def test_reconcile_intake_off_never_loads_bindings(world, monkeypatch):
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    monkeypatch.setattr(protected, '_load_protected_host', lambda: pytest.fail('must not load'))
    assert cli._reconcile_owner_intake(world.host, {}) == ()
    assert world.gh.dispatches == []


def test_reconcile_intake_conflicting_proposals_refuse_before_registration(world, monkeypatch):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    a = world.proposal()
    b = world.proposal(allowed_paths=("src/a.py",))
    monkeypatch.setattr(protected, '_load_protected_host', lambda: SimpleNamespace(
        list_autonomous_intake_proposals=lambda: (a, b)))
    with pytest.raises(cli.ConfigError, match="proposal-conflict"):
        cli._reconcile_owner_intake(world.host, {"AGENT_OS_CKR6_INTAKE": "enabled"})
    assert world.store.active_targets() == () and world.gh.dispatches == []


def test_registered_pr_reconcile_refuses_non_positive_or_non_int_number(world, monkeypatch):
    calls = []
    monkeypatch.setattr(world.host, "_reconcile_target",
                        lambda repository, pr, now: calls.append(pr) or "reached")
    for bad in (0, -1, "1", 1.0, None):
        with pytest.raises(ValueError) as refused:
            world.host.reconcile_registered_pr(bad)
        assert refused.value.args == ("ckr6-autonomy-pr-invalid",)
    assert calls == []
    # The smallest valid number passes the guard and reaches the reconciler.
    assert world.host.reconcile_registered_pr(1) == "reached"
    assert calls == [1]


def _intake_host(monkeypatch, listing):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    monkeypatch.setattr(protected, '_load_protected_host',
                        lambda: SimpleNamespace(list_autonomous_intake_proposals=listing))


def _intake_refusal(service, env=None):
    with pytest.raises(cli.ConfigError) as refused:
        cli._reconcile_owner_intake(service, env or {"AGENT_OS_CKR6_INTAKE": "enabled"})
    return refused.value.args


def test_reconcile_intake_mode_is_off_when_empty_and_exact_when_unknown(world, monkeypatch):
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    monkeypatch.setattr(protected, '_load_protected_host', lambda: pytest.fail('must not load'))
    assert cli._reconcile_owner_intake(world.host, {"AGENT_OS_CKR6_INTAKE": ""}) == ()
    assert cli._reconcile_owner_intake(world.host, {"AGENT_OS_CKR6_INTAKE": "disabled"}) == ()
    for mode in ("on", "Enabled", "true"):
        assert _intake_refusal(world.host, {"AGENT_OS_CKR6_INTAKE": mode}) == (
            "ckr6-intake-mode-invalid",)


def test_reconcile_intake_host_failures_have_fixed_reasons(world, monkeypatch):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_protected_host as protected

    def broken_install():
        raise OSError("secret host detail")

    monkeypatch.setattr(protected, '_load_protected_host', broken_install)
    assert _intake_refusal(world.host) == ("ckr6-intake-installation-unavailable",)
    monkeypatch.setattr(protected, '_load_protected_host', lambda: SimpleNamespace())
    assert _intake_refusal(world.host) == ("ckr6-intake-listing-not-installed",)

    def broken_listing():
        raise RuntimeError("secret listing detail")

    _intake_host(monkeypatch, broken_listing)
    assert _intake_refusal(world.host) == ("ckr6-intake-listing-unavailable",)
    assert world.gh.dispatches == [] and world.store.active_targets() == ()


def test_reconcile_intake_inventory_must_be_a_bounded_tuple_or_list(world, monkeypatch):
    approval = world.proposal()
    seen = []
    monkeypatch.setattr(world.host, "reconcile_owner_intake",
                        lambda proposal: seen.append(proposal) or "stub")
    for inventory in (set(), frozenset(), {}, iter(()), [approval] * 101, (approval,) * 101):
        _intake_host(monkeypatch, lambda inventory=inventory: inventory)
        assert _intake_refusal(world.host) == ("ckr6-intake-inventory-invalid",)
    assert seen == []
    # Exactly 100 entries is within the bound; identical repeats collapse to one.
    _intake_host(monkeypatch, lambda: [approval] * 100)
    assert cli._reconcile_owner_intake(world.host, {"AGENT_OS_CKR6_INTAKE": "enabled"}) == ({
        "pr_number": PR, "state": "stub",
        "execution_authorized": False, "merge_authorized": False,
    },)
    assert seen == [approval]


def test_reconcile_intake_refusal_reasons_are_exact(world, monkeypatch):
    a = world.proposal()
    _intake_host(monkeypatch, lambda: [dict(task_id='fake')])
    assert _intake_refusal(world.host) == ("ckr6-intake-proposal-invalid",)
    _intake_host(monkeypatch, lambda: (a, world.proposal(allowed_paths=("src/a.py",))))
    assert _intake_refusal(world.host) == ("ckr6-intake-proposal-conflict",)
    # Two pull requests may not share one task identity.
    _intake_host(monkeypatch, lambda: (a, world.proposal(pr_number=PR + 1)))
    assert _intake_refusal(world.host) == ("ckr6-intake-task-conflict",)
    assert world.gh.dispatches == [] and world.store.active_targets() == ()


def test_reconcile_intake_results_never_authorize_execution_or_merge(world, monkeypatch):
    a = world.proposal()
    b = world.proposal(pr_number=PR + 1, task_id="task-4254-other")
    monkeypatch.setattr(world.host, "reconcile_owner_intake",
                        lambda proposal: f"stub-{proposal.pr_number}")
    _intake_host(monkeypatch, lambda: (b, a, a))
    assert cli._reconcile_owner_intake(world.host, {"AGENT_OS_CKR6_INTAKE": "enabled"}) == (
        {"pr_number": PR, "state": f"stub-{PR}",
         "execution_authorized": False, "merge_authorized": False},
        {"pr_number": PR + 1, "state": f"stub-{PR + 1}",
         "execution_authorized": False, "merge_authorized": False},
    )


def test_service_owner_intake_refusals_are_exact(world):
    from agent_os_execution_service.ckr6_production.task_approval import TaskApprovalBlocked
    approval = world.proposal()
    raw = {f: getattr(approval, f) for f in approval.__slots__}
    with pytest.raises(TaskApprovalBlocked) as refused:
        world.host.reconcile_owner_intake(raw)
    assert refused.value.args == ("ckr6-task-approval-invalid",)
    world.authorize(approval)
    assert world.host.reconcile_owner_intake(approval) == "registered"
    with pytest.raises(TaskApprovalBlocked) as refused:
        world.host.reconcile_owner_intake(world.proposal(allowed_paths=("src/a.py",)))
    assert refused.value.args == ("ckr6-autonomy-intake-conflict",)
    assert world.host.reconcile_owner_intake(approval) == "already-registered"


def test_reconcile_command_exit_code_follows_every_outcome(world, capsys):
    from types import SimpleNamespace
    from agent_os_execution_service.ckr6_production.autonomous_service import (
        ReconcileInventoryIncomplete, ReconcileOutcome)

    def run(reconcile):
        code = cli._reconcile_command(SimpleNamespace(reconcile=reconcile), {})
        return code, [json.loads(row) for row in capsys.readouterr().out.splitlines()]

    idle = ReconcileOutcome(1, "idle")
    blocked = ReconcileOutcome(2, "blocked", None, "ckr6-x")
    assert run(lambda: (idle, ReconcileOutcome(3, "producer-dispatched", A))) == (0, [
        {"pr_number": 1, "state": "idle", "head_sha": None, "reason": None},
        {"pr_number": 3, "state": "producer-dispatched", "head_sha": A, "reason": None}])
    assert run(lambda: (idle, blocked))[0] == 1
    assert run(lambda: ())[0] == 0

    def incomplete():
        raise ReconcileInventoryIncomplete((idle,), "ckr6-dispatch-inventory-unavailable")
    assert run(incomplete) == (1, [
        {"pr_number": 1, "state": "idle", "head_sha": None, "reason": None},
        {"state": "inventory-incomplete", "reason": "ckr6-dispatch-inventory-unavailable"}])


def test_reconcile_walks_every_page_of_both_inventories_once(world, monkeypatch):
    from types import SimpleNamespace
    calls, seen = [], []

    def pages(name, book):
        def read(after):
            calls.append((name, after))
            assert len(calls) <= 6, "an inventory page was read twice"
            return book[after]
        return read

    repo = "Blummer92/agent-os"
    monkeypatch.setattr(world.host, "_store", SimpleNamespace(active_targets_page=pages(
        "store", {None: (((repo, 1),), "s1"), "s1": (((repo, 2),), None)})))
    monkeypatch.setattr(world.host, "_dispatcher", SimpleNamespace(active_targets_page=pages(
        "dispatch", {None: (((repo, 2),), "d1"), "d1": (((repo, 3),), None)})))
    monkeypatch.setattr(world.host, "_reconcile_target",
                        lambda repository, pr, now: seen.append(pr) or pr)
    assert world.host.reconcile() == (1, 2, 3)
    assert seen == [1, 2, 3]
    assert calls == [("store", None), ("store", "s1"), ("dispatch", None), ("dispatch", "d1")]


def test_reconcile_target_outcomes_carry_exact_pr_and_reason(world, monkeypatch):
    from agent_os_execution_service.ckr6_production.autonomous_service import ReconcileOutcome
    from agent_os_execution_service.ckr6_production.task_approval import TaskApprovalBlocked
    monkeypatch.setattr(world.host, "_withdraw_if_revoked", lambda repository, pr: None)

    def failing(exc):
        def assignment(repository, pr):
            raise exc
        monkeypatch.setattr(world.host, "assignment", assignment)
        return world.host._reconcile_target("Blummer92/agent-os", 7, 0)

    assert failing(TaskApprovalBlocked("ckr6-reason-x")) == ReconcileOutcome(
        7, "blocked", None, "ckr6-reason-x")
    assert failing(ValueError("not ours")) == ReconcileOutcome(
        7, "blocked", None, "ckr6-autonomy-blocked")
    assert failing(RuntimeError("boom")) == ReconcileOutcome(
        7, "retry-pending", None, "ckr6-autonomy-reconcile-unavailable")


def test_blocked_reason_keeps_only_ckr6_codes():
    from agent_os_execution_service.ckr6_production.autonomous_service import _reason
    assert _reason(ValueError("ckr6-x")) == "ckr6-x"
    assert _reason(ValueError("CKR6-x")) == "ckr6-autonomy-blocked"
    assert _reason(ValueError("other")) == "ckr6-autonomy-blocked"
    assert _reason(ValueError("")) == "ckr6-autonomy-blocked"


def test_missing_protected_approval_has_exact_reason(world):
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedStateBlocked
    with pytest.raises(ProtectedStateBlocked) as refused:
        world.host._approval("Blummer92/agent-os", PR + 99)
    assert refused.value.args == ("ckr6-protected-approval-missing",)
