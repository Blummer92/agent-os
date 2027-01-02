"""Readiness is wired, secret-free, and never claims execution."""
import argparse
import itertools
import json
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_actions_hosted_writer as hosted
from agent_os_execution_service.ckr6_actions_hosted_writer import (
    hosted_writer_readiness,
)

ENV_NAMES = (
    "AGENT_OS_CKR6_HOSTED_WRITER_ENABLED",
    "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED",
    "AGENT_OS_CKR6_REPAIR_ATTEMPT",
    "AGENT_OS_CKR6_PROVIDER_CREDENTIAL",
    "CKR4_MODEL_API_KEY",
    "AGENT_OS_CLAUDE_EXECUTABLE",
    "AGENT_OS_CLAUDE_VERSION",
    "AGENT_OS_CLAUDE_CODE_VERSION",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


# (enabled, anthropic, openai, protected) -> (status, eligible, provider)
EXPECTED_16 = {
    (False, False, False, False): ("hosted-writer-disabled", False, None),
    (False, False, False, True): (
        "hosted-writer-protected-lane-selected", False, None),
    (False, False, True, False): ("hosted-writer-disabled", False, None),
    (False, False, True, True): (
        "hosted-writer-protected-lane-selected", False, None),
    (False, True, False, False): ("hosted-writer-disabled", False, None),
    (False, True, False, True): (
        "hosted-writer-protected-lane-selected", False, None),
    (False, True, True, False): ("hosted-writer-disabled", False, None),
    (False, True, True, True): (
        "hosted-writer-protected-lane-selected", False, None),
    (True, False, False, False): (
        "hosted-writer-provider-credential-missing", False, None),
    (True, False, False, True): (
        "hosted-writer-protected-lane-selected", False, None),
    (True, False, True, False): (
        "hosted-writer-preflight-required", True, "openai-responses"),
    (True, False, True, True): (
        "hosted-writer-protected-lane-selected", False, None),
    (True, True, False, False): (
        "hosted-writer-preflight-required", True, "claude-coding-host"),
    (True, True, False, True): (
        "hosted-writer-protected-lane-selected", False, None),
    # Both credentials present: Anthropic wins, matching preflight/coding
    # lane selection; there is no silent OpenAI fallback signal.
    (True, True, True, False): (
        "hosted-writer-preflight-required", True, "claude-coding-host"),
    (True, True, True, True): (
        "hosted-writer-protected-lane-selected", False, None),
}


@pytest.mark.parametrize(
    "enabled,anthropic,openai,protected",
    list(itertools.product([False, True], repeat=4)))
def test_all_16_combinations(enabled, anthropic, openai, protected):
    result = hosted_writer_readiness(
        enabled=enabled, anthropic_present=anthropic,
        openai_present=openai, protected_host_enabled=protected)
    status, eligible, provider = EXPECTED_16[
        (enabled, anthropic, openai, protected)]
    assert result["status"] == status
    assert result["eligible_for_preflight"] is eligible
    # Provider named only when eligible; never disclosed otherwise.
    assert result["provider"] == provider
    assert result["protected_lane_selected"] is protected
    assert not any(result[key] for key in (
        "claim_reserved", "worker_executed",
        "publication_authorized", "merge_authorized"))


def test_protected_selection_does_not_mask_hosted_blockers():
    result = hosted_writer_readiness(
        enabled=False, anthropic_present=False, openai_present=False,
        protected_host_enabled=True)
    assert result["status"] == "hosted-writer-protected-lane-selected"
    assert result["hosted_blockers"] == [
        "hosted-writer-disabled",
        "hosted-writer-provider-credential-missing"]
    assert result["provider"] is None
    assert result["worker_executed"] is False


def test_repair_attempt_excluded_from_protected_lane():
    # The workflow excludes ` repair=` selectors from claim-bound-coding;
    # readiness must fall through to hosted classification for repairs.
    result = hosted_writer_readiness(
        enabled=True, anthropic_present=True, openai_present=False,
        protected_host_enabled=True, repair_attempt=True)
    assert result["status"] == "hosted-writer-preflight-required"
    assert result["protected_lane_selected"] is False
    assert result["provider"] == "claude-coding-host"
    disabled = hosted_writer_readiness(
        enabled=False, anthropic_present=True, openai_present=False,
        protected_host_enabled=True, repair_attempt=True)
    assert disabled["status"] == "hosted-writer-disabled"
    assert disabled["provider"] is None


@pytest.mark.parametrize("position", [
    "enabled", "anthropic_present", "openai_present",
    "protected_host_enabled", "repair_attempt"])
@pytest.mark.parametrize("bad", [None, "true", 1, [], {}])
def test_bad_flags_fail_closed_every_position(position, bad):
    kwargs = dict(enabled=True, anthropic_present=False, openai_present=False)
    kwargs[position] = bad
    with pytest.raises(ValueError, match="hosted-writer-readiness-input-invalid"):
        hosted_writer_readiness(**kwargs)


def _readiness_cli(monkeypatch, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return hosted._cli_readiness(argparse.Namespace())


def test_cli_readiness_disabled_without_secrets(monkeypatch):
    result = _readiness_cli(monkeypatch, {})
    assert result["status"] == "hosted-writer-disabled"
    assert result["provider"] is None


def test_cli_readiness_enabled_missing_and_blank_credentials(monkeypatch):
    enabled = {"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "true"}
    assert _readiness_cli(monkeypatch, enabled)["status"] == \
        "hosted-writer-provider-credential-missing"
    blank = dict(enabled, AGENT_OS_CKR6_PROVIDER_CREDENTIAL="   ",
                 CKR4_MODEL_API_KEY=" \t ")
    result = _readiness_cli(monkeypatch, blank)
    assert result["status"] == "hosted-writer-provider-credential-missing"
    assert result["provider"] is None


def test_cli_readiness_presence_only_never_emits_values(monkeypatch):
    result = _readiness_cli(monkeypatch, {
        "AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "true",
        "AGENT_OS_CKR6_PROVIDER_CREDENTIAL": "   ",
        "CKR4_MODEL_API_KEY": "fake-openai-value",
    })
    assert result["status"] == "hosted-writer-preflight-required"
    assert result["provider"] == "openai-responses"
    assert "fake-openai-value" not in json.dumps(result)


def test_cli_readiness_bad_flag_value_refused(monkeypatch):
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="hosted-writer-readiness-input-invalid"):
        _readiness_cli(monkeypatch,
                       {"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "yes"})


def test_main_readiness_mode_emits_json(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_OS_CKR6_PROTECTED_HOST_ENABLED", "true")
    monkeypatch.setenv("AGENT_OS_CKR6_REPAIR_ATTEMPT", "false")
    assert hosted.main(["readiness"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "hosted-writer-protected-lane-selected"
    assert result["provider"] is None
    assert result["worker_executed"] is False


def test_readiness_to_preflight_integration(monkeypatch):
    # Eligible readiness proceeds through the established preflight; the
    # provider named by readiness is the provider preflight validates.
    monkeypatch.setenv("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED", "true")
    monkeypatch.setenv("CKR4_MODEL_API_KEY", "k")
    readiness = hosted._cli_readiness(argparse.Namespace())
    assert readiness["eligible_for_preflight"] is True
    preflight = hosted._cli_preflight(argparse.Namespace())
    assert preflight["status"] == "preflight-ok"
    assert preflight["provider"] == readiness["provider"]
    assert preflight["claim_reserved"] is False


@pytest.mark.parametrize("env,status", [
    ({"CKR4_MODEL_API_KEY": "k"}, "hosted-writer-disabled"),
    ({"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "true",
      "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED": "true",
      "CKR4_MODEL_API_KEY": "k"}, "hosted-writer-protected-lane-selected"),
    ({"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "true"},
     "hosted-writer-provider-credential-missing"),
    ({"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "invalid",
      "CKR4_MODEL_API_KEY": "k"}, "hosted-writer-readiness-input-invalid"),
])
def test_provider_preflight_reuses_readiness_refusals(monkeypatch, env, status):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(hosted.HostedWriterBlocked) as err:
        hosted._cli_preflight(argparse.Namespace())
    assert str(err.value) == status


@pytest.mark.parametrize("env,status", [
    ({"CKR4_MODEL_API_KEY": "k"}, "hosted-writer-disabled"),
    ({"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "true",
      "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED": "true",
      "CKR4_MODEL_API_KEY": "k"}, "hosted-writer-protected-lane-selected"),
    ({"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "true"},
     "hosted-writer-provider-credential-missing"),
    ({"AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "invalid",
      "CKR4_MODEL_API_KEY": "k"}, "hosted-writer-readiness-input-invalid"),
])
def test_coding_reuses_readiness_before_any_external_read(monkeypatch, env, status):
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.setattr(hosted, "_require_trusted_event", lambda: None)
    monkeypatch.setattr(hosted, "_revalidated",
                        lambda *_args: pytest.fail("ineligible coding reached evidence reads"))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(hosted.HostedWriterBlocked) as err:
        hosted._cli_code_inner(argparse.Namespace())
    assert str(err.value) == status


def test_blank_credentials_missing_in_readiness_and_preflight(monkeypatch):
    monkeypatch.setenv("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED", "true")
    monkeypatch.setenv("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "   ")
    monkeypatch.setenv("CKR4_MODEL_API_KEY", "   ")
    assert hosted._cli_readiness(argparse.Namespace())["status"] == \
        "hosted-writer-provider-credential-missing"
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="hosted-writer-provider-credential-missing"):
        hosted._cli_preflight(argparse.Namespace())


def test_readiness_eligible_is_not_provider_readiness(monkeypatch):
    # Source-level readiness must not be read as provider readiness: a
    # present-but-unusable Anthropic credential is eligible for preflight
    # and then refused there, with no claim reserved either way.
    monkeypatch.setenv("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED", "true")
    monkeypatch.setenv("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "k")
    readiness = hosted._cli_readiness(argparse.Namespace())
    assert readiness["provider"] == "claude-coding-host"
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="hosted-writer-provider-unavailable"):
        hosted._cli_preflight(argparse.Namespace())


def _workflow_sections():
    root = next(p for p in Path(__file__).resolve().parents
                if (p / ".github/workflows").is_dir())
    workflow = (root / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text()
    sections, current = {}, None
    for line in workflow.splitlines():
        if line.startswith("  ") and not line.startswith("   ") \
                and line.rstrip().endswith(":"):
            current = line.strip()[:-1]
            sections[current] = []
        elif current:
            sections[current].append(line)
    return workflow, {k: "\n".join(v) for k, v in sections.items()}


def test_workflow_consumes_readiness_cli_single_source():
    workflow, sections = _workflow_sections()
    invocation = "ckr6_actions_hosted_writer readiness"
    assert invocation in sections["hosted-disabled-notice"]
    assert invocation in sections["hosted-preflight"]
    # Duplicated shell classification is gone.
    assert 'if [ -n "$PROVIDER_CREDENTIAL" ]' not in workflow
    assert "anthropic credential present:" not in workflow
    assert "Require provider credential before burning the claim" not in workflow
    # Disabled notice gets no provider secret; preflight outputs preserved.
    assert "secrets." not in sections["hosted-disabled-notice"]
    assert "anthropic_present: ${{ steps.credential.outputs.anthropic_present }}" \
        in sections["hosted-preflight"]
    assert "vars.AGENT_OS_CKR6_HOSTED_WRITER_ENABLED == 'true'" \
        in sections["hosted-preflight"]
    assert "ckr6_actions_hosted_writer preflight" in sections["hosted-preflight"]
    preflight_step = sections["hosted-preflight"].split(
        "- name: Validate provider CLI before claim", 1)[1]
    coding_step = sections["hosted-coding"].split(
        "- name: Run writer (provider holds no GitHub write or Notion token)", 1)[1]
    for key in ("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED",
                "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED",
                "AGENT_OS_CKR6_REPAIR_ATTEMPT"):
        assert key in preflight_step.split("python -m ", 1)[0]
        assert key in coding_step.split("python -m ", 1)[0]


def test_readiness_exact_shape_and_defaults():
    # Exact dict: pins default protected/repair flags and every key name.
    assert hosted_writer_readiness(
        enabled=True, anthropic_present=True, openai_present=False) == {
        "status": "hosted-writer-preflight-required",
        "eligible_for_preflight": True,
        "provider": "claude-coding-host",
        "hosted_blockers": [],
        "protected_lane_selected": False,
        "repair_attempt": False,
        "claim_reserved": False,
        "worker_executed": False,
        "publication_authorized": False,
        "merge_authorized": False,
    }


def test_readiness_exact_refusal_reasons(monkeypatch):
    with pytest.raises(ValueError) as bad_flag:
        hosted_writer_readiness(
            enabled=1, anthropic_present=True, openai_present=False)
    assert str(bad_flag.value) == "hosted-writer-readiness-input-invalid"
    monkeypatch.setenv("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED", "yes")
    with pytest.raises(hosted.HostedWriterBlocked) as bad_env:
        hosted._cli_readiness(argparse.Namespace())
    assert str(bad_env.value) == "hosted-writer-readiness-input-invalid"
    # Both credentials unset (not merely blank) is credential-missing.
    monkeypatch.delenv("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED")
    with pytest.raises(hosted.HostedWriterBlocked) as missing:
        hosted._provider_credentials()
    assert str(missing.value) == \
        "hosted-writer-provider-credential-missing"


def test_cli_readiness_repair_attempt_env_excludes_protected(monkeypatch):
    result = _readiness_cli(monkeypatch, {
        "AGENT_OS_CKR6_HOSTED_WRITER_ENABLED": "true",
        "AGENT_OS_CKR6_PROVIDER_CREDENTIAL": "k",
        "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED": "true",
        "AGENT_OS_CKR6_REPAIR_ATTEMPT": "true",
    })
    assert result["repair_attempt"] is True
    assert result["protected_lane_selected"] is False
    assert result["status"] == "hosted-writer-preflight-required"
