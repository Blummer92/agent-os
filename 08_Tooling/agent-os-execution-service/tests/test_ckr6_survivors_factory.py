"""Survivor remediation for the production composition root (``ckr6_production.factory``).

Each test names the surviving broad mutants (``Bxxx``) it is designed to observe. Every negative case is
paired with a positive control, and failures that a mutant would surface as an exception are captured and
asserted on, so detection is always a named assertion rather than an incidental crash.
"""
from __future__ import annotations

import json
import os
import stat

import pytest
from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

from agent_os_execution_service.ckr6_production import factory
from agent_os_execution_service.ckr6_production.config import Ckr6Mode, ConfigError
from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service
from agent_os_execution_service.lesson_reader_composition import LessonReadRouteResolution, LessonReadRouteStatus

from ckr6_github_api_sim import GitHubApiSim, SimHttpClient
from ckr6_production_env import NOTION_TOKEN, notion_adapter, write_config
from ckr_v2_fixtures import FakeClock, PagedNotion

PROVIDER_ENV = "AGENT_OS_CKR6_PROVIDER_CREDENTIAL"


def _attempt(fn, *args, **kwargs):
    """Return ``(result, exception)`` so a mutant's crash is observed through an assertion."""
    try:
        return fn(*args, **kwargs), None
    except Exception as exc:  # noqa: BLE001 - the caller asserts on it
        return None, exc


def _enabled(tmp_path, **config):
    """An ENABLED service at the observe ceiling (task start only: no provider, no gateway)."""
    env = write_config(tmp_path, ceiling="observe", mode="observe", **config)
    return env, dict(github_http=SimHttpClient(GitHubApiSim(FakeClock(), notion=None)),
                     notion_adapter=notion_adapter(PagedNotion([])))


# --------------------------------------------------------------------- metrics export
def test_flush_metrics_without_a_configured_path_writes_nothing_and_does_not_raise(tmp_path, monkeypatch):  # B083
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    service = build_production_ckr6_service(write_config(tmp_path, enabled=False, metrics_path=None))
    assert service.config.metrics_path is None
    _, error = _attempt(service.flush_metrics)
    assert error is None
    assert list(cwd.iterdir()) == []  # a path-less export must not even create a temporary file


def test_metrics_export_is_an_atomic_private_snapshot(tmp_path):  # positive control for B084/B085
    service = build_production_ckr6_service(write_config(tmp_path, enabled=False))
    service.metrics.inc("ckr6_gateway_admitted_total", "admitted")
    service.metrics.observe_ms("ckr6_gateway_latency", 12.0)
    path = service.config.metrics_path
    service.flush_metrics()
    assert json.loads(open(path).read()) == service.metrics.snapshot()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert [name for name in os.listdir(os.path.dirname(path)) if name.endswith(".tmp")] == []


def test_metrics_export_never_follows_a_symlink_planted_at_the_temporary_name(tmp_path, monkeypatch):  # B084
    """Name-agnostic: a first export reveals which temporary path this writer uses (it is deterministic for a
    process and thread), then an attacker-planted symlink is put there and the next export must refuse it."""
    service = build_production_ckr6_service(write_config(tmp_path, enabled=False))
    path = service.config.metrics_path
    created: list[str] = []
    real_open = os.open

    def spy_open(target, flags, *args, **kwargs):
        if flags & os.O_CREAT:
            created.append(os.fspath(target))
        return real_open(target, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_open)
    service.flush_metrics()
    monkeypatch.setattr(os, "open", real_open)
    temporaries = [name for name in created if name != path]
    assert len(temporaries) == 1 and not os.path.lexists(temporaries[0])  # control: exported, nothing left behind
    first = open(path).read()
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    os.symlink(victim, temporaries[0])
    service.metrics.inc("ckr6_gateway_admitted_total", "admitted")  # a different snapshot, so a leak is visible
    with pytest.raises(OSError):
        service.flush_metrics()
    assert victim.read_text() == "precious"  # nothing was written through the link
    assert open(path).read() == first and not os.path.islink(path)  # and the symlink was never published


