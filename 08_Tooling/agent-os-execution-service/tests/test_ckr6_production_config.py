"""Production config: fail-fast validation, secrets from env only, kill-switch semantics."""
from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest

from agent_os_execution_service.ckr6_production.config import (
    Ckr6Mode, ConfigError, ModeSwitch, load_config, parse_config,
)

from ckr_v2_fixtures import write_config


def test_valid_enforce_config_loads_and_maps_bounds(tmp_path):
    cfg = load_config(write_config(tmp_path))
    assert cfg.enabled and cfg.ceiling is Ckr6Mode.ENFORCE
    assert cfg.require_verified_task_preflight is False and cfg.allow_verified_nonmaterial_issue_start is False
    assert cfg.max_polls == 12 and cfg.poll_spacing_seconds == 30 and cfg.deadline_seconds == 360
    assert cfg.allowed_repositories == ("Blummer92/agent-os",) and cfg.request_author_login == "Blummer92"
    from ckr_v2_fixtures import GITHUB_TOKEN, NOTION_TOKEN, PROVIDER_CREDENTIAL
    assert not any(secret in repr(cfg) for secret in (GITHUB_TOKEN, NOTION_TOKEN, PROVIDER_CREDENTIAL))


def test_default_is_off_and_needs_no_secrets(tmp_path):
    env = write_config(tmp_path, enabled=False, provider_base=None)
    for key in ("GITHUB_TOKEN", "NOTION_TOKEN", "AGENT_OS_CKR6_PROVIDER_CREDENTIAL"):
        env.pop(key)
    cfg = load_config(env)
    assert cfg.enabled is False and cfg.ceiling is Ckr6Mode.OFF
    (tmp_path / "ckr6" / "mode").write_text("enforce")
    assert ModeSwitch(cfg).current() is Ckr6Mode.OFF  # the switch can never raise the ceiling


@pytest.mark.parametrize("override, code", [
    ({"surprise": 1}, "config-unknown-key"),
    ({"github_token": "x"}, "config-secret-in-file"),
    ({"allowed_repositories": ["evil/agent-os"]}, "config-allowed-repositories-invalid"),
    ({"allowed_repositories": ["Blummer92/agent-os", "evil/x"]}, "config-allowed-repositories-invalid"),
    ({"request_author_login": "someone"}, "config-request-author-login-invalid"),
    ({"max_polls": 13}, "config-max-polls-invalid"),
    ({"max_polls": True}, "config-max-polls-invalid"),
    ({"poll_spacing_seconds": 29}, "config-poll-spacing-seconds-invalid"),
    ({"deadline_seconds": 361}, "config-deadline-seconds-invalid"),
    ({"max_clock_skew_seconds": 301}, "config-max-clock-skew-seconds-invalid"),
    ({"session_ttl_seconds": 0}, "config-session-ttl-seconds-invalid"),
    ({"host_instructions": "  "}, "config-host-instructions-invalid"),
    ({"journal_dir": "relative/dir"}, "config-journal-dir-invalid"),
    ({"data_source_id": "not-a-uuid"}, "config-data-source-id-invalid"),
    ({"enabled": "true"}, "config-enabled-invalid"),
    ({"require_verified_task_preflight": 1}, "config-task-preflight-invalid"),
    ({"allow_verified_nonmaterial_issue_start": "true"}, "config-nonmaterial-issue-start-invalid"),
    ({"ceiling": "max"}, "config-ceiling-invalid"),
    ({"max_prompt_bytes": 1}, "config-unknown-key"),
])
def test_invalid_or_weakening_settings_refuse_startup(tmp_path, override, code):
    with pytest.raises(ConfigError, match=code):
        load_config(write_config(tmp_path, **override))


@pytest.mark.parametrize("provider, code", [
    ({"base_url": "http://provider.example", "wire": "agent-os-v1"}, "config-provider-base-url-invalid"),
    ({"base_url": "https://u:p@provider.example", "wire": "agent-os-v1"}, "config-provider-base-url-invalid"),
    ({"base_url": "https://provider.example", "wire": "other"}, "config-provider-wire-invalid"),
    ({"base_url": "https://provider.example", "wire": "anthropic-messages"}, "config-provider-model-invalid"),
    ({"base_url": "https://provider.example", "wire": "agent-os-v1", "api_key": "x"}, "config-secret-in-provider"),
    ({"base_url": "https://provider.example", "wire": "agent-os-v1", "max_response_bytes": 10**9},
     "config-max-response-bytes-invalid"),
])
def test_provider_settings_are_validated(tmp_path, provider, code):
    with pytest.raises(ConfigError, match=code):
        load_config(write_config(tmp_path, provider=provider))


