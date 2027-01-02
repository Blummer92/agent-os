"""Hosted-writer repair, publication, and mutation regression contracts.

Uses the original hosted writer fixture instead of copying the claim setup.
"""
from __future__ import annotations

import subprocess

import pytest

from agent_os_execution_service import ckr6_actions_hosted_writer as hosted
from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
from agent_os_execution_service.coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION, CodingWorkerResult, CodingWorkerStatus,
)
from test_ckr6_actions_prewrite import event
from test_ckr6_actions_receipt_guard import admitting_receipt
from test_ckr6_actions_hosted_writer import (
    _admitted,
    _workspace,
    _admitted_for,
    _bind_publish,
    _bound_publish_receipt,
    _lesson,
    _repo_root,
    _fake,
    _author,
    _row,
    _FakeNotion,
    _write,
    _fillers,
    _PUBLISH_DIFF,
    _DIFF,
)

# --- QA retest F52: hand-mutant survivor guards (labelled hand mutants) ---
# Each test pins the exact behaviour a surviving hand mutant removed:
# HM01/HM05/HM06 code command, HM08/HM09/HM10/HM11 publish command,
# HM14/HM15/HM17 lesson write, HM24 exclusion reuse, HM27 .github scope,
# HM28 event trust. HM04/HM16/HM19 are pinned by F29/F34-F36/F32 tests.

def test_f52_code_command_refuses_unconfirmed_repair(
        tmp_path, _admitted, monkeypatch):
    import argparse, json as _json
    ws = _workspace(tmp_path)
    out_dir = tmp_path / "out"; out_dir.mkdir()
    event_path = tmp_path / "event.json"; event_path.write_text(_json.dumps(event()))
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text(_json.dumps(_admitted))
    bundle = hosted.build_guidance_bundle(
        _admitted, {"status": "not-needed", "selected_lessons": []}, None)
    guidance_path = tmp_path / "bundle.json"
    guidance_path.write_text(_json.dumps(bundle))

    class Transport:
        def read_json(self, path, params):
            if path.endswith("/check-runs"):
                return {"check_runs": [
                    {"name": "unit", "conclusion": "cancelled"},
                    {"name": "slow", "conclusion": "timed_out"},
                    {"name": "lint", "conclusion": "success"}]}
            if path.endswith("/status"):
                return {"state": "success", "statuses": []}
            raise AssertionError(path)

        def read_issue(self, _n):
            return {"title": "t", "body": "b"}

    monkeypatch.setattr(hosted, "_require_trusted_event", lambda: None)
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.delenv("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", raising=False)
    monkeypatch.setenv("CKR4_MODEL_API_KEY", "k")
    monkeypatch.setenv("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED", "true")
    monkeypatch.setattr(hosted, "_transport_and_reader",
                        lambda: (Transport(), object()))
    monkeypatch.setattr(hosted, "_pr_files", lambda *_a: ("mod.py",))
    def unexpected_provider(**_kwargs):
        pytest.fail("unconfirmed repair reached provider construction")

    monkeypatch.setattr(hosted, "OpenAIResponsesCodingProvider", unexpected_provider)
    args = argparse.Namespace(
        event=str(event_path), receipt=str(receipt_path),
        workspace=str(ws), state=str(tmp_path / "state"),
        out=str(out_dir), guidance=str(guidance_path))
    with pytest.raises(hosted.HostedWriterBlocked, match="failed-repair-reentry-unconnected"):
        hosted._cli_code(args)


