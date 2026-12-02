"""CKR6 Step 1: explicit negative safety contracts for surviving manual mutants.

Add to 08_Tooling/agent-os-execution-service/tests in a disposable pinned worktree.
No network, remote API calls, or production writes. Uses fixed local fixtures.
"""
from __future__ import annotations

import importlib.util
import io
import os
import stat
import zipfile
from pathlib import Path

import pytest

from agent_os_execution_service.ckr6_production import http, journal, observability


# B001: block *all* unapproved verbs, not just DELETE.
@pytest.mark.parametrize("method", ["PUT", "PATCH", "HEAD", "OPTIONS", "DELETE", "TRACE"])
def test_http_unapproved_methods_rejected_before_network(monkeypatch, method):
    client = http.UrllibHttpClient(timeout=5, max_response_bytes=1024)

    class NeverOpen:
        def open(self, *_a, **_kw):
            pytest.fail("unapproved method reached HTTP opener")

    monkeypatch.setattr(client, "_opener", NeverOpen())
    with pytest.raises(http.HttpTransportError, match="^http-method-not-allowed$"):
        client.request(method, "https://api.example.test/path", headers={})


# B005: enforce exact 16-MiB production budget upper boundary.
def test_http_max_response_ceiling_plus_one_is_rejected():
    with pytest.raises(ValueError, match="^http-max-response-bytes-invalid$"):
        http.UrllibHttpClient(timeout=5, max_response_bytes=http.MAX_RESPONSE_BYTES_CEILING + 1)


# B006: inspect the *effective* TLS context before any network I/O.
def test_https_context_always_checks_hostname_and_ca(monkeypatch):
    observed = []

    class FakeTlsContext:
        check_hostname = None
        verify_mode = None

    def fake_context(*, cafile=None):
        context = FakeTlsContext()
        observed.append((cafile, context))
        return context

    monkeypatch.setattr(http.ssl, "create_default_context", fake_context)
    http.UrllibHttpClient(timeout=5, max_response_bytes=1024)
    assert len(observed) == 1
    assert observed[0][1].check_hostname is True
    assert observed[0][1].verify_mode == http.ssl.CERT_REQUIRED


# B012: reject malformed CA paths *before* invoking SSL.
@pytest.mark.parametrize("invalid_ca", ["", 3, False, object()])
def test_http_ca_file_malformed_types_rejected_before_ssl(monkeypatch, invalid_ca):
    def unexpected_ssl_context(*, cafile=None):
        pytest.fail("invalid CA-file value reached SSL initialization")

    monkeypatch.setattr(http.ssl, "create_default_context", unexpected_ssl_context)
    with pytest.raises(ValueError, match="^http-ca-file-invalid$"):
        http.UrllibHttpClient(timeout=5, max_response_bytes=1024, ca_file=invalid_ca)


# M06: both the new file and parent directory must be fsynced before return.
def test_journal_claim_fsyncs_file_then_directory(monkeypatch, tmp_path):
    original_fsync = journal.os.fsync
    order = []

    def observing_fsync(fd):
        mode = journal.os.fstat(fd).st_mode
        if stat.S_ISREG(mode):
            order.append("file")
        elif stat.S_ISDIR(mode):
            order.append("directory")
        return original_fsync(fd)

    j = journal.FileTaskRequestJournal(str(tmp_path / "journal"), task_id="fsync-guard")
    monkeypatch.setattr(journal.os, "fsync", observing_fsync)
    assert j.claim(4026, "test-claim-body") == 0
    assert order == ["file", "directory"], "durable claim requires file fsync before directory fsync"
    assert j.state(4026, "test-claim-body") == "pending"


def test_journal_record_fsyncs_file_then_directory(monkeypatch, tmp_path):
    j = journal.FileTaskRequestJournal(str(tmp_path / "journal"), task_id="fsync-guard")
    assert j.claim(4026, "test-record-body") == 0
    original_fsync = journal.os.fsync
    order = []

    def observing_fsync(fd):
        mode = journal.os.fstat(fd).st_mode
        if stat.S_ISREG(mode):
            order.append("file")
        elif stat.S_ISDIR(mode):
            order.append("directory")
        return original_fsync(fd)

    monkeypatch.setattr(journal.os, "fsync", observing_fsync)
    j.record(4026, "test-record-body", 99)
    assert order == ["file", "directory"]
    assert j.state(4026, "test-record-body") == "recorded"


# M10: safe-looking secrets may not be emitted merely because they are finite codes.
@pytest.mark.parametrize("field", ["secret", "credential", "password", "token", "prompt", "lesson_text"])
def test_observability_never_exports_sensitive_event_keys(field):
    clean = observability.sanitize_event({"event": "receipt-issued", "reason": "ok", field: "canary-123"})
    assert clean == {"event": "receipt-issued", "reason": "ok"}