def test_metrics_export_is_synced_before_it_replaces_the_previous_snapshot(tmp_path, monkeypatch):  # B085
    service = build_production_ckr6_service(write_config(tmp_path, enabled=False))
    events: list[tuple[str, int]] = []
    real_fsync, real_replace = os.fsync, os.replace

    def spy_fsync(fd):
        events.append(("fsync", os.fstat(fd).st_ino))
        return real_fsync(fd)

    def spy_replace(src, dst, *args, **kwargs):
        events.append(("replace", os.stat(src).st_ino))
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "replace", spy_replace)
    service.flush_metrics()
    renames = [i for i, (kind, _) in enumerate(events) if kind == "replace"]
    assert len(renames) == 1
    synced_before = {ino for kind, ino in events[:renames[0]] if kind == "fsync"}
    assert events[renames[0]][1] in synced_before  # the very file renamed into place was fsynced first


# ------------------------------------------------------------ construction contract
def test_off_service_needs_no_credentials_and_constructs_no_io_objects(tmp_path):  # B088
    env = write_config(tmp_path, enabled=False)
    for name in ("GITHUB_TOKEN", "NOTION_TOKEN", PROVIDER_ENV):
        env.pop(name)
    service, error = _attempt(build_production_ckr6_service, env)
    assert error is None
    assert (service.config.enabled, service.transport, service.lesson_reader, service.gateway) == (False, None, None, None)
    assert not (tmp_path / "ckr6" / "journal").exists()  # the startup journal check is an I/O object


def test_factory_refuses_a_subclass_of_the_canonical_notion_adapter(tmp_path):  # B087 (hardening; see classification)
    class Wider(NotionReadOnlyAdapter):
        pass
    _, error = _attempt(build_production_ckr6_service, write_config(tmp_path),
                        notion_adapter=Wider(token=NOTION_TOKEN))
    assert isinstance(error, ConfigError) and "notion-adapter-not-canonical" in str(error)


def test_positive_control_observe_ceiling_builds_task_start_without_provider_or_gateway(tmp_path):  # B090 control
    env, wiring = _enabled(tmp_path)
    env.pop(PROVIDER_ENV)
    service, error = _attempt(build_production_ckr6_service, env, **wiring)
    assert error is None
    assert service.config.ceiling is Ckr6Mode.OBSERVE and service.transport is not None
    assert service.lesson_reader is not None and service.gateway is None


@pytest.mark.parametrize("provider_base", ["https://127.0.0.1:9/", None])
def test_observe_ceiling_never_loads_a_provider_credential_or_builds_a_gateway(tmp_path, provider_base):  # B090
    env, wiring = _enabled(tmp_path, provider_base=provider_base)
    env.pop(PROVIDER_ENV)
    service, error = _attempt(build_production_ckr6_service, env, **wiring)
    assert error is None, f"observe must not need the provider: {error!r}"
    assert service.gateway is None


_UNBOUND = LessonReadRouteResolution(status=LessonReadRouteStatus.CURRENT_SURFACE_UNBOUND, execute_read=None,
                                     reason_code="connector-surface-unavailable")
_GOVERNED = LessonReadRouteResolution(status=LessonReadRouteStatus.GOVERNED_ROUTE_REQUIRED, execute_read=None,
                                      reason_code="governed-github-route-required")


@pytest.mark.parametrize("route", [_UNBOUND, _GOVERNED], ids=["unbound", "governed"])
def test_an_unconfigured_lesson_route_is_a_startup_crash(tmp_path, monkeypatch, route):  # B089
    """Config validation guarantees a non-blank data source, so the guard is a defence-in-depth seam:
    it is observed by injecting a resolver result that the real resolver cannot produce for a valid config."""
    env, wiring = _enabled(tmp_path)
    monkeypatch.setattr(factory, "resolve_lesson_read_route", lambda **_kwargs: route)
    service, error = _attempt(build_production_ckr6_service, env, **wiring)
    assert service is None
    assert isinstance(error, ConfigError) and "lesson-reader-unconfigured" in str(error)


@pytest.mark.parametrize("status, reader", [
    (LessonReadRouteStatus.CONFIGURED_CANONICAL_READER, None),
    (LessonReadRouteStatus.CURRENT_SURFACE_UNBOUND, lambda query: {}),
    (LessonReadRouteStatus.GOVERNED_ROUTE_REQUIRED, lambda query: {}),
])
def test_the_route_type_itself_forbids_the_shapes_the_factory_guard_could_not_otherwise_reach(status, reader):
    """Proof for B089's second clause: ``route.execute_read is None`` is implied by the status check, because a
    resolution is only constructible as (configured, reader) or (unbound/governed, no reader)."""
    with pytest.raises(ValueError):
        LessonReadRouteResolution(status=status, execute_read=reader, reason_code="x")