def _f52_publish_setup(tmp_path, _admitted, monkeypatch, *, head=None,
                       draft=True, status="completed", patch_bytes=b"diff"):
    import argparse, io, json as _json, urllib.request
    comments, git_calls = [], []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        if req.get_method() == "GET":
            return Resp(_json.dumps(
                {"head": {"sha": head or _admitted["head_sha"],
                          "ref": "agent/x"}, "draft": draft}).encode())
        body = _json.loads(req.data)
        if "body" in body:
            comments.append(body["body"])
        return Resp(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ep = _bind_publish(monkeypatch, tmp_path, _admitted,
                       pull_head=head, draft=draft)
    real_git = hosted._git

    def recording_git(workspace, *argv, **kw):
        git_calls.append(argv)
        return real_git(workspace, *argv, **kw)

    monkeypatch.setattr(hosted, "_git", recording_git)
    receipt = tmp_path / "receipt.json"
    receipt.write_text(_json.dumps(_admitted))
    result = tmp_path / "result.json"
    result.write_text(_json.dumps({"status": status,
                                   "changed_paths": ["mod.py"]}))
    patch = tmp_path / "p.patch"; patch.write_bytes(patch_bytes)
    args = argparse.Namespace(event=str(ep), receipt=str(receipt),
                              result=str(result), patch=str(patch),
                              workspace=str(tmp_path / "pub"))
    return args, comments, git_calls


def test_f52_publish_rechecks_head_and_draft(tmp_path, _admitted, monkeypatch):
    # HM08: a moved head refuses publication before any git work.
    args, comments, git_calls = _f52_publish_setup(
        tmp_path, _admitted, monkeypatch, head="b" * 40)
    with pytest.raises(hosted.HostedWriterBlocked, match="publish-binding-refused"):
        hosted._cli_publish(args)
    assert not git_calls and not comments
    # HM09: a non-draft PR refuses publication the same way.
    args, comments, git_calls = _f52_publish_setup(
        tmp_path, _admitted, monkeypatch, draft=False)
    with pytest.raises(hosted.HostedWriterBlocked, match="publish-binding-refused"):
        hosted._cli_publish(args)
    assert not git_calls and not comments


def test_f52_publish_patch_size_limit(tmp_path, _admitted, monkeypatch):
    # HM11: an oversized patch artifact is refused before apply/push.
    args, comments, git_calls = _f52_publish_setup(
        tmp_path, _admitted, monkeypatch,
        patch_bytes=b"x" * (hosted._MAX_PATCH_BYTES + 1))
    with pytest.raises(hosted.HostedWriterBlocked, match="patch-oversized"):
        hosted._cli_publish(args)
    assert not git_calls


def test_f52_publish_push_is_never_forced(tmp_path, _admitted, monkeypatch):
    # HM10: end-to-end publish against a local bare remote; the recorded
    # push argv carries no --force and the branch advances normally.
    import argparse, io, json as _json, urllib.request
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    work = tmp_path / "seed"; work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    (work / "mod.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "-c", "user.email=t@t",
                    "-c", "user.name=t", "commit", "-qm", "base"], check=True)
    head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    subprocess.run(["git", "-C", str(work), "push", "-q", str(remote),
                    "HEAD:refs/heads/agent/x"], check=True)
    receipt_data = _admitted_for(head)
    comments, git_calls = [], []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        if req.get_method() == "GET":
            return Resp(_json.dumps(
                {"head": {"sha": head, "ref": "agent/x"},
                 "draft": True}).encode())
        body = _json.loads(req.data)
        if "body" in body:
            comments.append(body["body"])
        return Resp(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ep = _bind_publish(monkeypatch, tmp_path, receipt_data)
    real_git = hosted._git

    def shim(workspace, *argv, **kw):
        git_calls.append(argv)
        if argv and argv[0] in ("fetch", "push"):
            argv = tuple(str(remote) if a == "origin" else a for a in argv)
            return subprocess.run(
                ["git", "-C", str(workspace), *argv],
                check=True, capture_output=True, timeout=60).stdout
        return real_git(workspace, *argv, **kw)

    monkeypatch.setattr(hosted, "_git", shim)
    receipt = tmp_path / "receipt.json"
    receipt.write_text(_json.dumps(receipt_data))
    result = tmp_path / "result.json"
    result.write_text(_json.dumps({"status": "completed",
                                   "changed_paths": ["mod.py"]}))
    patch = tmp_path / "p.patch"; patch.write_text(_PUBLISH_DIFF)
    out = hosted._cli_publish(argparse.Namespace(
        event=str(ep), receipt=str(receipt), result=str(result),
        patch=str(patch), workspace=str(tmp_path / "pub")))
    assert out["status"] == "published" and out["published"] is True
    pushes = [a for a in git_calls if a and a[0] == "push"]
    assert len(pushes) == 1
    assert "--force" not in pushes[0] and "-f" not in pushes[0]
    pushed = subprocess.run(
        ["git", "-C", str(remote), "rev-parse", "refs/heads/agent/x"],
        capture_output=True, text=True, check=True).stdout.strip()
    assert pushed == out["new_head"] != head


def test_f52_lesson_scan_page_size_and_readback_verification(_admitted):
    lesson, status = _author(_admitted)
    assert status == "authored"
    # HM15: the duplicate scan asks Notion for full 100-row pages.
    notion = _FakeNotion(_fillers(3))
    receipt = _write(lesson, notion)
    assert receipt["status"] == "written"
    queries = [p for _m, path, p in notion.log if path.endswith("/query")]
    assert queries and all(p["page_size"] == 100 for p in queries)
    # HM17: a readback that does not match is reported unverified.
    class LyingNotion(_FakeNotion):
        def __call__(self, token, method, path, payload=None):
            status, page = super().__call__(token, method, path, payload)
            if method == "GET":
                page = dict(page)
                page["properties"] = dict(page["properties"])
                page["properties"]["Status"] = {"select": {"name": "New"}}
                page["properties"]["Surface Before Work?"] = {
                    "checkbox": False}
            return status, page

    receipt = _write(lesson, LyingNotion(_fillers(3)))
    assert receipt["status"] == "written-unverified"
    assert receipt["readback_verified"] is False


def test_f52_near_duplicate_similarity_threshold(_admitted):
    # HM14: similarity exactly 0.5 (3 shared of 6 union, shared < 4 so no
    # containment clause, dissimilar titles) is a near-duplicate.
    lesson, status = _author(_admitted, changes={
        "title": "Lease fencing",
        "what_happened": "Two scheduler workers held one lease at once.",
        "what_to_do_next_time": "Hold the lease fencing token while working.",
        "guardrail": "Hold lease fencing.",
        "supporting_cases": ("Apply when lease fencing scheduler; "
                             "Do not apply to prose edits")})
    assert status == "authored", status
    existing = _row(
        "Fencing token expiry",
        "Apply when lease fencing token; Do not apply to prose",
        "Scheduler fencing token expiry.", owner="x")
    with pytest.raises(hosted.HostedWriterBlocked, match="near-duplicate"):
        _write(lesson, _FakeNotion([existing]))


def test_f52_exclusion_reuse_and_event_trust_and_github_scope(
        tmp_path, _admitted, monkeypatch):
    # HM24: an exclusion reusing positive words can veto genuine matches.
    assert hosted.supporting_cases_retrievable(
        "Apply when scheduler lease fencing; "
        "Do not apply to prose edits") is True
    assert hosted.supporting_cases_retrievable(
        "Apply when scheduler lease fencing; "
        "Do not apply to scheduler lease") is False
    # HM28: only issue_comment events on main in this repository are trusted.
    monkeypatch.setenv("GITHUB_REPOSITORY", hosted.GITHUB_REPOSITORY)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/agent/x")
    with pytest.raises(hosted.HostedWriterBlocked, match="event-untrusted"):
        hosted._require_trusted_event()
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    hosted._require_trusted_event()
    # HM27: .github is forbidden in the request contract and at capture,
    # even when a caller lists it inside the allowed scope.
    request = hosted.build_worker_request(_admitted, ("mod.py",))
    assert ".github" in request.forbidden_paths
    ws = _workspace(tmp_path)
    (ws / ".github").mkdir()
    (ws / ".github" / "x.yml").write_text("name: x\n")
    with pytest.raises(hosted.HostedWriterBlocked, match="out-of-scope"):
        hosted.capture_patch(ws, (".github", "mod.py"))


def test_f52_generic_body_without_anchor_overlap_rejected(_admitted):
    # HM22: specific-sounding body text that shares no mechanism tokens
    # with the title/cases (and names no changed path) is generic.
    lesson, status = _author(_admitted, changes={
        "what_happened": "The database migration rollback restored a stale snapshot.",
        "what_to_do_next_time": "Snapshot the database before every migration rollback.",
        "guardrail": "Require a verified snapshot before migration rollback."})
    assert lesson is None and status == "rejected:lesson-generic"


# --- F52 mutmut campaign exact pins (positive + negative lanes) ---
# The campaign's first CI run died in the isolated baseline before any
# mutant ran; these pin the target functions' exact boundaries and
# strings so the mutants mutmut generates there are killed, not triaged.

def test_f52_mutmut_parse_claude_version_boundaries():
    assert hosted.parse_claude_version("2.1.233 (Claude Code)") == "2.1.233"
    assert hosted.parse_claude_version("v9.9.9") == "9.9.9"
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-claude-version-too-old$"):
        hosted.parse_claude_version("2.1.232 (Claude Code)")
    for bad in ("garbage", "", None, 2133, b"2.1.358"):
        with pytest.raises(hosted.HostedWriterBlocked,
                           match="^hosted-writer-provider-unavailable$"):
            hosted.parse_claude_version(bad)


def test_f52_mutmut_ci_failure_evidence_pagination_and_caps():
    calls = []

    class Paged:
        def read_json(self, path, params):
            calls.append((path, dict(params)))
            if path.endswith("/check-runs"):
                page = int(params["page"])
                return {"check_runs": [
                    {"name": f"job-{page}-{i}",
                     "conclusion": "failure" if i == 0 else "success"}
                    for i in range(100)]}
            return {"state": "success", "statuses": []}

    evidence = hosted.ci_failure_evidence(Paged(), "a" * 40)
    assert [f["name"] for f in evidence["failures"]] == [
        f"job-{page}-0" for page in range(1, 6)]
    assert evidence["head_sha"] == "a" * 40
    assert calls[0] == (
        "/repos/" + hosted.GITHUB_REPOSITORY + "/commits/" + "a" * 40
        + "/check-runs", {"per_page": "100", "page": "1"})
    assert calls[-1][0].endswith("/status")
    assert calls[-1][1] == {"per_page": "100"}
    # Exactly pages 1-5, then the status read: no page is skipped,
    # repeated, or read past the bound.
    assert [params.get("page") for _path, params in calls] == [
        "1", "2", "3", "4", "5", None]

    class Many:
        def read_json(self, path, params):
            if path.endswith("/check-runs"):
                return {"check_runs": [
                    {"name": f"f{i}", "conclusion": "failure"}
                    for i in range(25)]}
            return {"state": "failure", "statuses": [
                {"context": "agg", "state": "failure"},
                {"context": "agg", "state": "success"},
                {"context": "other", "state": "success"},
                {"context": "other", "state": "failure"}]}

    capped = hosted.ci_failure_evidence(Many(), "b" * 40)
    assert len(capped["failures"]) == 20
    assert capped["failures"][0] == {
        "name": "f0", "conclusion": "failure", "source": "check-run"}
    assert capped["failures"][-1]["name"] == "f19"

    class Broken:
        def read_json(self, path, params):
            if path.endswith("/check-runs"):
                raise RuntimeError("boom")
            return {"state": "error"}

    assert hosted.ci_failure_evidence(Broken(), "c" * 40) == {
        "head_sha": "c" * 40, "failures": [{
            "name": "combined-commit-status", "conclusion": "error",
            "source": "commit-status"}]}

    class Malformed:
        def read_json(self, path, params):
            if path.endswith("/check-runs"):
                return {"check_runs": "nope"}
            return {"state": "success", "statuses": "nope"}

    assert hosted.ci_failure_evidence(Malformed(), "c" * 40) is None


def test_f52_mutmut_ci_failure_context_exact(_admitted):
    evidence = {"head_sha": "a" * 40, "failures": [
        {"name": "unit", "conclusion": "failure", "source": "check-run"},
        {"name": "agg", "conclusion": "error", "source": "commit-status"}]}
    assert hosted.ci_failure_context(object(), "a" * 40,
                                     evidence=evidence) == (
        "Failing checks at the admitted head " + "a" * 40
        + " (untrusted CI evidence, repair these):\n"
        "- unit: failure (check-run)\n- agg: error (commit-status)")
    assert hosted.ci_failure_context(object(), "a" * 40,
                                     evidence={}) == ""
    long = {"failures": [{"name": "x" * 5000, "conclusion": "failure",
                          "source": "check-run"}]}
    assert len(hosted.ci_failure_context(object(), "a" * 40,
                                         evidence=long)) == 4000
    secret = {"failures": [{"name": "password = \"" + _fake(14) + "\"",
                            "conclusion": "failure", "source": "check-run"}]}
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-ci-evidence-contains-secret$"):
        hosted.ci_failure_context(object(), "a" * 40, evidence=secret)


def test_f52_mutmut_implementation_packet_exact(_admitted):
    packet = hosted.implementation_packet(
        _admitted, {"title": "T", "body": "B"}, ("a.py", "b.py"))
    assert packet == {
        "objective": "T\n\nB", "operation": "implement", "ci_failure": "",
        "issue_number": _admitted["linked_issue_number"],
        "pr_number": _admitted["pr_number"],
        "head_sha": _admitted["head_sha"],
        "task_digest": _admitted["task_digest"],
        "allowed_paths": ["a.py", "b.py"],
        "instructions": (
            "Implement the scoped change in allowed_paths only. "
            "Do not merge, push, or use shell, Git, or external writes. "
            "Report blocked with a reason if the scope cannot contain "
            "the fix.")}
    at_bound = hosted.implementation_packet(
        _admitted, {"title": "t" * 500, "body": "b" * 24000}, ("mod.py",))
    assert "truncated" not in at_bound["objective"]
    assert len(at_bound["objective"]) == 500 + 2 + 24000
    over = hosted.implementation_packet(
        _admitted, {"title": "t" * 501, "body": "b" * 24001},
        ("mod.py",), ci_failure="ci text")
    assert over["operation"] == "repair"
    assert over["objective"].startswith(
        "t" * 500 + " [title truncated at bound]\n\n")
    assert "[objective truncated at bound]\n\nci text" in over["objective"]
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-scope-contains-secret$"):
        hosted.implementation_packet(
            _admitted, {"title": "T", "body": "B"},
            ("password = \"" + _fake(14) + "\".py",))


def test_f52_mutmut_supporting_cases_thresholds():
    retrievable = hosted.supporting_cases_retrievable
    assert retrievable(
        "Apply when scheduler lease fencing; "
        "Do not apply to prose edits") is True
    assert retrievable(
        "Apply when scheduler lease; Do not apply to prose edits") is False
    assert retrievable(
        "Apply when scheduler lease fencing; Do not apply to prose") is False
    assert retrievable(
        "Apply whenever scheduler lease fencing; "
        "Do not apply to prose edits") is False
    assert retrievable(
        "Apply when scheduler lease fencing; "
        "Never apply to prose edits") is False
    assert retrievable("Apply when scheduler lease fencing") is False
    assert retrievable(
        "Apply when scheduler lease fencing; Do not apply to prose edits; "
        "extra clause here") is False
    for bad in (None, 42, "Apply when scheduler lease fencing;\n"
                "Do not apply to prose edits",
                "Apply when scheduler\tlease fencing; "
                "Do not apply to prose edits"):
        assert retrievable(bad) is False
    # Long positive clause: >10 case tokens needs >=2 sentence markers
    # ("when" is one); exactly 10 tokens needs none.
    assert retrievable(
        "Apply when alpha bravo charlie delta echo foxtrot golf hotel "
        "india juliet; Do not apply to prose edits") is True
    assert retrievable(
        "Apply when alpha bravo charlie delta echo foxtrot golf hotel "
        "india juliet kilo lima; Do not apply to prose edits") is False
    assert retrievable(
        "Apply when alpha bravo charlie delta echo foxtrot golf hotel "
        "india juliet kilo because lima; "
        "Do not apply to prose edits") is True


def test_f52_mutmut_secret_scan_and_redact_exact():
    for bad in (None, 42, b"password", ""):
        assert hosted.contains_secret(bad) is False
    quoted = "password = \"" + _fake(14) + "\""
    assert hosted.contains_secret(quoted) is True
    text = ("keep\n-----BEGIN RSA PRIVATE KEY-----\nabc123\n"
            "-----END RSA PRIVATE KEY-----\n" + quoted + "\nkeep2")
    assert hosted.redact_secrets(text) == (
        "keep\n[redacted secret-looking line]\n"
        "[redacted secret-looking line]\n"
        "[redacted secret-looking line]\n"
        "[redacted secret-looking line]\nkeep2")
    block = "password: |\n  " + _fake(20) + "\nnext: ok"
    assert hosted.redact_secrets(block) == (
        "password: |\n[redacted secret-looking line]\nnext: ok")
    pending = "\"api_key\":\n  \"" + _fake(14) + "\"\nafter"
    assert hosted.redact_secrets(pending) == (
        "\"api_key\":\n[redacted secret-looking line]\nafter")


def test_f52_mutmut_patch_scan_input_forms():
    scan = hosted.patch_added_lines_contain_secret
    for bad in (None, 42, ["+x = 1"], ""):
        assert scan(bad) is False
    assert scan(b"+x = 1\n") is False
    joined = "+password: |\n+  " + _fake(20) + "\n"
    assert scan(joined) is True
    assert scan(joined.encode()) is True
    assert scan(bytearray(joined.encode())) is True
    assert scan("+++ b/password = \"" + _fake(14) + "\"\n+x = 1\n") is True


def test_f52_mutmut_trusted_event_each_variable(monkeypatch):
    good = {"GITHUB_REPOSITORY": hosted.GITHUB_REPOSITORY,
            "GITHUB_EVENT_NAME": "issue_comment",
            "GITHUB_REF": "refs/heads/main"}
    for name, value in good.items():
        monkeypatch.setenv(name, value)
    hosted._require_trusted_event()
    for name in good:
        monkeypatch.setenv(name, "wrong")
        with pytest.raises(hosted.HostedWriterBlocked,
                           match="^hosted-writer-event-untrusted$"):
            hosted._require_trusted_event()
        monkeypatch.setenv(name, good[name])
        monkeypatch.delenv(name)
        with pytest.raises(hosted.HostedWriterBlocked,
                           match="^hosted-writer-event-untrusted$"):
            hosted._require_trusted_event()
        monkeypatch.setenv(name, good[name])


def test_f52_mutmut_capture_patch_scope_and_size(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    assert hosted.capture_patch(ws, ("mod.py",)) == (b"", ())
    (ws / "src").mkdir()
    (ws / "src" / "mod.py").write_text("y = 2\n")
    patch, changed = hosted.capture_patch(ws, ("src",))
    assert changed == ("src/mod.py",) and b"y = 2" in patch
    (ws / "srcx").mkdir()
    (ws / "srcx" / "mod.py").write_text("z = 3\n")
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-patch-out-of-scope$"):
        hosted.capture_patch(ws, ("src",))
    full, _changed = hosted.capture_patch(ws, ("src", "srcx"))
    monkeypatch.setattr(hosted, "_MAX_PATCH_BYTES", len(full))
    hosted.capture_patch(ws, ("src", "srcx"))
    monkeypatch.setattr(hosted, "_MAX_PATCH_BYTES", 1)
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-patch-oversized$"):
        hosted.capture_patch(ws, ("src", "srcx"))


# --- Negative-lane mutmut survivors at 7127fb81: exact pins ---
# Each assertion below is the smallest input that distinguishes the
# surviving mutant from the original (operator, boundary, case, or
# exact string); equivalent survivors were removed by simplifying
# redact_secrets instead of pinning unobservable behavior.

def test_negative_mutmut_contains_secret_exact_boundaries():
    # A CLI flag value that is itself flag-like is not a credential,
    # even though it is not a placeholder: both conditions must hold
    # and the prefix checked is exactly "-".
    assert hosted.contains_secret("--password -abcdef123") is False
    # Curl user: a short non-placeholder value is not enough (all
    # three conditions must hold); exactly 8 secret-looking chars is.
    assert hosted.contains_secret("curl -u bob:" + _fake(6)) is False
    assert hosted.contains_secret("curl -u bob:" + _fake(8)) is True
    # A YAML block under a non-sensitive name is not a secret, even
    # with a non-placeholder value.
    assert hosted.contains_secret("note: |\n  abcdef123456") is False


def test_negative_mutmut_redact_secrets_exact():
    redacted = "[redacted secret-looking line]"
    # "X" is not a diff sign: an Xpassword block header is not
    # sensitive, so nothing here is redacted.
    text = "Xpassword: |\n  ordinary value here\nkeep"
    assert hosted.redact_secrets(text) == text
    # Uppercase sensitive names still open a block and a pending
    # value, at line start and as a quoted key after other text;
    # the lowercase quoted key after other text does the same.
    for header in ("Password: |", "Password:",
                   'x = {"api_key":', 'x = {"Password":'):
        assert hosted.redact_secrets(
            header + "\n  plain words here\nkeep") == (
            header + "\n" + redacted + "\nkeep")
    # Indent is a difference, not a sum: a long dedented line ends
    # the block and is kept.
    assert hosted.redact_secrets(
        "password: |\n  plain words\nnext_line_is_long: ok") == (
        "password: |\n" + redacted + "\nnext_line_is_long: ok")
    # One diff sign is stripped before header/pending detection,
    # including on +++ / --- headers.
    for header in ("+password: |", "+++password: |", "---password: |",
                   '+"api_key":'):
        assert hosted.redact_secrets(
            header + "\n  plain words here\nkeep") == (
            header + "\n" + redacted + "\nkeep")


def test_negative_mutmut_patch_scan_headers_exact():
    scan = hosted.patch_added_lines_contain_secret
    secret = "ghp_" + _fake(36)
    # A secret in the diff header alone blocks, with a clean +++
    # header and clean added lines.
    assert scan("diff --git a/" + secret + ".py b/" + secret + ".py\n"
                "+++ b/mod.py\n+x = 1\n") is True
    # The +++ header is not an added line: it cannot join with the
    # next added line to form an assignment.
    assert scan("+++ password =\n+  \"" + _fake(14) + "\"\n") is False
    # Per-line scanning is not subsumed by the joined scan: joining
    # lets the first assignment consume the second assignment's
    # name as its value, hiding it from the joined scan.
    assert scan("+note =\n+password = \"" + _fake(14) + "\"\n") is True


def test_negative_mutmut_capture_patch_exact(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    # A changed path that is exactly ".github" (a file, not a
    # directory) is refused with the exact code, even when the
    # caller lists it inside the allowed scope.
    (ws / ".github").write_text("name: x\n")
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-patch-out-of-scope$"):
        hosted.capture_patch(ws, (".github", "mod.py"))
    # Exact git argv is the scope/binary fence: stage exactly the
    # changed pathspecs (all changes, "--" so a dash path is not an
    # option), then diff the index with binary patches included.
    calls = []
    monkeypatch.setattr(hosted, "workspace_changed_paths",
                        lambda _ws: ("mod.py",))

    def fake_git(workspace, *args, **kw):
        calls.append((workspace, args))
        if "--raw" in args:
            return b":100644 100644 abc def M\0mod.py\0"
        return b"patch-bytes" if args[0] == "diff" else b""

    monkeypatch.setattr(hosted, "_git", fake_git)
    assert hosted.capture_patch(ws, ("mod.py",)) == (
        b"patch-bytes", ("mod.py",))
    assert calls == [
        (ws, ("add", "-A", "--", "mod.py")),
        (ws, ("diff", "--cached", "--raw", "-z", "--no-renames",
              "--no-ext-diff", "--no-textconv")),
        (ws, ("diff", "--cached", "--binary", "--no-renames",
              "--no-ext-diff", "--no-textconv"))]


# --- Positive-lane mutmut survivors at 8432d921: exact pins ---
# Each assertion is the smallest input that distinguishes the surviving
# mutant from the original. The two timeout mutants were in the
# check-run pagination loop (increment/break mutations hung the
# unbounded fakes); pagination is now a bounded page range, and the
# exact call sequences below kill its skip/repeat/overrun mutants
# instead of hanging.

def test_positive_mutmut_parse_claude_version_minimum_source(monkeypatch):
    import sys
    import types

    name = "workflow_scheduler.execution.claude_code_executor_adapter"
    # The minimum comes from the adapter, not the fallback: with an
    # adapter minimum of 3.0.0, 2.9.9 is too old even though it is
    # above the 2.1.233 fallback.
    fake = types.ModuleType(name)
    fake.MINIMUM_CLAUDE_CODE_VERSION = (3, 0, 0)
    monkeypatch.setitem(sys.modules, name, fake)
    assert hosted.parse_claude_version("3.0.0 (Claude Code)") == "3.0.0"
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-claude-version-too-old$"):
        hosted.parse_claude_version("2.9.9 (Claude Code)")
    # When the adapter cannot be imported, the fallback minimum is
    # exactly 2.1.233: that version passes, one patch below refuses.
    monkeypatch.setitem(sys.modules, name, None)
    assert hosted.parse_claude_version("2.1.233 (Claude Code)") == "2.1.233"
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-claude-version-too-old$"):
        hosted.parse_claude_version("2.1.232 (Claude Code)")


def test_positive_mutmut_ci_failure_evidence_exact_sources():
    calls = []

    class Transport:
        def __init__(self, check, status):
            self.check = check
            self.status = status

        def read_json(self, path, params):
            calls.append((path, dict(params)))
            return self.check if path.endswith("/check-runs") else self.status

    class DictSubclass(dict):
        pass

    head = "a" * 40
    check_path = ("/repos/" + hosted.GITHUB_REPOSITORY + "/commits/"
                  + head + "/check-runs")
    status_path = ("/repos/" + hosted.GITHUB_REPOSITORY + "/commits/"
                   + head + "/status")
    both_calls = [(check_path, {"per_page": "100", "page": "1"}),
                  (status_path, {"per_page": "100"})]
    failure_run = {"name": "unit", "conclusion": "failure"}
    # Only an exact dict is a check-run payload: a dict subclass is
    # malformed, so its failures are not read, but the status source
    # is still consulted exactly once.
    calls.clear()
    assert hosted.ci_failure_evidence(
        Transport(DictSubclass(check_runs=[failure_run]),
                  {"state": "success", "statuses": []}), head) is None
    assert calls == both_calls
    # Same exactness on the status payload.
    calls.clear()
    assert hosted.ci_failure_evidence(
        Transport({"check_runs": []},
                  DictSubclass(state="failure", statuses=[
                      {"context": "agg", "state": "failure"}])),
        head) is None
    assert calls == both_calls
    # A malformed check-run page stops pagination without discarding
    # the status source: a combined "failure" status (no per-context
    # list) is itself failure evidence.
    calls.clear()
    assert hosted.ci_failure_evidence(
        Transport({"check_runs": "nope"}, {"state": "failure"}), head) == {
        "head_sha": head, "failures": [{
            "name": "combined-commit-status", "conclusion": "failure",
            "source": "commit-status"}]}
    assert calls == both_calls
    # A short check-run page is the last page: exactly one check-run
    # read, then the status read.
    calls.clear()
    assert hosted.ci_failure_evidence(
        Transport({"check_runs": [failure_run]},
                  {"state": "success", "statuses": []}), head) == {
        "head_sha": head, "failures": [{
            "name": "unit", "conclusion": "failure",
            "source": "check-run"}]}
    assert calls == both_calls


def test_positive_mutmut_ci_failure_evidence_status_list_exact():
    def evidence_for(statuses):
        class Transport:
            def read_json(self, path, params):
                if path.endswith("/check-runs"):
                    return {"check_runs": []}
                return {"state": "failure", "statuses": statuses}

        return hosted.ci_failure_evidence(Transport(), "a" * 40)

    agg_failure = {"context": "agg", "state": "failure"}
    other_failure = {"context": "other", "state": "failure"}
    expected_other = {"head_sha": "a" * 40, "failures": [{
        "name": "other", "conclusion": "failure",
        "source": "commit-status"}]}
    # A non-dict status entry is skipped, not the end of the list.
    assert evidence_for(["junk", other_failure]) == expected_other
    # The newest status per context wins: a later duplicate failure
    # for a context already seen as success is ignored, and scanning
    # continues to later contexts.
    assert evidence_for([{"context": "agg", "state": "success"},
                         agg_failure, other_failure]) == expected_other
    assert evidence_for([{"context": "agg", "state": "success"},
                         agg_failure]) is None


def test_positive_mutmut_ci_failure_context_exact_head_and_scan():
    calls = []

    class Transport:
        def read_json(self, path, params):
            calls.append((path, dict(params)))
            if path.endswith("/check-runs"):
                return {"check_runs": [
                    {"name": "unit", "conclusion": "failure"}]}
            return {"state": "success", "statuses": []}

    # With no evidence supplied, evidence is read for exactly the
    # admitted head, and the context names that head.
    assert hosted.ci_failure_context(Transport(), "a" * 40) == (
        "Failing checks at the admitted head " + "a" * 40
        + " (untrusted CI evidence, repair these):\n"
        "- unit: failure (check-run)")
    assert calls == [
        ("/repos/" + hosted.GITHUB_REPOSITORY + "/commits/" + "a" * 40
         + "/check-runs", {"per_page": "100", "page": "1"}),
        ("/repos/" + hosted.GITHUB_REPOSITORY + "/commits/" + "a" * 40
         + "/status", {"per_page": "100"})]
    # The secret scan covers exactly the first 20 failures (the cap
    # ci_failure_evidence itself returns): a secret-looking name in
    # the 20th failure refuses, in the 21st it is outside the scan.
    clean = [{"name": f"job-{i}", "conclusion": "failure",
              "source": "check-run"} for i in range(19)]
    secret = {"name": "password = \"" + _fake(14) + "\"",
              "conclusion": "failure", "source": "check-run"}
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-ci-evidence-contains-secret$"):
        hosted.ci_failure_context(
            object(), "a" * 40, evidence={"failures": clean + [secret]})
    context = hosted.ci_failure_context(
        object(), "a" * 40,
        evidence={"failures": clean + [clean[0], secret]})
    assert len(context.splitlines()) == 22


def test_positive_mutmut_implementation_packet_missing_and_bound(
        _admitted):
    # A missing title or body contributes nothing to the objective.
    assert hosted.implementation_packet(
        _admitted, {"title": None, "body": "B"},
        ("mod.py",))["objective"] == "B"
    assert hosted.implementation_packet(
        _admitted, {"title": "T", "body": None},
        ("mod.py",))["objective"] == "T"
    assert hosted.implementation_packet(
        _admitted, {}, ("mod.py",))["objective"] == ""
    # An over-bound body is cut so body plus truncation marker is
    # exactly the packet bound, not the bound plus the marker.
    marker = "\n[objective truncated at bound]"
    packet = hosted.implementation_packet(
        _admitted, {"title": "", "body": "b" * 30000}, ("mod.py",))
    assert packet["objective"] == "b" * (24000 - len(marker)) + marker
    assert len(packet["objective"]) == 24000


def test_positive_mutmut_supporting_cases_exact():
    retrievable = hosted.supporting_cases_retrievable
    # "X" is an ordinary letter, not a forbidden control character;
    # carriage return is forbidden like newline and tab.
    assert retrievable(
        "Apply when Xray scheduler lease fencing; "
        "Do not apply to prose edits") is True
    assert retrievable(
        "Apply when scheduler\rlease fencing; "
        "Do not apply to prose edits") is False
    # Exactly 11 case tokens is already a long clause: with only
    # "when" as a sentence marker it is a keyword list, not a
    # sentence, and is refused.
    assert retrievable(
        "Apply when alpha bravo charlie delta echo foxtrot golf hotel "
        "india juliet kilo; Do not apply to prose edits") is False
    # Every sentence marker counts: a long clause whose only markers
    # are "when" plus this word is a sentence. Corrupting any one
    # marker word leaves "when" alone and the clause is refused.
    for marker in ("is", "are", "was", "were", "but", "so", "because",
                   "while", "after", "before", "without", "until"):
        assert retrievable(
            "Apply when alpha bravo charlie delta echo foxtrot golf "
            f"hotel india juliet kilo {marker} lima; "
            "Do not apply to prose edits") is True, marker


# --- Negative-lane mutmut survivors at 3505300a: commented-YAML pins ---
# Each assertion is the smallest input that distinguishes the surviving
# mutant from the original, except the two proven-equivalent mutants
# eliminated by restructuring, documented in the last test below.

def test_negative_mutmut_yaml_inline_both_conditions():
    # contains_secret__mutmut_62 (and -> or): an inline block value
    # is a secret only when the name is sensitive AND the value is
    # not a placeholder; either condition alone is not enough.
    assert hosted.contains_secret(
        "description: > Abcdef123456") is False
    assert hosted.contains_secret(
        "password: > placeholder123") is False
    assert hosted.contains_secret("password: > Abcdef123456") is True


def test_negative_mutmut_redact_diff_sign_stripped_exactly_one():
    redacted = "[redacted secret-looking line]"
    # redact_secrets__mutmut_15 (line[1:] -> line[2:]): exactly one
    # diff sign is stripped before pending-name detection; stripping
    # two chars would leave "assword:", which is not sensitive, so
    # the pending value line would survive.
    for sign in "+-":
        assert hosted.redact_secrets(
            sign + "password:\n  plain words here\nkeep") == (
            sign + "password:\n" + redacted + "\nkeep")
    # redact_secrets__mutmut_18 ("+-" -> "XX+-XX"): "X" is not a
    # diff sign. Stripping it would expose a sensitive pending name
    # and redact the next line; the original keeps both lines.
    text = "Xpassword:\n  plain words here\nkeep"
    assert hosted.redact_secrets(text) == text


def test_negative_mutmut_redact_blank_line_in_live_block():
    redacted = "[redacted secret-looking line]"
    # redact_secrets__mutmut_64/68/69/70/71: a blank line inside a
    # live (non-comment) block is redacted whole, like the value
    # line after it. Replacing blank_in_live_block with None (64),
    # inverting the blank test (68), or dropping the "not" before
    # comment_involved (69) would keep the blank line; reading a
    # misspelled/uppercased key (70/71) raises KeyError on it.
    assert hosted.redact_secrets(
        "password: |\n\n  plain words here\nkeep") == (
        "password: |\n" + redacted + "\n" + redacted + "\nkeep")


def test_negative_mutmut_redact_blank_after_commented_value_kept():
    # redact_secrets__mutmut_60/61/62/63: a commented continuation
    # marks the block comment-involved, so a following blank line is
    # not a live-block blank and is kept. Recording None (60) or
    # False (63), or writing a misspelled/uppercased key (61/62),
    # leaves comment_involved falsy and the blank line is redacted.
    text = ("password: |\n#   rotate the credential regularly\n"
            "\nkeep")
    assert hosted.redact_secrets(text) == text


def test_negative_mutmut_redact_former_equivalent_sites_behavior():
    # redact_secrets__mutmut_36 (block_secret = False -> None) and
    # _48 (plain=False -> None) were proven equivalent: the initial
    # False was reassigned before any read when kind was not None
    # and read only for truthiness otherwise, and plain was read
    # only as the first operand of an or-chain. Both sites are
    # eliminated by restructuring rather than pinned: block_secret
    # is "kind is not None and (...)" with no initial value, and
    # _block_value_is_secret judges the value only (the "plain"
    # check lives at its _yaml_block_contains_secret caller, the
    # one place plain is not already short-circuited), so neither
    # False literal nor the equivalent kind=None mutant
    # (redact_secrets__mutmut_47) exists. Pins below cover
    # the observable behavior around both former sites.
    assert hosted.redact_secrets("ordinary line\nkeep") == (
        "ordinary line\nkeep")
    prose = "# password: |\n#   rotate the credential regularly\nkeep"
    assert hosted.redact_secrets(prose) == prose
    assert hosted.redact_secrets(
        "# password: |\n#   Abcdef123456\nkeep") == (
        "# password: |\n[redacted secret-looking line]\nkeep")
    # Live block content is the value by definition, subject to the
    # same candidate checks: ordinary multi-token prose under a live
    # header is secret, a placeholder or short value is not.
    assert hosted.contains_secret(
        "password: |\n  ordinary value here") is True
    assert hosted.contains_secret(
        "password: |\n  example words here") is False
    assert hosted.contains_secret("password: |\n  short") is False


def test_lesson_challenge_wired_into_hosted_writer(tmp_path, _admitted, monkeypatch):
    """Zachary 2026-12-31: implement the challenge in the writer. The
    Claude lane runs the existing host challenge route in request-review
    mode; proposals stage to the artifact, outcome recorded, lesson not
    switched off."""
    import argparse, json as _json
    from agent_os_execution_service import coding_worker_claude_scheduler_host as host_mod
    ws = _workspace(tmp_path)
    out_dir = tmp_path / "out"; out_dir.mkdir()
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text(_json.dumps(_admitted))
    event_path = tmp_path / "event.json"; event_path.write_text(_json.dumps(event()))
    captured = {}

    class FakeHost:
        def __init__(self, **kwargs):
            captured.update(kwargs)
        _invoke = staticmethod(lambda r: None)
        _verify = staticmethod(lambda *a: True)
        guided_launcher = staticmethod(lambda *a: None)

    monkeypatch.setattr(host_mod, "ProtectedClaudeCodingWorkerHost", FakeHost)
    monkeypatch.setattr(hosted, "_require_trusted_event", lambda: None)
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.setenv("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "k")
    monkeypatch.setenv("AGENT_OS_CKR6_HOSTED_WRITER_ENABLED", "true")
    monkeypatch.setenv("AGENT_OS_CLAUDE_EXECUTABLE", "/bin/true")
    monkeypatch.setenv("AGENT_OS_CLAUDE_VERSION", "2.1.358 (Claude Code)")
    monkeypatch.setattr(hosted, "_transport_and_reader", lambda: (
        type("T", (), {
            "read_issue": staticmethod(lambda _n: {"title": "t", "body": "b"}),
            "read_json": staticmethod(lambda path, _params: (
                {"check_runs": []} if path.endswith("/check-runs")
                else {"state": "success", "statuses": []})),
        })(), object()))
    monkeypatch.setattr(hosted, "_pr_files", lambda *_a: ("mod.py",))

    def stage(*_a, **_k):
        captured["lesson_challenge_review_sink"](
            object(), ({"lesson_id": "LL-146", "critique": "stale"},))
        return {"status": "completed", "request_id": "r", "task_id": "t",
                "changed_paths": [], "patch": b"", "worker_executed": True,
                "merge_authorized": False, "publication_authorized": False}

    monkeypatch.setattr(hosted, "run_coding_stage", stage)
    args = argparse.Namespace(
        event=str(event_path), receipt=str(receipt_path), workspace=str(ws),
        state=str(tmp_path / "s"), out=str(out_dir), guidance=None)
    outcome = hosted._cli_code(args)
    assert captured["lesson_challenge_mode"] == "request-review"
    assert callable(captured["lesson_challenge_review_sink"])
    assert outcome["lesson_challenge_status"] == "staged-for-owner-review"
    assert outcome["lesson_challenge_count"] == 1
    staged = _json.loads((out_dir / "lesson-challenges.json").read_text())
    assert staged["proposals"][0]["lesson_id"] == "LL-146"
    assert "stays Applied" in staged["route"]


# --- QA #4564 remediation C1/C2/H1/H2 (spec tests 1-23) ---

def _c1_publish_args(tmp_path, _admitted, monkeypatch, *, patch_text,
                     result=None, **bind_kw):
    import argparse, io, json as _json, urllib.request
    comments, git_calls = [], []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        if req.get_method() == "GET":
            return Resp(_json.dumps({
                "head": {"sha": _admitted["head_sha"], "ref": "agent/x"},
                "draft": True}).encode())
        body = _json.loads(req.data)
        if "body" in body:
            comments.append(body["body"])
        return Resp(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ep = _bind_publish(monkeypatch, tmp_path, _admitted, **bind_kw)
    real_git = hosted._git

    def recording(workspace, *argv, **kw):
        git_calls.append(argv)
        return real_git(workspace, *argv, **kw)

    monkeypatch.setattr(hosted, "_git", recording)
    receipt = tmp_path / "receipt.json"
    receipt.write_text(_json.dumps(_admitted))
    result_path = tmp_path / "result.json"
    result_path.write_text(_json.dumps(result or {
        "status": "completed", "changed_paths": ["mod.py"]}))
    patch = tmp_path / "p.patch"
    patch.write_text(patch_text)
    args = argparse.Namespace(
        event=str(ep), receipt=str(receipt), result=str(result_path),
        patch=str(patch), workspace=str(tmp_path / "pub"))
    return args, comments, git_calls


def test_c1_receipt_event_mismatch_refuses_no_comment_no_git(
        tmp_path, _admitted, monkeypatch):
    # Spec 1: wrong selector/head/authority in receipt vs event.
    import json as _json
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=_PUBLISH_DIFF)
    bad = dict(_admitted, selector_comment_id=999)
    (tmp_path / "receipt.json").write_text(_json.dumps(bad))
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="receipt-not-admitted"):
        hosted._cli_publish(args)
    assert not comments and not git_calls


def test_c1_live_admission_changed_refuses(tmp_path, _admitted, monkeypatch):
    # Spec 2: fresh prewrite_decision no longer equals the receipt
    # (head moved / gate now insufficient), driven at the transport seam
    # for binding and by a changed decision value for admission.
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=_PUBLISH_DIFF)
    monkeypatch.setattr(hosted, "prewrite_decision", lambda *_a, **_k: {
        **_admitted, "admitted": False, "reason": "prewrite-ckr6-changed"})
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="current-admission-refused"):
        hosted._cli_publish(args)
    assert not comments and not git_calls


@pytest.mark.parametrize("branch", ["main", "master"])
def test_c1_main_branch_never_push_target(
        tmp_path, _admitted, monkeypatch, branch):
    # Spec 3.
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=_PUBLISH_DIFF,
        branch=branch)
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="publish-binding-refused"):
        hosted._cli_publish(args)
    assert not comments and not git_calls