@pytest.mark.parametrize("missing, code", [
    ("GITHUB_TOKEN", "config-github-token-missing"),
    ("NOTION_TOKEN", "config-notion-token-missing"),
    ("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "config-provider-credential-missing"),
])
def test_enabled_config_requires_secrets_from_environment(tmp_path, missing, code):
    env = write_config(tmp_path)
    env[missing] = " "
    with pytest.raises(ConfigError, match=code):
        load_config(env)


def test_observe_ceiling_does_not_require_provider(tmp_path):
    env = write_config(tmp_path, ceiling="observe", provider_base=None)
    env.pop("AGENT_OS_CKR6_PROVIDER_CREDENTIAL")
    assert load_config(env).ceiling is Ckr6Mode.OBSERVE


def test_config_file_must_not_be_group_or_world_writable(tmp_path):
    env = write_config(tmp_path)
    os.chmod(env["AGENT_OS_CKR6_CONFIG"], 0o666)
    with pytest.raises(ConfigError, match="config-file-writable-by-others"):
        load_config(env)


@pytest.mark.parametrize("untrusted", ["symlink", "writable-parent"])
def test_config_file_requires_trusted_path(tmp_path, untrusted):
    env = write_config(tmp_path, enabled=False)
    root = tmp_path / "ckr6"
    if untrusted == "symlink":
        link = root / "config-link.json"
        link.symlink_to(root / "config.json")
        env["AGENT_OS_CKR6_CONFIG"] = str(link)
    else:
        root.chmod(0o770)
    with pytest.raises(ConfigError, match="^config-file-unreadable$"):
        load_config(env)


def test_config_file_read_uses_verified_descriptor(tmp_path):
    env = write_config(tmp_path, enabled=False)
    with patch.object(os, "fstat", wraps=os.fstat) as fstat, patch.object(os, "fdopen", wraps=os.fdopen) as fdopen:
        assert load_config(env).enabled is False
    fdopen.assert_called_once()
    fstat.assert_any_call(fdopen.call_args.args[0])


def test_config_file_size_limit(tmp_path):
    env = write_config(tmp_path, enabled=False)
    with open(env["AGENT_OS_CKR6_CONFIG"], "ab") as handle:
        handle.write(b" " * (64 * 1024))
    with pytest.raises(ConfigError, match="^config-file-invalid$"):
        load_config(env)


def test_absent_config_defaults_off():
    config = load_config({})
    assert config.enabled is False
    assert ModeSwitch(config).current() is Ckr6Mode.OFF


@pytest.mark.parametrize("path", ["", "relative.json"])
def test_explicit_invalid_path_refuses(path):
    with pytest.raises(ConfigError, match="config-path-invalid"):
        load_config({"AGENT_OS_CKR6_CONFIG": path})


@pytest.mark.parametrize("host", ["provider.invalid:0", "provider.invalid:65536",
                                  "provider.invalid:bad", "provider.invalid:", "[bad"])
def test_invalid_provider_ports_fail_at_config_load(tmp_path, host):
    env = write_config(tmp_path, provider_base="https://" + host)
    with pytest.raises(ConfigError, match="config-provider-base-url-invalid"):
        load_config(env)


def test_disabled_factory_does_not_open_audit_or_metrics(tmp_path):
    from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service

    env = write_config(tmp_path, enabled=False)
    service = build_production_ckr6_service(env)
    service.flush_metrics()
    assert service.observer.audit is None
    assert service.transport is service.lesson_reader is service.gateway is None
    assert not (tmp_path / "ckr6" / "audit").exists()
    assert not (tmp_path / "ckr6" / "metrics.json").exists()


@pytest.mark.parametrize("content, expected", [
    ("enforce", Ckr6Mode.ENFORCE), ("observe\n", Ckr6Mode.OBSERVE), ("off", Ckr6Mode.OFF),
    ("ENFORCE", Ckr6Mode.OFF), ("garbage", Ckr6Mode.OFF), (None, Ckr6Mode.OFF),
])
def test_kill_switch_reads_mode_file_every_call_and_fails_closed(tmp_path, content, expected):
    env = write_config(tmp_path, mode=content)
    switch = ModeSwitch(load_config(env))
    assert switch.current() is expected
    path = tmp_path / "ckr6" / "mode"
    path.write_text("observe")
    os.chmod(path, 0o600)  # A fresh switch is private even with umask 000.
    assert switch.current() is Ckr6Mode.OBSERVE  # no restart or deploy needed


def test_kill_switch_cannot_exceed_observe_ceiling(tmp_path):
    env = write_config(tmp_path, ceiling="observe", mode="enforce", provider_base=None)
    assert ModeSwitch(load_config(env)).current() is Ckr6Mode.OBSERVE


def test_parse_config_rejects_non_object():
    with pytest.raises(ConfigError, match="config-not-an-object"):
        parse_config(["x"], {})


def test_enabled_service_initializes_private_metrics_directory(tmp_path):
    from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service
    import stat

    path = tmp_path / "telemetry" / "metrics.json"
    env = write_config(tmp_path, ceiling="observe", provider_base=None, metrics_path=str(path))
    service = build_production_ckr6_service(env)
    assert path.parent.is_dir()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    service.metrics.inc("ckr6_task_start_total", "result-consumed")
    service.flush_metrics()
    assert json.loads(path.read_text())["counters"]["ckr6_task_start_total{result-consumed}"] == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_metrics_parent_must_not_be_shared_writable(tmp_path):
    from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service

    parent = tmp_path / "untrusted"
    parent.mkdir()
    os.chmod(parent, 0o777)
    env = write_config(tmp_path, ceiling="observe", provider_base=None,
                       metrics_path=str(parent / "metrics.json"))
    with pytest.raises(ConfigError, match="^config-metrics-dir-untrusted$"):
        build_production_ckr6_service(env)


@pytest.mark.parametrize("mode", [0o500, 0o600, 0o300])
def test_metrics_parent_requires_owner_access(tmp_path, mode):
    from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service

    parent = tmp_path / "metrics"
    parent.mkdir()
    parent.chmod(mode)
    env = write_config(tmp_path, ceiling="observe", provider_base=None,
                       metrics_path=str(parent / "metrics.json"))
    try:
        with pytest.raises(ConfigError, match="^config-metrics-dir-untrusted$"):
            build_production_ckr6_service(env)
        assert parent.stat().st_mode & 0o777 == mode
    finally:
        parent.chmod(0o700)


def test_mode_file_rejects_valid_prefix_with_trailing_bytes(tmp_path):
    env = write_config(tmp_path)
    config = load_config(env)
    mode = tmp_path / "ckr6" / "mode"
    mode.write_bytes(b"enforce" + b" " * (33 - len(b"enforce")) + b"junk")
    assert ModeSwitch(config).current() is Ckr6Mode.OFF