# M12: disabled mode must return before journal/network/lesson/provider dependencies.
def test_disabled_factory_has_no_active_io_dependencies(monkeypatch, tmp_path):
    from agent_os_execution_service.ckr6_production import factory
    from ckr6_production_env import write_config

    env = write_config(tmp_path, enabled=False, provider_base=None)
    for key in ("GITHUB_TOKEN", "NOTION_TOKEN", "AGENT_OS_CKR6_PROVIDER_CREDENTIAL"):
        env.pop(key, None)

    def forbidden(*_a, **_kw):
        pytest.fail("disabled CKR6 constructed an active trusted dependency")

    for attr in ("FileTaskRequestJournal", "UrllibHttpClient", "GitHubRestTransport",
                 "resolve_lesson_read_route", "_provider_backend"):
        monkeypatch.setattr(factory, attr, forbidden)
    service = factory.build_production_ckr6_service(env)
    assert service.config.enabled is False
    assert service.transport is service.lesson_reader is service.gateway is None
    assert not (tmp_path / "ckr6" / "journal").exists()


# B142-B151: directly exercise the pinned verifier, instead of only the CI caller.
@pytest.fixture()
def verify_junit():
    path = Path(__file__).resolve().parents[1] / "ckr6_policy" / "verifiers" / "junit_testcase_passed.py"
    spec = importlib.util.spec_from_file_location("ckr6_pinned_junit_verifier_step1", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.verify


TARGET = "tests.test_clock::test_restores_clock"
PASS_XML = b'<testsuite><testcase classname="tests.test_clock" name="test_restores_clock"/></testsuite>'


def zip_members(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, mode="w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return out.getvalue()


def check(verify, members, **overrides):
    arguments = {"junit_member": "exec.xml", "testcase": TARGET, **overrides}
    return verify(zip_members(members), "criterion-test", arguments)


def test_verifier_accepts_one_passed_exact_case(verify_junit):
    assert check(verify_junit, [("exec.xml", PASS_XML)]) is True


def test_verifier_rejects_extra_arguments_B142(verify_junit):
    assert check(verify_junit, [("exec.xml", PASS_XML)], unexpected="extra") is False


def test_verifier_rejects_too_many_members_B143(verify_junit):
    members = [(f"noise-{i}", b"") for i in range(256)] + [("exec.xml", PASS_XML)]
    assert check(verify_junit, members) is False


def test_verifier_rejects_duplicate_named_member_B144(verify_junit):
    members = [("exec.xml", PASS_XML), ("exec.xml", PASS_XML)]
    with pytest.warns(UserWarning, match="Duplicate name"):
        assert check(verify_junit, members) is False


def test_verifier_rejects_oversized_junit_member_B145(verify_junit):
    # This may also be caught by the bounded read, making B145 an equivalent mutant.
    assert check(verify_junit, [("exec.xml", PASS_XML + b" " * (4 * 1024 * 1024))]) is False



def test_verifier_oversized_member_rejected_before_decompression_B145(monkeypatch, verify_junit):
    # Even though a later bounded read also rejects this entry, policy must
    # reject a declared oversized ZIP member before opening/decompressing it.
    original_open = zipfile.ZipFile.open
    opened = []

    def traced_open(self, *args, **kwargs):
        mode = kwargs.get("mode", args[1] if len(args) > 1 else "r")
        if mode == "r":
            opened.append(args[0])
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", traced_open)
    payload = PASS_XML + b" " * (4 * 1024 * 1024)
    assert check(verify_junit, [("exec.xml", payload)]) is False
    assert not opened, "oversized ZIP member opened before size validation"

def test_verifier_rejects_directory_member_B146(verify_junit):
    # zipfile.open also rejects directory entries. This is defense in depth.
    assert check(verify_junit, [("exec.xml/", PASS_XML)], junit_member="exec.xml/") is False


def test_verifier_rejects_doctype_without_entities_B148(verify_junit):
    assert check(verify_junit, [("exec.xml", b"<!DOCTYPE testsuite>" + PASS_XML)]) is False


def test_verifier_rejects_entity_marker_even_inside_comment_B149(verify_junit):
    xml = PASS_XML.replace(b"</testsuite>", b"<!-- <!ENTITY canary> --></testsuite>")
    assert check(verify_junit, [("exec.xml", xml)]) is False


def test_verifier_rejects_duplicate_matching_testcases_B150(verify_junit):
    case = b'<testcase classname="tests.test_clock" name="test_restores_clock"/>'
    xml = b"<testsuite>" + case + case + b"</testsuite>"
    assert check(verify_junit, [("exec.xml", xml)]) is False


@pytest.mark.parametrize("outcome", ["failure", "error", "skipped"])
def test_verifier_rejects_nonpassed_exact_case_B151(verify_junit, outcome):
    xml = (b'<testsuite><testcase classname="tests.test_clock" name="test_restores_clock">'
           + f"<{outcome}/>".encode() + b"</testcase></testsuite>")
    assert check(verify_junit, [("exec.xml", xml)]) is False