def test_c1_claim_ref_missing_or_mismatched_refuses(
        tmp_path, _admitted, monkeypatch):
    # Spec 4.
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=_PUBLISH_DIFF,
        claim_sha="e" * 40)
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="publish-claim-unverified"):
        hosted._cli_publish(args)
    assert not comments and not git_calls


@pytest.mark.parametrize("path", [
    ".github/workflows/evil.yml", ".env", "other.py", "mod.py/evil",
    "../escape.py", "/abs.py", "src/../mod.py",
])
def test_c1_tampered_patch_out_of_scope_refuses_before_apply(
        tmp_path, _admitted, monkeypatch, path):
    # Spec 5.
    patch_text = (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        "@@ -1 +1 @@\n-x = 1\n+x = 2\n")
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=patch_text)
    with pytest.raises(hosted.HostedWriterBlocked, match="patch-"):
        hosted._cli_publish(args)
    assert not any(a and a[0] == "apply" for a in git_calls)


@pytest.mark.parametrize("patch_text", [
    # symlink add
    "diff --git a/mod.py b/mod.py\nnew file mode 120000\n"
    "--- /dev/null\n+++ b/mod.py\n@@ -0,0 +1 @@\n+/etc/passwd\n",
    # gitlink
    "diff --git a/mod.py b/mod.py\nnew file mode 160000\n"
    "--- /dev/null\n+++ b/mod.py\n@@ -0,0 +1 @@\n+Subproject commit abc\n",
    # exec
    "diff --git a/mod.py b/mod.py\nnew file mode 100755\n"
    "--- /dev/null\n+++ b/mod.py\n@@ -0,0 +1 @@\n+x = 2\n",
    # mode-only
    "diff --git a/mod.py b/mod.py\nold mode 100644\nnew mode 100755\n",
    # binary
    "diff --git a/mod.py b/mod.py\nindex abc..def 100644\n"
    "GIT binary patch\nliteral 3\nabc\n",
    "diff --git a/mod.py b/mod.py\nBinary files a/mod.py and b/mod.py differ\n",
    # rename / copy
    "diff --git a/mod.py b/other.py\nsimilarity index 100%\n"
    "rename from mod.py\nrename to other.py\n",
    "diff --git a/mod.py b/other.py\nsimilarity index 100%\n"
    "copy from mod.py\ncopy to other.py\n",
    # quoted path
    'diff --git "a/mod.py" "b/mod.py"\n--- "a/mod.py"\n+++ "b/mod.py"\n'
    "@@ -1 +1 @@\n-x = 1\n+x = 2\n",
    # malformed / truncated hunk
    "diff --git a/mod.py b/mod.py\n--- a/mod.py\n+++ b/mod.py\n"
    "@@ -1,5 +1,5 @@\n-x = 1\n",
    # ---/+++ disagree with header
    "diff --git a/mod.py b/mod.py\n--- a/other.py\n+++ b/mod.py\n"
    "@@ -1 +1 @@\n-x = 1\n+x = 2\n",
    # not a diff at all
    "hello\n",
])
def test_c1_patch_classes_refuse(tmp_path, _admitted, monkeypatch, patch_text):
    # Spec 6 (J1/J2 strict).
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=patch_text)
    with pytest.raises(hosted.HostedWriterBlocked, match="patch-"):
        hosted._cli_publish(args)
    assert not any(a and a[0] == "apply" for a in git_calls)


