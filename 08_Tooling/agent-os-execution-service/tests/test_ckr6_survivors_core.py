"""Survivor remediation (journal, config, HTTP, GitHub transport, trusted host).

Each test names the surviving broad mutants (``Bxxx``) it is designed to observe. Every negative
case has a positive control so a pass cannot come from an unusable fixture. No network, no writes
outside ``tmp_path``.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

from agent_os_execution_service.ckr6_production import journal as journal_mod
from agent_os_execution_service.ckr6_production.config import ConfigError, load_config
from agent_os_execution_service.ckr6_production.github_transport import (
    GitHubRestTransport, GitHubTransportError, env_token_source,
)
from agent_os_execution_service.ckr6_production.host import TaskNotStarted, TrustedTaskMetadata, _write_file
from agent_os_execution_service.ckr6_production.http import HttpResponse, MAX_TIMEOUT_SECONDS, UrllibHttpClient
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable

from ckr6_production_env import write_config
from test_ckr6_production_transport import Scripted, scripted_transport
from test_ckr6_trusted_host import TASK_REF, build, meta

BODY = '/agent-os ckr6 {"issue_number":4026,"operation":"issue-start"}'
ISSUE = 4026


def _journal(tmp_path, task="task-1"):
    return FileTaskRequestJournal(str(tmp_path / "j"), task_id=task)


# ----------------------------------------------------------------------------- journal
@pytest.mark.parametrize("task_id, ok", [("a" * 128, True), ("a" * 129, False), ("", False), (5, False)])
def test_journal_task_id_is_bounded_to_128_characters(tmp_path, task_id, ok):  # B056
    if ok:
        assert _journal(tmp_path, task_id).state(ISSUE, BODY) == "absent"
    else:
        with pytest.raises(ValueError, match="^journal-task-id-invalid$"):
            _journal(tmp_path, task_id)


def test_journal_refuses_a_directory_reached_through_a_symlinked_parent(tmp_path):  # B057 (B058 see classification)
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    os.symlink(real, tmp_path / "link")
    with pytest.raises(JournalUnavailable, match="^journal-dir-untrusted$"):
        FileTaskRequestJournal(str(tmp_path / "link" / "j"), task_id="t")
    assert _journal(tmp_path).state(ISSUE, BODY) == "absent"  # positive control: a real directory is accepted


def test_journal_refuses_storage_swapped_for_a_regular_file_after_creation(tmp_path, monkeypatch):  # B058
    """The directory check is the only guard against the path being replaced between makedirs and lstat."""
    real_makedirs = os.makedirs

    def racing_makedirs(path, *args, **kwargs):
        real_makedirs(path, *args, **kwargs)
        os.rmdir(path)
        with open(path, "w") as handle:  # a private, correctly owned FILE now sits where the directory was
            handle.write("not a directory")
        os.chmod(path, 0o600)

    monkeypatch.setattr(os, "makedirs", racing_makedirs)
    with pytest.raises(JournalUnavailable, match="^journal-dir-untrusted$"):
        _journal(tmp_path)


def test_journal_lock_file_symlink_is_not_followed(tmp_path):  # B059
    j = _journal(tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("keep")
    os.symlink(victim, tmp_path / "j" / ".journal.lock")
    with pytest.raises(OSError):
        j.claim(ISSUE, BODY)
    assert victim.read_text() == "keep"


def _plant(tmp_path, j, pad=0, **changes):
    key = journal_mod._entry_key(ISSUE, BODY)
    entry = {"version": 1, "key": key, "state": "pending", "issue": ISSUE,
             "body_sha256": journal_mod._body_sha256(BODY), "comment_id": None, "task_id": "task-1",
             "claimed_at": datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()}
    entry.update(changes)
    if pad:
        entry["pad"] = "x" * pad
    path = tmp_path / "j" / (key + ".json")
    path.write_text(json.dumps(entry))
    os.chmod(path, 0o600)


@pytest.mark.parametrize("changes, pad, expected", [
    ({}, 0, "pending"),                                           # positive control
    ({}, 70_000, "corrupt"),                                      # B060: entry read is bounded to 64 KiB + 1
    ({"version": 2}, 0, "corrupt"),                               # B061
    ({"key": "0" * 64}, 0, "corrupt"),                            # B062
    ({"state": "weird"}, 0, "corrupt"),                           # B063
    ({"state": "pending", "comment_id": 5}, 0, "corrupt"),        # B065
])
def test_journal_entries_that_are_oversized_or_inconsistent_are_corrupt(tmp_path, changes, pad, expected):
    j = _journal(tmp_path)
    _plant(tmp_path, j, pad, **changes)
    assert j.state(ISSUE, BODY) == expected
    if expected == "corrupt":
        assert j.claim(ISSUE, BODY) is None  # uncertain: never a new post


def test_journal_temp_file_is_created_exclusively_nofollow_and_private(tmp_path, monkeypatch):  # B066
    seen = []
    real_open = os.open

    def spy(path, flags, mode=0o777, **kw):
        if str(path).endswith(".tmp"):
            seen.append((flags, mode))
        return real_open(path, flags, mode, **kw)

    monkeypatch.setattr(os, "open", spy)
    assert _journal(tmp_path).claim(ISSUE, BODY) == 0
    (flags, mode), = seen
    assert flags & os.O_EXCL and flags & os.O_NOFOLLOW and mode == 0o600


@pytest.mark.parametrize("skew, ok", [(0, True), (300, True), (301, False), (-1, False), (True, False), (1.5, False)])
def test_reconcile_clock_skew_is_bounded(tmp_path, skew, ok):  # B069
    j = _journal(tmp_path)
    assert j.claim(ISSUE, BODY) == 0
    call = lambda: j.reconcile(ISSUE, BODY, [], is_trusted_request=lambda c: True, max_clock_skew_seconds=skew)
    if ok:
        assert call() is None
    else:
        with pytest.raises(JournalUnavailable, match="^journal-reconcile-invalid$"):
            call()


# ------------------------------------------------------------------------------ config
def _load(tmp_path, **overrides):
    return load_config(write_config(tmp_path, **overrides))


def test_config_baseline_is_valid(tmp_path):
    assert _load(tmp_path).enabled is True  # positive control for every config negative below


def test_config_integer_limits_reject_floats_even_when_integral(tmp_path):  # B016
    with pytest.raises(ConfigError, match="^config-session-ttl-seconds-invalid$"):
        _load(tmp_path, session_ttl_seconds=300.0)


@pytest.mark.parametrize("value", [0, -0.5, 120.5, 125])
def test_config_real_valued_timeouts_stay_inside_the_exclusive_inclusive_range(tmp_path, value):  # B018
    with pytest.raises(ConfigError, match="^config-github-timeout-seconds-invalid$"):
        _load(tmp_path, github_timeout_seconds=value)


def test_config_paths_with_a_nul_byte_are_refused(tmp_path):  # B020
    with pytest.raises(ConfigError, match="^config-journal-dir-invalid$"):
        _load(tmp_path, journal_dir=str(tmp_path / "j") + "\x00evil")


def _provider(**changes):
    return {"base_url": "https://127.0.0.1:9/", "wire": "agent-os-v1", "timeout_seconds": 10, **changes}


@pytest.mark.parametrize("changes, code", [
    ({"unexpected": 1}, "config-provider-unknown-key"),             # B022
    ({"model": 123}, "config-provider-model-invalid"),              # B027
    ({"ca_file": "relative/ca.pem"}, "config-provider-ca-file-invalid"),  # B028
    ({"ca_file": 7}, "config-provider-ca-file-invalid"),
])
def test_config_provider_section_fails_closed(tmp_path, changes, code):
    with pytest.raises(ConfigError, match=f"^{code}$"):
        _load(tmp_path, provider=_provider(**changes))
    assert _load(tmp_path, provider=_provider()).provider is not None  # positive control


def test_enabled_config_requires_a_lesson_data_source(tmp_path):  # B034
    with pytest.raises(ConfigError, match="^config-data-source-id-required$"):
        _load(tmp_path, data_source_id=None)


def test_enforcing_config_requires_provider_settings(tmp_path):  # B037
    with pytest.raises(ConfigError, match="^config-provider-required$"):
        _load(tmp_path, provider_base=None)
    assert _load(tmp_path, ceiling="observe", provider_base=None).provider is None  # observe needs none


# -------------------------------------------------------------------------------- HTTP
@pytest.mark.parametrize("timeout", ["5", True, None, 0, -1.5, MAX_TIMEOUT_SECONDS + 1])
def test_http_timeout_must_be_a_real_number_in_range(timeout):  # B013
    with pytest.raises(ValueError, match="^http-timeout-invalid$"):
        UrllibHttpClient(timeout=timeout, max_response_bytes=1024)
    assert UrllibHttpClient(timeout=5, max_response_bytes=1024) is not None


# ------------------------------------------------------------------------ GitHub transport
@pytest.mark.parametrize("token", ["abc def", "abc\r\ndef", "abc\n", " ", ""])
def test_token_with_whitespace_or_line_breaks_is_unavailable(token):  # B040
    with pytest.raises(GitHubTransportError, match="^github-token-unavailable$"):
        env_token_source({"GITHUB_TOKEN": token})()
    assert env_token_source({"GITHUB_TOKEN": "ghs_ok"})() == "ghs_ok"


@pytest.mark.parametrize("repository", ["noslash", "a/b/c", "", 7])
def test_transport_repository_must_be_owner_slash_name(repository):  # B041
    with pytest.raises(ValueError, match="^github-repository-invalid$"):
        GitHubRestTransport(Scripted(), repository=repository, token_source=lambda: "t")


def test_post_response_without_an_integer_id_is_an_invalid_response():  # B049
    _, t = scripted_transport(HttpResponse(201, {}, json.dumps({"id": "7"}).encode()))
    with pytest.raises(GitHubTransportError, match="^github-response-invalid$"):
        t.post_comment(ISSUE, "hello")
    _, t = scripted_transport(HttpResponse(200, {}, json.dumps({"id": "5"}).encode()))
    with pytest.raises(GitHubTransportError, match="^github-response-invalid$"):
        t.read_comment(5)


@pytest.mark.parametrize("body", ["", 123, None])
def test_empty_or_non_string_comment_bodies_never_reach_the_network(body):  # B050
    http, t = scripted_transport()
    with pytest.raises(GitHubTransportError, match="^github-comment-body-invalid$"):
        t.post_comment(ISSUE, body)
    assert http.calls == []


@pytest.mark.parametrize("batch", [[1, 2], [{"id": 1}, "x"], {"id": 1}])
def test_malformed_comment_page_entries_fail_closed(batch):  # B054
    _, t = scripted_transport(HttpResponse(200, {}, json.dumps(batch).encode()))
    with pytest.raises(GitHubTransportError, match="^github-response-invalid$"):
        t.read_comment_page(ISSUE, 1)


# ----------------------------------------------------------------------- trusted host
def _meta(**changes):
    base = dict(task_id="task-1", repository="Blummer92/agent-os", linked_issue_numbers=(ISSUE,),
                task_reference=TASK_REF, hints={})
    base.update(changes)
    return TrustedTaskMetadata(**base)


@pytest.mark.parametrize("changes, code", [
    ({"task_id": "bad id"}, "task-id-invalid"),                     # B071
    ({"task_id": "a/b"}, "task-id-invalid"),
    ({"task_id": "a" * 129}, "task-id-invalid"),
    ({"task_reference": "   "}, "task-reference-invalid"),         # B074
    ({"hints": {"ecosystem_hints": tuple("h%d" % i for i in range(21))}}, "task-hints-invalid"),  # B076
])
def test_trusted_task_metadata_validation(changes, code):
    with pytest.raises(ValueError, match=f"^{code}$"):
        _meta(**changes).validate()
    _meta().validate()
    _meta(hints={"ecosystem_hints": tuple("h%d" % i for i in range(20))}).validate()  # exactly 20 is allowed


def test_unverified_pending_claim_is_polled_once_and_never_adopted(tmp_path):  # B080
    service, sim, clock = build(tmp_path)

    def failed_post(issue, body):
        raise RuntimeError("connection reset before any response")
    service.transport.post_comment = failed_post
    assert service.host().start_task(meta()).observation.reason == "request-post-unconfirmed"
    restarted, _, _ = build(tmp_path, sim=sim, clock=clock)
    session = restarted.host().start_task(meta())
    assert session.observation.reason == "request-state-unconfirmed"
    assert sim.posts == 0 and restarted.transport.calls["post"] == 0
    assert restarted.transport.calls["read_issue"] == 1  # the observation is not re-run without an adopted request


def test_host_default_write_is_fsynced_and_replaces_atomically(tmp_path, monkeypatch):  # B082
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    target = tmp_path / "edited.py"
    _write_file(str(target), b"print(1)\n")
    assert target.read_bytes() == b"print(1)\n" and len(synced) >= 1
    assert [p.name for p in tmp_path.iterdir()] == ["edited.py"]  # no temp file left behind