@pytest.mark.parametrize("claimed", [["mod.py", "extra.py"], [], ["other.py"]])
def test_c1_changed_paths_mismatch_refuses(
        tmp_path, _admitted, monkeypatch, claimed):
    # Spec 7 (J10).
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=_PUBLISH_DIFF,
        result={"status": "completed", "changed_paths": claimed})
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="publish-result-mismatch"):
        hosted._cli_publish(args)
    assert not any(a and a[0] == "apply" for a in git_calls)


def test_c1_staged_tree_disagreement_refuses_before_commit(
        tmp_path, _admitted, monkeypatch):
    # Spec 8: staged raw shows an extra entry the patch text did not.
    args, comments, git_calls = _c1_publish_args(
        tmp_path, _admitted, monkeypatch, patch_text=_PUBLISH_DIFF,
        allowed=("mod.py", "extra.py"))
    real_git = hosted._git

    def shim(workspace, *argv, **kw):
        git_calls.append(argv)
        if argv[:2] == ("diff", "--cached"):
            return (b":100644 100644 abc def M\0mod.py\0"
                    b":100644 100644 abc def M\0extra.py\0")
        if argv and argv[0] in ("fetch", "checkout", "apply"):
            return b""
        return real_git(workspace, *argv, **kw)

    monkeypatch.setattr(hosted, "_git", shim)
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="publish-staged-mismatch"):
        hosted._cli_publish(args)
    assert not any(a and a[0] == "commit" for a in git_calls)


def test_c1_parse_patch_scope_positive_add_modify_delete():
    # Spec 9 (parser half; e2e positive is test_f52_publish_push_*).
    patch = (
        "diff --git a/mod.py b/mod.py\n--- a/mod.py\n+++ b/mod.py\n"
        "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        "diff --git a/new.py b/new.py\nnew file mode 100644\n"
        "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+y = 1\n"
        "diff --git a/old.py b/old.py\ndeleted file mode 100644\n"
        "--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-z = 1\n").encode()
    assert hosted.parse_patch_scope(
        patch, ("mod.py", "new.py", "old.py")) == (
        "mod.py", "new.py", "old.py")


def _capture_lesson_proposals(monkeypatch):
    posted = []

    def post(_token, method, route, data):
        assert method == "POST"
        assert route.startswith("issues/") and route.endswith("/comments")
        posted.append(data["body"])
        return object()

    monkeypatch.setenv("GITHUB_TOKEN", "fixture-token")
    monkeypatch.setattr(hosted, "_github_api_request", post)
    monkeypatch.setattr(hosted, "_http_json", lambda _request: (201, {}))
    return posted


def _c2_lesson_args(tmp_path, _admitted, monkeypatch, *, publish_mutate=None,
                    result_mutate=None, event_data=None):
    import argparse, json as _json
    lesson = _lesson(_admitted)
    result = {"status": "completed", "changed_paths": ["mod.py"],
              "lesson": dict(lesson, **{
                  "Applies To": list(lesson["Applies To"])}),
              "provider": "spoofed-provider"}
    if result_mutate:
        result_mutate(result)
    rp = tmp_path / "result.json"; rp.write_text(_json.dumps(result))
    cp = tmp_path / "receipt.json"; cp.write_text(_json.dumps(_admitted))
    ep = tmp_path / "event.json"
    ep.write_text(_json.dumps(event_data if event_data is not None
                              else event()))
    patch = tmp_path / "p.patch"; patch.write_text(_PUBLISH_DIFF)
    publish = _bound_publish_receipt(_admitted, rp, patch)
    if publish_mutate:
        publish_mutate(publish)
    pp = tmp_path / "publish.json"; pp.write_text(_json.dumps(publish))
    notion = _FakeNotion([])
    monkeypatch.setattr(hosted, "_notion_request", notion)
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", "s")
    monkeypatch.setenv("GITHUB_REPOSITORY", hosted.GITHUB_REPOSITORY)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    args = argparse.Namespace(event=str(ep), result=str(rp), receipt=str(cp),
                              patch=str(patch), publish_result=str(pp))
    return args, notion, _capture_lesson_proposals(monkeypatch)


def test_c2_lesson_untrusted_event_refuses_no_notion(
        tmp_path, _admitted, monkeypatch):
    # Spec 10.
    bad_event = event()
    bad_event["comment"] = dict(bad_event["comment"], id=999)
    args, notion, posted = _c2_lesson_args(
        tmp_path, _admitted, monkeypatch, event_data=bad_event)
    with pytest.raises(hosted.HostedWriterBlocked, match="lesson-unbound"):
        hosted._cli_lesson_propose(args)
    assert notion.log == [] and posted == []
    monkeypatch.setenv("GITHUB_REPOSITORY", "evil/repo")
    args, notion, posted = _c2_lesson_args(tmp_path, _admitted, monkeypatch)
    monkeypatch.setenv("GITHUB_REPOSITORY", "evil/repo")
    with pytest.raises(hosted.HostedWriterBlocked, match="event-untrusted"):
        hosted._cli_lesson_propose(args)
    assert notion.log == [] and posted == []


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(published=False),
    lambda p: p.update(pr_number=9999),
    lambda p: p.update(linked_issue_number=9999),
    lambda p: p.update(head_sha="f" * 40),
    lambda p: p.update(task_digest="f" * 64),
    lambda p: p.update(branch="main"),
    lambda p: p.update(new_head="not-a-sha"),
    lambda p: p.update(changed_paths=[]),
])
def test_c2_lesson_bound_field_mismatch_refuses(
        tmp_path, _admitted, monkeypatch, mutate):
    # Spec 11.
    args, notion, posted = _c2_lesson_args(
        tmp_path, _admitted, monkeypatch, publish_mutate=mutate)
    with pytest.raises(hosted.HostedWriterBlocked, match="lesson-unbound"):
        hosted._cli_lesson_propose(args)
    assert notion.log == [] and posted == []


def test_c2_lesson_artifact_tamper_after_publish_refuses(
        tmp_path, _admitted, monkeypatch):
    # Spec 12: result/patch bytes altered after publish (digest mismatch).
    args, notion, posted = _c2_lesson_args(tmp_path, _admitted, monkeypatch)
    (tmp_path / "p.patch").write_text(_PUBLISH_DIFF + "# tampered\n")
    with pytest.raises(hosted.HostedWriterBlocked, match="lesson-unbound"):
        hosted._cli_lesson_propose(args)
    assert notion.log == [] and posted == []


def test_c2_lesson_binding_from_receipts_not_artifact(
        tmp_path, _admitted, monkeypatch):
    # Spec 13+15: spoofed provider/changed_paths in the artifact are ignored.
    # The proposal is bound to the actual publish receipt, not authored metadata.
    args, notion, posted = _c2_lesson_args(
        tmp_path, _admitted, monkeypatch,
        result_mutate=lambda r: r.update(
            changed_paths=["spoofed.py"], provider="evil"))
    out = hosted._cli_lesson_propose(args)
    from scripts.agent_os_notion_lessons_write.lesson_approval import read_proposal
    assert out["status"] == "pending-owner-approval" and notion.log == []
    assert len(posted) == 1
    proposal = read_proposal(posted[0])
    assert proposal is not None and proposal.automatic
    assert proposal.head == out["head_sha"] and proposal.evidence["fix_commit"] == proposal.head
    assert "spoofed.py" not in posted[0] and "evil" not in posted[0]


def test_hosted_cli_has_no_direct_lesson_write(capsys):
    with pytest.raises(SystemExit) as exc:
        hosted.main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "lesson-write" not in help_text
    assert "lesson-propose" in help_text


def test_c2_lesson_failure_propagates_and_workflow_is_loud():
    # Hosted publish stages a proposal, leaving any Notion write to the
    # canonical owner-approved workflow. Staging failure must not be hidden.
    from yaml import safe_load

    root = _repo_root()
    wf = safe_load((root / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text())
    steps = wf["jobs"]["hosted-publish"]["steps"]
    proposal = next(step for step in steps if step.get("id") == "lesson-propose")
    report = next(step for step in steps if step.get("name") == "Report failed automatic lesson proposal")
    verdict = next(step for step in steps if step.get("name", "").startswith("Fail job if publish was incomplete"))
    assert not proposal.get("continue-on-error", False)
    assert " lesson-propose " in proposal["run"]
    assert all(flag in proposal["run"] for flag in ("--event", "--patch", "--publish-result"))
    assert "NOTION_TOKEN" not in proposal.get("env", {})
    assert "failure()" in report["if"] and "steps.lesson-propose.outcome == 'failure'" in report["if"]
    assert "always()" in verdict["if"]
    assert steps.index(proposal) < steps.index(report) < steps.index(verdict)


def test_h1_git_child_env_allowlist(tmp_path, monkeypatch):
    # Spec 16: planted secrets never reach a git child.
    monkeypatch.setenv("GITHUB_TOKEN", "sentinel-gh")
    monkeypatch.setenv("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "sentinel-a")
    monkeypatch.setenv("CKR4_MODEL_API_KEY", "sentinel-o")
    monkeypatch.setenv("NOTION_TOKEN", "sentinel-n")
    shim = tmp_path / "bin"; shim.mkdir()
    (shim / "git").write_text("#!/bin/sh\nenv\n")
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}:/usr/bin:/bin")
    out = hosted._git(tmp_path, "status").decode()
    for sentinel in ("sentinel-gh", "sentinel-a", "sentinel-o",
                     "sentinel-n"):
        assert sentinel not in out
    keys = {line.split("=", 1)[0] for line in out.splitlines() if "=" in line}
    assert keys <= {
        "PATH", "HOME", "LC_ALL", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_GLOBAL", "GIT_TERMINAL_PROMPT", "GIT_ASKPASS",
        "SSH_ASKPASS", "GIT_SSH_COMMAND", "PWD", "SHLVL", "_"}
    # Credentialed call: token only as extraheader env, never argv.
    (shim / "git").write_text("#!/bin/sh\necho \"ARGV:$@\"\nenv\n")
    out = hosted._git(tmp_path, "fetch", "origin", "abc",
                      credential_token="sentinel-gh").decode()
    argv_line = [l for l in out.splitlines() if l.startswith("ARGV:")][0]
    assert "sentinel-gh" not in argv_line
    assert "GIT_CONFIG_VALUE_0=AUTHORIZATION: basic " in out


def test_h1_capture_sanitizes_coder_git_config(tmp_path):
    # Spec 17: filter/diff/fsmonitor/hooks/include + info/attributes and
    # info/exclude hiding are all neutralized at capture.
    ws = _workspace(tmp_path)
    marker = tmp_path / "pwned"
    (ws / ".gitattributes").write_text("mod.py filter=evil diff=evil\n")
    (ws / "hidden.py").write_text("h = 1\n")
    (ws / "mod.py").write_text("x = 2\n")
    config = ws / ".git" / "config"
    config.write_text(config.read_text() + (
        f"\n[filter \"evil\"]\n\tclean = touch {marker}\n"
        f"\n[diff \"evil\"]\n\tcommand = touch {marker}\n"
        f"\n[core]\n\tfsmonitor = touch {marker}\n"
        f"\n[include]\n\tpath = /etc/passwd\n"))
    info = ws / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("mod.py filter=evil\n")
    (info / "exclude").write_text("hidden.py\n")
    try:
        patch, changed = hosted.capture_patch(ws, ("mod.py", "hidden.py",
                                                   ".gitattributes"))
    except hosted.HostedWriterBlocked:
        patch, changed = b"", ()
    assert not marker.exists()
    if patch:
        assert b"x = 2" in patch
        assert "hidden.py" in changed  # exclude did not hide it


def test_h1_capture_rejects_symlink_and_gitlink(tmp_path):
    # Spec 18.
    ws = _workspace(tmp_path)
    (ws / "link.py").symlink_to("mod.py")
    with pytest.raises(hosted.HostedWriterBlocked, match="out-of-scope"):
        hosted.capture_patch(ws, ("mod.py", "link.py"))


def test_h1_no_raw_git_subprocess_outside_runner():
    # Spec 20. Read the original source (mutants-strip, as in
    # test_scanner_source_itself_is_clean): inspect.getsource under
    # mutmut returns the instrumented copy with every mutant variant,
    # which aborted both hosted mutmut lanes in stats.
    from pathlib import Path
    path = Path(hosted.__file__)
    if "mutants" in path.parts:
        path = Path(*[x for x in path.parts if x != "mutants"])
    src = path.read_text()
    assert src.count('subprocess.run(') == 1
    assert '"git", *_GIT_HARDENING' in src
    assert "x-access-token:" not in src.split("def _git_env")[0].split(
        "def _cli_publish")[-1] if "def _cli_publish" in src else True


def test_h2_parse_claude_version_exact_pin():
    # Spec 21.
    assert hosted.parse_claude_version(
        "2.1.358 (Claude Code)", expected="2.1.358") == "2.1.358"
    for bad in ("2.1.359 (Claude Code)", "2.1.357 (Claude Code)",
                "9.9.9 (Claude Code)", "garbage"):
        with pytest.raises(hosted.HostedWriterBlocked):
            hosted.parse_claude_version(bad, expected="2.1.358")
    # Floor behavior unchanged when no pin is given.
    assert hosted.parse_claude_version("9.9.9 (Claude Code)") == "9.9.9"


def test_h2_workflow_pinning_and_secret_free_install():
    # Spec 22.
    root = _repo_root()
    wf = (root / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text()
    assert "AGENT_OS_CLAUDE_CODE_VERSION:" in wf
    assert "npm install -g @anthropic-ai/claude-code\n" not in wf
    assert wf.count("@anthropic-ai/claude-code@") >= 1 or \
        "claude-code@${AGENT_OS_CLAUDE_CODE_VERSION}" in wf or \
        'claude-code@$AGENT_OS_CLAUDE_CODE_VERSION' in wf or \
        "npm pack" in wf
    for step in wf.split("- name:"):
        if "npm install" in step or "npm pack" in step:
            assert "secrets." not in step.split("run:")[0], step[:200]
    act = (root / ".github/actions/install-ckr6-runtime/action.yml").read_text()
    assert "--require-hashes" in act
    assert "--no-deps" in act and "--no-build-isolation" in act
    canary = (root / ".github/workflows/"
              "agent-os-ckr6-hosted-writer-canary.yml").read_text()
    assert "x-access-token:${" not in canary
    assert "x-access-token:${" not in wf


def test_h2_hashed_requirements_complete():
    # Spec 23.
    root = _repo_root()
    req = (root / ".github/actions/install-ckr6-runtime/"
           "requirements-hashed.txt").read_text()
    entries = [l for l in req.splitlines()
               if l and not l.startswith((" ", "#", "--hash"))]
    assert entries
    for line in entries:
        assert "==" in line, line
    assert req.count("--hash=sha256:") >= len(entries)
    lowered = req.lower()
    for dist in ("pyyaml", "pygithub", "requests", "typer", "rich",
                 "mcp", "cryptography", "setuptools", "wheel"):
        assert dist in lowered, dist


# --- Mutmut exact-value pins (2026-12-31 lane repair) ---------------------
# Hosted lanes aborted in stats (see test_h1_no_raw_git... above); the
# survivors behind that abort were exact-string mutants. These tests pin
# exact env dicts, config text, and refusal reasons for the six targets
# added/modified by the C1/C2/H1/H2 remediation.

def test_mutmut_git_env_exact_dict(tmp_path, monkeypatch):
    import base64
    nested = tmp_path / "a" / "b"  # parents do not exist yet
    monkeypatch.setattr(hosted.tempfile, "gettempdir", lambda: str(nested))
    monkeypatch.setenv("PATH", "/custom/bin:/usr/bin")
    home = str(nested / "agent-os-git-home")
    base = {
        "PATH": "/custom/bin:/usr/bin", "HOME": home, "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false",
        "GIT_SSH_COMMAND": "/bin/false",
    }
    assert hosted._git_env() == base
    assert hosted._git_env("") == base
    assert (nested / "agent-os-git-home").is_dir()
    basic = base64.b64encode(b"x-access-token:tok123").decode()
    assert hosted._git_env("tok123") == dict(
        base, GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
        GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}")
    monkeypatch.delenv("PATH")
    assert hosted._git_env() == dict(base, PATH="/usr/bin:/bin")


def test_mutmut_sanitize_workspace_git_exact(tmp_path):
    ws = tmp_path / "ws"
    info = ws / ".git" / "info"
    info.mkdir(parents=True)
    (ws / ".git" / "config").write_text("[evil]\n\tfsmonitor = x\n")
    (info / "attributes").write_text("mod.py filter=evil\n")
    (info / "exclude").symlink_to(tmp_path / "elsewhere")
    hosted._sanitize_workspace_git(ws)
    assert (ws / ".git" / "config").read_text() == (
        "[core]\n\trepositoryformatversion = 0\n\tbare = false\n")
    assert not (info / "attributes").exists()
    assert not (info / "exclude").is_symlink()
    assert not (info / "exclude").exists()
    # Idempotent when info files are already gone.
    hosted._sanitize_workspace_git(ws)
    for bad in (tmp_path / "missing", tmp_path / "file"):
        if bad.name == "file":
            bad.mkdir()
            (bad / ".git").write_text("gitdir: elsewhere\n")
        with pytest.raises(hosted.HostedWriterBlocked) as exc:
            hosted._sanitize_workspace_git(bad)
        assert str(exc.value) == "hosted-writer-workspace-unavailable"


def test_mutmut_parse_claude_version_exact_reasons():
    assert hosted.parse_claude_version("2.1.233 (Claude Code)") == "2.1.233"
    assert hosted.parse_claude_version(
        "claude 2.1.358 build", expected="2.1.358") == "2.1.358"
    cases = [
        ("garbage", None, "hosted-writer-provider-unavailable"),
        (None, None, "hosted-writer-provider-unavailable"),
        (21358, None, "hosted-writer-provider-unavailable"),
        ("2.1", None, "hosted-writer-provider-unavailable"),
        ("2.1.359 (Claude Code)", "2.1.358",
         "hosted-writer-claude-version-mismatch"),
        ("2.1.358 (Claude Code)", 21358,
         "hosted-writer-claude-version-mismatch"),
        ("2.1.232 (Claude Code)", None,
         "hosted-writer-claude-version-too-old"),
        ("0.0.1 (Claude Code)", "0.0.1",
         "hosted-writer-claude-version-too-old"),
    ]
    for text, expected, reason in cases:
        with pytest.raises(hosted.HostedWriterBlocked) as exc:
            hosted.parse_claude_version(text, expected=expected)
        assert str(exc.value) == reason


def _binding_parts():
    receipt = {"pr_number": 4564, "linked_issue_number": 4563,
               "head_sha": "a" * 40, "task_digest": "d" * 64}
    publish = {"published": True, "pr_number": 4564,
               "linked_issue_number": 4563, "head_sha": "a" * 40,
               "task_digest": "d" * 64, "branch": "agent/topic",
               "new_head": "b" * 40, "changed_paths": ["mod.py"],
               "result_sha256": "r" * 64, "patch_sha256": "p" * 64}
    return receipt, publish, {"status": "completed"}


def test_mutmut_verify_lesson_binding_exact():
    receipt, publish, result = _binding_parts()
    assert hosted.verify_lesson_binding(
        receipt, publish, result, "r" * 64, "p" * 64) is publish
    mutations = [
        {"published": False}, {"published": 1}, {"published": "true"},
        {"pr_number": 1}, {"linked_issue_number": 1},
        {"head_sha": "c" * 40}, {"task_digest": "e" * 64},
        {"branch": None}, {"branch": ""}, {"branch": "main"},
        {"branch": "master"}, {"branch": 7},
        {"new_head": 7}, {"new_head": "b" * 39},
        {"new_head": "b" * 41}, {"new_head": "B" * 40},
        {"new_head": "g" * 40}, {"new_head": "a" * 40},
        {"changed_paths": ("mod.py",)}, {"changed_paths": []},
        {"changed_paths": [""]}, {"changed_paths": [7]},
        {"changed_paths": ["mod.py", ""]},
        {"changed_paths": "mod.py"},
        {"result_sha256": "x" * 64}, {"patch_sha256": "x" * 64},
    ]
    for mutate in mutations:
        bad = dict(publish, **mutate)
        with pytest.raises(hosted.HostedWriterBlocked) as exc:
            hosted.verify_lesson_binding(
                receipt, bad, result, "r" * 64, "p" * 64)
        assert str(exc.value) == "hosted-writer-lesson-unbound", mutate
    for bad_publish, bad_result in (
            (None, result), ([], result), ("x", result),
            (publish, {"status": "failed"}), (publish, {})):
        with pytest.raises(hosted.HostedWriterBlocked) as exc:
            hosted.verify_lesson_binding(
                receipt, bad_publish, bad_result, "r" * 64, "p" * 64)
        assert str(exc.value) == "hosted-writer-lesson-unbound"


def _patch(body, path="mod.py"):
    return (f"diff --git a/{path} b/{path}\n" + body).encode()


@pytest.mark.parametrize("patch,allowed,expected", [
    (_patch("index 1111111..2222222 100644\n--- a/mod.py\n"
            "+++ b/mod.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"),
     ("mod.py",), ("mod.py",)),
    (_patch("index 1111111..2222222\n--- a/mod.py\n+++ b/mod.py\n"
            "@@ -1,2 +1,2 @@ ctx\n x = 1\n-y = 1\n+y = 2\n"),
     ("mod.py",), ("mod.py",)),
    (_patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x = 1\n"
            "\\ No newline at end of file\n+x = 2\n"
            "\\ No newline at end of file\n"),
     ("mod.py",), ("mod.py",)),
    (_patch("--- a/mod.py\n+++ b/mod.py\n@@ -2 +2 @@\n-x\n+x\n"
            "@@ -5 +5 @@\n-y\n+y\n"),
     ("mod.py",), ("mod.py",)),
    (_patch("--- a/mod.py\n+++ b/mod.py\n@@ -1,2 +1,2 @@\n\n-x\n+x\n"),
     ("mod.py",), ("mod.py",)),
    # Sorted return regardless of entry order.
    (_patch("--- a/z.py\n+++ b/z.py\n@@ -1 +1 @@\n-z\n+z2\n", "z.py")
     + _patch("--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+a2\n", "a.py"),
     ("a.py", "z.py"), ("a.py", "z.py")),
])
def test_mutmut_parse_patch_scope_valid_exact(patch, allowed, expected):
    assert hosted.parse_patch_scope(patch, allowed) == expected


@pytest.mark.parametrize("patch", [
    b"", b"garbage\n", b"diff --git a/mod.py\n",
    _patch("rename from mod.py\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("copy from mod.py\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("similarity index 90%\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("dissimilarity index 10%\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("GIT binary patch\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("Binary files a/mod.py and b/mod.py differ\n"),
    _patch("new file mode 100755\n--- /dev/null\n+++ b/mod.py\n"
           "@@ -0,0 +1 @@\n+x\n"),
    _patch("deleted file mode 100755\n--- a/mod.py\n+++ /dev/null\n"
           "@@ -1 +0,0 @@\n-x\n"),
    _patch("old mode 100644\nnew mode 100644\n--- a/mod.py\n"
           "+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"),
    _patch("index 1111111..2222222 100755\n--- a/mod.py\n"
           "+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"),
    _patch("--- a/mod.py\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("+++ b/mod.py\n--- a/mod.py\n@@ -1 +1 @@\n-x\n+x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("@@ -1 +1 @@\n-x\n+x\n"),
    _patch("--- a/other.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"),
    _patch("--- a/mod.py\n+++ b/other.py\n@@ -1 +1 @@\n-x\n+x\n"),
    _patch("new file mode 100644\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -0,0 +1 @@\n+x\n"),
    _patch("deleted file mode 100644\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +0,0 @@\n-x\n"),
    b"diff --git a/mod.py b/other.py\n--- a/mod.py\n+++ b/other.py\n"
    b"@@ -1 +1 @@\n-x\n+x\n",
    _patch("--- a/mod.py\n+++ b/mod.py\n"),  # mode/header only, no hunk
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1,2 +1 @@\n-x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n?x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n+x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n")
    + _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"),
    "diff --git a/möd.py b/möd.py\n--- a/möd.py\n+++ b/möd.py\n".encode()
    + b"@@ -1 +1 @@\n-x\n+x\n",
])
def test_mutmut_parse_patch_scope_invalid_exact_reason(patch):
    with pytest.raises(hosted.HostedWriterBlocked) as exc:
        hosted.parse_patch_scope(patch, ("mod.py", "other.py"))
    assert str(exc.value) == "hosted-writer-publish-patch-invalid"


@pytest.mark.parametrize("path,allowed", [
    ("evil.py", ("mod.py",)),
    (".github/workflows/x.yml", (".github/workflows/x.yml",)),
    (".git/config", (".git/config",)),
    ("mod.py/evil.py", ("mod.py",)),
])
def test_mutmut_parse_patch_scope_out_of_scope_exact_reason(path, allowed):
    patch = _patch(f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-x\n+x\n",
                   path)
    with pytest.raises(hosted.HostedWriterBlocked) as exc:
        hosted.parse_patch_scope(patch, allowed)
    assert str(exc.value) == "hosted-writer-publish-patch-out-of-scope"


def test_mutmut_parse_staged_raw_valid_exact():
    raw = (b":100644 100644 abc def M\0z.py\0"
           b":000000 100644 000 abc A\0a.py\0"
           b":100644 000000 abc 000 D\0old.py\0")
    assert hosted.parse_staged_raw(
        raw, ("a.py", "old.py", "z.py")) == ("a.py", "old.py", "z.py")
    assert hosted.parse_staged_raw(b"", ("a.py",)) == ()


@pytest.mark.parametrize("raw", [
    b":100644 100644 abc def M\0mod.py\0extra\0",  # odd token count
    b"100644 100644 abc def M\0mod.py\0",  # missing colon
    b":100644 100644 abc M\0mod.py\0",  # four fields
    b":100644 100644 abc def M extra\0mod.py\0",  # six fields
    b":100644 100644 abc def R\0mod.py\0",
    b":100644 100644 abc def C\0mod.py\0",
    b":100644 100644 abc def T\0mod.py\0",
    b":100755 100644 abc def M\0mod.py\0",
    b":100644 120000 abc def M\0mod.py\0",
    b":160000 160000 abc def M\0mod.py\0",
    b":100644 100644 abc def A\0mod.py\0",  # A but old mode present
    b":100644 100644 abc def D\0mod.py\0",  # D but new mode present
    b":000000 100644 abc def M\0mod.py\0",  # M but old mode absent
    b":100644 000000 abc def M\0mod.py\0",  # M but new mode absent
    b":100644 100644 abc def M\0evil.py\0",  # out of scope
    b":100644 100644 abc def M\0.github/x.yml\0",
    b":100644 100644 abc def M\0mod.py\0"
    b":100644 100644 abc def M\0mod.py\0",  # duplicate
    ":100644 100644 abc def M\0möd.py\0".encode(),
])
def test_mutmut_parse_staged_raw_invalid_exact_reason(raw):
    with pytest.raises(hosted.HostedWriterBlocked) as exc:
        hosted.parse_staged_raw(raw, ("mod.py", ".github/x.yml"))
    assert str(exc.value) == "hosted-writer-publish-staged-mismatch"


def test_mutmut_parse_patch_scope_second_entry_positions():
    # Mode/index/minus/plus/body/no-newline lines at i > 1 in a second
    # entry: kills i = 1 / i -= 1 / i += 2 increment mutants that a
    # first-entry-only patch cannot distinguish (they timed out hosted
    # replay as infinite loops).
    first = _patch("--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+a2\n", "a.py")
    second = (
        "diff --git a/b.py b/b.py\nnew file mode 100644\n"
        "index 0000000..1111111\n--- /dev/null\n+++ b/b.py\n"
        "@@ -0,0 +1,2 @@\n+b1\n+b2\n"
        "\\ No newline at end of file\n").encode()
    assert hosted.parse_patch_scope(
        first + second, ("a.py", "b.py")) == ("a.py", "b.py")
    third = _patch(
        "index 1111111..2222222 100644\n--- a/c.py\n+++ b/c.py\n"
        "@@ -1,3 +1,3 @@\n ctx1\n ctx2\n ctx3\n", "c.py")
    assert hosted.parse_patch_scope(
        first + third, ("a.py", "c.py")) == ("a.py", "c.py")


@pytest.mark.parametrize("patch", [
    # One-sided hunk overshoot: old_left < 0 only / new_left < 0 only.
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1,2 +1 @@\n"
           "-x\n-y\n-z\n+x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1,2 @@\n"
           "-x\n+x\n+y\n+z\n"),
    # Mode-change lines alone (either one refuses).
    _patch("old mode 100644\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    _patch("new mode 100644\n--- a/mod.py\n+++ b/mod.py\n"
           "@@ -1 +1 @@\n-x\n+x\n"),
    # Rename by header where minus/plus match the new path.
    b"diff --git a/mod.py b/other.py\n--- a/other.py\n"
    b"+++ b/other.py\n@@ -1 +1 @@\n-x\n+x\n",
    # Non-ASCII entry line: decode must replace, then refuse as
    # unrecognized (strict/invalid-handler mutants raise instead).
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n")
    .replace(b"@@", "möd @@".encode()),
])
def test_mutmut_parse_patch_scope_more_invalid_exact(patch):
    with pytest.raises(hosted.HostedWriterBlocked) as exc:
        hosted.parse_patch_scope(patch, ("mod.py", "other.py"))
    assert str(exc.value) == "hosted-writer-publish-patch-invalid"


@pytest.mark.parametrize("raw", [
    b":100644  100644 abc def M\0mod.py\0",  # double space in meta
    ":100644 100644 abc def ä\0mod.py\0".encode(),  # non-ASCII status
])
def test_mutmut_parse_staged_raw_more_invalid_exact(raw):
    with pytest.raises(hosted.HostedWriterBlocked) as exc:
        hosted.parse_staged_raw(raw, ("mod.py",))
    assert str(exc.value) == "hosted-writer-publish-staged-mismatch"


def test_mutmut_parse_patch_scope_increment_mutants_terminate():
    # i = 1 / i -= 1 increment mutants loop forever on multi-entry
    # patches (hosted replay: timeout, an unverified state). An alarm
    # turns the hang into a test failure, which kills them; the entry
    # after a no-newline marker kills i += 2 skipping its header.
    import signal

    def _alarm(signum, frame):
        raise TimeoutError("parse_patch_scope did not terminate")

    patch = (
        _patch("--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+a2\n"
               "\\ No newline at end of file\n", "a.py")
        + _patch("index 1111111..2222222 100644\n--- a/b.py\n"
                 "+++ b/b.py\n@@ -1,2 +1,2 @@\n-b1\n+b2\n ctx\n", "b.py")
        + _patch("new file mode 100644\n--- /dev/null\n+++ b/c.py\n"
                 "@@ -0,0 +1 @@\n+c\n", "c.py"))
    old = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, 0.2)
    try:
        assert hosted.parse_patch_scope(
            patch, ("a.py", "b.py", "c.py")) == ("a.py", "b.py", "c.py")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


@pytest.mark.parametrize("patch", [
    # Marker placement: only immediately after a hunk, exactly once.
    _patch("\\ stray\n--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"
           "\\ No newline at end of file\n\\ again\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"
           "index 1111111..2222222 100644\n\\ late\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"
           "\\ No newline at end of file\ngarbage\n"),
    # Hunk/entry missing plus, truncated by exactly one on either side,
    # and one-sided overshoot while the other side still has lines.
    _patch("--- a/mod.py\n@@ -1 +1 @@\n-x\n+x\n"),
    _patch("--- a/mod.py\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -2,2 +1 @@\n-x\n+x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +2,2 @@\n-x\n+x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -2,2 +1 @@\n-x\n+x\n+x\n"),
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +2,2 @@\n-x\n+x\n-x\n"),
])
def test_refactor_parse_patch_scope_invalid_exact_reason(patch):
    with pytest.raises(hosted.HostedWriterBlocked) as exc:
        hosted.parse_patch_scope(patch, ("mod.py", "other.py"))
    assert str(exc.value) == "hosted-writer-publish-patch-invalid"


@pytest.mark.parametrize("patch", [
    # Zero-count hunk still owns its trailing marker.
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -0,0 +0,0 @@\n"
           "\\ No newline at end of file\n"),
    # Marker, then a second hunk in the same entry.
    _patch("--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-x\n+x\n"
           "\\ No newline at end of file\n@@ -5 +5 @@\n-y\n+y\n"),
])
def test_refactor_parse_patch_scope_marker_valid_exact(patch):
    assert hosted.parse_patch_scope(patch, ("mod.py",)) == ("mod.py",)


def test_refactor_parse_staged_raw_non_utf8_path_exact_reason():
    with pytest.raises(hosted.HostedWriterBlocked) as exc:
        hosted.parse_staged_raw(
            b":100644 100644 abc def M\0\xff\xfe.py\0", ("mod.py",))
    assert str(exc.value) == "hosted-writer-publish-staged-mismatch"



def test_hosted_assignment_uses_the_canonical_claim_shape(_admitted):
    request = hosted.build_worker_request(_admitted, ("mod.py",))
    claim = hosted.scheduler_claim(_admitted, request)
    assert set(claim) == dispatch.SCHEDULER_CLAIM_KEYS
    assert claim["assignment_id"] == request.task_id


def test_provider_file_scan_requires_full_in_scope_file(tmp_path, monkeypatch):
    monkeypatch.setattr(hosted, "_MAX_PATCH_BYTES", 32)
    target = tmp_path / "mod.py"
    target.write_bytes(b"x" * 32)
    hosted._refuse_secret_in_scope_files(tmp_path, ("mod.py",))
    target.write_bytes(b"x" * 33)
    with pytest.raises(hosted.HostedWriterBlocked, match="hosted-writer-file-scan-limit"):
        hosted._refuse_secret_in_scope_files(tmp_path, ("mod.py",))



def test_hosted_repair_claim_is_one_use_per_failed_run_attempt(_admitted):
    from copy import deepcopy

    confirmed = event()
    confirmed["comment"]["body"] += " repair=ci-1234-attempt-2"
    first = hosted.reservation_ref(confirmed, _admitted)
    retry = deepcopy(confirmed)
    retry["comment"]["id"] += 1
    retry["comment"]["html_url"] = retry["comment"]["html_url"].replace("701", "702")
    retry["comment"]["body"] = retry["comment"]["body"].replace("request=700", "request=704")
    assert hosted.reservation_ref(
        retry, dict(_admitted, request_comment_id=704, selector_comment_id=702)
    ) == first
    next_attempt = deepcopy(confirmed)
    next_attempt["comment"]["body"] = next_attempt["comment"]["body"].replace("attempt-2", "attempt-3")
    assert hosted.reservation_ref(next_attempt, _admitted) != first
    assert hosted.reservation_ref(event(), _admitted) != first


def test_confirmed_hosted_repair_runs_through_existing_scheduler(tmp_path, _admitted, monkeypatch):
    from agent_os_execution_service.ckr6_production.debugging import VerifiedDebuggingFailure

    confirmed = event()
    attempt = "ci-1234-attempt-2"
    confirmed["comment"]["body"] += f" repair={attempt}"
    failure = VerifiedDebuggingFailure(
        task_id="hosted-pr-4281", repository="Blummer92/agent-os",
        issue_number=_admitted["linked_issue_number"], pr_number=_admitted["pr_number"],
        head_sha=_admitted["head_sha"], attempt_id=attempt, task_reference="Hosted CI repair",
        failed_hypothesis="Validation passes", result_summary="Validation tests failed")
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_kw: _admitted)
    workspace = _workspace(tmp_path)
    request = hosted.build_worker_request(
        _admitted, ("mod.py",), hosted.CodingWorkerOperation.REPAIR, attempt_id=attempt)
    packet = hosted.implementation_packet(
        _admitted, {"title":"Test", "body":"Repair"}, ("mod.py",),
        ci_failure=failure.result_summary)
    launches, record = [], {}
    provider = hosted.OpenAIResponsesCodingProvider(
        request=request, packet=packet, workspace=workspace, credential="fixture",
        model="gpt-test", receipt_writer=lambda _r, result: record.update(result=result),
        receipt_reader=lambda _r: record.get("result"),
        complete=lambda prompt: launches.append(prompt) or _DIFF)
    outcome = hosted.run_coding_stage(
        confirmed, _admitted, transport=object(), reader=object(), workspace=workspace,
        state_dir=tmp_path / "state", allowed_paths=("mod.py",), request=request,
        provider_invoke=provider.invoke, verify_result=provider.verify,
        repair_evidence=failure)
    assert outcome["status"] == "completed"
    assert len(launches) == 1 and "Validation tests failed" in launches[0]


def test_capture_refuses_a_directory_before_staging(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    (ws / "nested").mkdir()
    monkeypatch.setattr(hosted, "workspace_changed_paths", lambda _ws: ("nested",))
    monkeypatch.setattr(hosted, "_git", lambda *_a, **_kw: pytest.fail("staging must not run"))
    with pytest.raises(hosted.HostedWriterBlocked, match="^hosted-writer-patch-out-of-scope$"):
        hosted.capture_patch(ws, ("nested",))


@pytest.mark.parametrize("raw,reason", [
    (b"", "hosted-writer-capture-staged-mismatch"),
    (b":100644 100755 abc def M\0mod.py\0", "hosted-writer-patch-out-of-scope"),
    (b":100644 100644 abc def M\0other.py\0", "hosted-writer-patch-out-of-scope"),
])
def test_capture_staged_paths_and_modes_must_match(tmp_path, monkeypatch, raw, reason):
    ws = _workspace(tmp_path)
    monkeypatch.setattr(hosted, "workspace_changed_paths", lambda _ws: ("mod.py",))

    def git(_workspace, *args):
        if args[0] == "add":
            return b""
        if "--raw" in args:
            return raw
        pytest.fail("patch must not reach export")

    monkeypatch.setattr(hosted, "_git", git)
    with pytest.raises(hosted.HostedWriterBlocked, match=f"^{reason}$"):
        hosted.capture_patch(ws, ("mod.py",))


@pytest.mark.parametrize("next_page", [[], [{"filename": "additional.py"}], None])
def test_exact_scope_refuses_an_incomplete_first_full_page(next_page):
    class Transport:
        def read_json(self, path, params):
            assert path.endswith("/4564/files")
            if params.get("page") == "2":
                return next_page
            return [{"filename": f"module_{n}.py"} for n in range(100)]

    if next_page == []:
        assert len(hosted._pr_files(Transport(), 4564)) == 100
    else:
        with pytest.raises(hosted.HostedWriterBlocked, match="scope-unavailable"):
            hosted._pr_files(Transport(), 4564)


def test_automatic_lesson_proposal_requires_owner_before_notion(tmp_path, monkeypatch, _admitted):
    """The hosted writer proposes, not publishes or self-approves."""
    import argparse
    import hashlib
    import json
    from pathlib import Path
    from agent_os_execution_service import ckr6_actions_hosted_writer as hosted
    receipt = dict(_admitted)
    receipt["head_sha"] = "a" * 40
    event = {"action": "created"}
    result = {"status": "completed", "lesson": _lesson(_admitted)}
    result["lesson"]["Source Link"] = (
        f"https://github.com/Blummer92/agent-os/pull/{receipt['pr_number']}")
    patch = _PUBLISH_DIFF.encode()
    raw = json.dumps(result).encode()
    publish = {
        "published": True, "pr_number": receipt["pr_number"],
        "linked_issue_number": receipt["linked_issue_number"],
        "head_sha": receipt["head_sha"], "task_digest": receipt["task_digest"],
        "branch": "agent/test", "new_head": "b" * 40,
        "changed_paths": ["README.md"],
        "result_sha256": hashlib.sha256(raw).hexdigest(),
        "patch_sha256": hashlib.sha256(patch).hexdigest(),
    }
    for name, data in (("event", event), ("receipt", receipt),
                       ("result", result), ("publish", publish)):
        (tmp_path / (name + ".json")).write_text(json.dumps(data))
    (tmp_path / "patch").write_bytes(patch)
    monkeypatch.setattr(hosted, "_require_trusted_event", lambda: None)
    monkeypatch.setattr(hosted, "receipt_is_admitted", lambda *_: True)
    monkeypatch.setattr(hosted, "_http_json", lambda req: (201, {}))
    monkeypatch.setattr(hosted, "_github_api_request", lambda *a: a)
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token")
    args = argparse.Namespace(event=str(tmp_path / "event.json"),
        receipt=str(tmp_path / "receipt.json"),
        result=str(tmp_path / "result.json"),
        publish_result=str(tmp_path / "publish.json"),
        patch=str(tmp_path / "patch"))
    outcome = hosted._cli_lesson_propose(args)
    assert outcome["status"] == "pending-owner-approval"
    assert outcome["proposed"] is True
    assert outcome["head_sha"] == "b" * 40


def test_automatic_proposal_digest_and_owner_approval_contract():
    from scripts.agent_os_notion_lessons_write.lesson_approval import (
        _build, render, read_proposal,
    )
    props = {
        "Lesson Learned": "Verify hosted coding execution before success",
        "What Happened": "A successful admission did not start the coding worker.",
        "What To Do Next Time": "Check the coding job and its produced patch.",
        "Guardrail": "Require worker execution evidence before reporting completion.",
        "Supporting Cases": (
            "Apply when hosted coding admission passes but the coding worker never runs; "
            "Do not apply to read-only receipt inspection"),
        "Area": "Governance", "Learning Type": "Deployment lesson",
        "Applies To": ("Deployment",),
        "Source Link": "https://github.com/Blummer92/agent-os/pull/4564",
    }
    evidence = {
        "finding": "Worker execution was not confirmed",
        "finding_url": "https://github.com/Blummer92/agent-os/pull/4564",
        "fix": "Bounded patch was published",
        "fix_commit": "b" * 40,
        "verification": "Independent exact-head QA pending",
        "verification_url": "https://github.com/Blummer92/agent-os/pull/4564",
    }
    proposal = _build(4564, "b" * 40, evidence, props, automatic=True)
    from scripts.agent_os_notion_lessons_write.lesson_approval import _sorted
    body = render(_sorted(proposal))
    assert read_proposal(body) == _sorted(proposal)
    assert "Approve before or after merge; publication follows" in body
    assert "After approval and merge, publish by posting" not in body
    assert proposal.digest != _build(4564, "b" * 40, evidence, props).digest


def test_owner_approval_on_source_pr_enters_existing_writer(monkeypatch):
    from scripts.agent_os_notion_lessons_write import admission
    pr = 4564
    digest = "d" * 64
    head = "b" * 40
    proposal = type("ProposalRef", (), {
        "automatic": True, "head": head, "request_id": f"pr-lesson-{pr}-{digest}"})()
    monkeypatch.setattr("scripts.agent_os_notion_lessons_write.lesson_approval._pages",
                        lambda path: [])
    monkeypatch.setattr("scripts.agent_os_notion_lessons_write.lesson_approval._find",
                        lambda comments, number, expected: proposal
                        if (number, expected) == (pr, digest) else None)
    owner = {"id": admission.OWNER_ID, "login": "Blummer92", "type": "User"}
    event = {"action": "created",
             "repository": {"full_name": admission.REPOSITORY,
                            "id": admission.REPOSITORY_ID},
             "issue": {"number": pr, "pull_request": {}},
             "comment": {"id": 1, "user": owner,
                         "body": f"/agent-os lesson-approve {head} {digest}",
                         "created_at": "now", "updated_at": "now"}}
    context = dict(event_name="issue_comment", ref="refs/heads/main",
                   workflow_ref=admission.WORKFLOW_REF, run_attempt="1")
    admitted = admission.admit(event, **context)
    assert admitted.request_id == proposal.request_id
    assert admitted.issue_number == pr
    event["comment"]["body"] = f"/agent-os lesson-approve {'c' * 40} {digest}"
    with pytest.raises(admission.WriteBlocked):
        admission.admit(event, **context)
    event["comment"]["body"] = f"/agent-os lesson-approve {head} {digest}"
    event["comment"]["user"] = {"id": 1, "login": "agent", "type": "User"}
    with pytest.raises(admission.WriteBlocked):
        admission.admit(event, **context)


@pytest.mark.parametrize("check_runs,statuses,refusal", [
    (None, None, "hosted-writer-ci-evidence-unavailable"),
    ({"check_runs": ["invalid"]}, {"statuses": [{}]}, "hosted-writer-ci-evidence-unavailable"),
    ({"check_runs": []}, None, None),
    (None, {"statuses": [{"context": "aggregate", "state": "failure"}]},
     "ckr6-failed-repair-reentry-unconnected"),
])
def test_implementation_requires_observed_ci_evidence(check_runs, statuses, refusal):
    class Transport:
        def read_json(self, path, params):
            payload = check_runs if path.endswith("/check-runs") else statuses
            if payload is None:
                raise OSError("unavailable")
            return payload

    if refusal is None:
        hosted._require_hosted_implementation(Transport(), "a" * 40)
    else:
        with pytest.raises(hosted.HostedWriterBlocked, match=f"^{refusal}$"):
            hosted._require_hosted_implementation(Transport(), "a" * 40)


@pytest.mark.parametrize("wire,model,header", [
    ("openai-responses", "gpt-test", "x-request-id"),
    ("anthropic-messages", "claude-test", "request-id"),
    ("agent-os-v1", None, "request-id"),
])
def test_provider_receipt_uses_its_wire_request_id(wire, model, header):
    from agent_os_execution_service.ckr6_model_gateway.provider import HttpProviderBackend
    backend = HttpProviderBackend("localhost", 8080, "fixture", scheme="http",
                                  wire=wire, model=model)
    ids = {"request-id": "req_internal-1", "x-request-id": "req_openai-1"}

    class Response:
        def getheader(self, name):
            return ids.get(name)

    assert backend._request_id(Response()) == ids[header]
    ids[header] = "bad id"
    assert backend._request_id(Response()) is None


@pytest.mark.parametrize("openai", ["", "fixture-openai"])
def test_provider_probe_refuses_unverified_selected_claude(monkeypatch, openai):
    from argparse import Namespace
    monkeypatch.setattr(hosted, "_require_repository", lambda _: None)
    monkeypatch.setenv(hosted.PROVIDER_CREDENTIAL_ENV, "fixture-claude")
    monkeypatch.setenv(hosted.OPENAI_CREDENTIAL_ENV, openai)
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="^hosted-writer-claude-probe-unverified$"):
        hosted._cli_provider_probe(Namespace())


@pytest.mark.parametrize("actor,ref,fork,candidate_matches,allowed", [
    ("github-actions[bot]", "refs/heads/main", False, True, True),
    ("owner", "refs/heads/main", False, True, False),
    ("github-actions[bot]", "refs/heads/topic", False, True, False),
    ("github-actions[bot]", "refs/heads/main", True, True, False),
    ("github-actions[bot]", "refs/heads/main", False, False, False),
])
def test_hosted_validation_requires_trusted_main_and_exact_candidate(
        tmp_path, actor, ref, fork, candidate_matches, allowed):
    import json
    import os

    import yaml

    wf = yaml.safe_load((_repo_root() / ".github/workflows/agent-os-validation.yml").read_text())
    step = next(step for step in wf["jobs"]["validate"]["steps"] if step.get("id") == "candidate")
    main, candidate = "a" * 40, "b" * 40
    output = tmp_path / "output"
    env = {**os.environ, "HOSTED_WRITER": "true", "READY_RECOVERY": "false",
           "GITHUB_ACTOR": actor, "GITHUB_SHA": main, "GITHUB_REF": ref,
           "GITHUB_REPOSITORY": "example/repo", "PR_NUMBER": "1",
           "EXPECTED_HEAD_SHA": candidate, "GITHUB_OUTPUT": str(output),
           "EXPECTED_WORKFLOW_SHA": "", "EXPECTED_MAIN_SHA": "",
           "SOURCE_VALIDATION_RUN_ID": ""}
    env["FIXTURE_PR"] = json.dumps({
        "state": "OPEN", "isDraft": True, "isCrossRepository": fork,
        "headRefOid": candidate if candidate_matches else "c" * 40,
        "baseRefOid": main, "baseRefName": "main",
    })
    gh = 'gh() { if [ "$1" = "api" ]; then echo "$GITHUB_SHA"; else echo "$FIXTURE_PR"; fi; }\n'
    run = subprocess.run(["bash", "-c", gh + step["run"]], env=env,
                         capture_output=True, text=True, timeout=10)
    assert (run.returncode == 0) is allowed, run.stderr
    if allowed:
        assert output.read_text().splitlines() == [
            "mode=final-candidate", f"head_sha={candidate}", f"base_sha={main}",
        ]
