"""Hosted writer composition: real Scheduler claim, fenced reservation, patch."""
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


@pytest.fixture(autouse=True)
def _admitted(monkeypatch):
    receipt = admitting_receipt()
    monkeypatch.setattr(hosted, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "_authenticated_result", lambda *_a, **_k: {
        "status": "not-needed", "selected_lessons": [], "selected_lesson_ids": []})
    return receipt


def _workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (ws / "mod.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(ws), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(ws), "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-qm", "base"], check=True)
    return ws


def _result(request, changed=("mod.py",)):
    return CodingWorkerResult(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        request_id=request.request_id, task_id=request.task_id,
        repository=request.repository, base_sha=request.base_sha,
        workspace_identity=request.workspace_identity,
        status=CodingWorkerStatus.COMPLETED, summary="done",
        files_inspected=changed, files_changed=changed,
        commands_run=(), tests_run=(), test_result_ids=(), diagnostic_ids=(),
        assumption_ids=(), unresolved_question_ids=(), scope_violation_paths=(),
        blocked_reason_or_none=None, patch_identity_or_none="patch:hosted",
        result_sha_or_none=None,
    )


def test_coding_stage_settles_claim_and_captures_patch(tmp_path, _admitted):
    ws = _workspace(tmp_path)
    calls = []

    def provider(request):
        calls.append(request.request_id)
        (ws / "mod.py").write_text("x = 2\n")
        return _result(request)

    outcome = hosted.run_coding_stage(
        event(), _admitted, transport=object(), reader=object(),
        workspace=ws, state_dir=tmp_path / "state",
        allowed_paths=("mod.py",), provider_invoke=provider,
        verify_result=lambda *_: True,
    )
    assert calls and outcome["changed_paths"] == ["mod.py"]
    assert b"x = 2" in outcome["patch"]
    assert outcome["merge_authorized"] is False


def test_replay_of_same_task_cannot_relaunch(tmp_path, _admitted):
    ws = _workspace(tmp_path)
    state = {}

    def create(name, sha):
        if name in state:
            from agent_os_execution_service.ckr6_actions_hosted_writer import RefAlreadyExists
            raise RefAlreadyExists()
        state[name] = sha
        return name, sha

    hosted.reserve_claim(event(), _admitted, source_sha="a" * 40, attempt=1,
                         create_ref=create, read_ref=lambda n: state[n])
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="native-claim-already-reserved"):
        hosted.reserve_claim(event(), _admitted, source_sha="a" * 40, attempt=1,
                             create_ref=create, read_ref=lambda n: state[n])


def test_unadmitted_receipt_never_reserves(_admitted):
    bad = dict(_admitted, admitted=False)
    with pytest.raises(hosted.HostedWriterBlocked):
        hosted.reserve_claim(event(), bad, source_sha="a" * 40, attempt=1,
                             create_ref=lambda *_: pytest.fail("write attempted"),
                             read_ref=lambda _: "a" * 40)


def test_workflow_scope_and_empty_scope_refused(_admitted):
    with pytest.raises(hosted.HostedWriterBlocked, match="workflow-scope"):
        hosted.build_worker_request(_admitted, (".github/workflows/x.yml",))
    with pytest.raises(hosted.HostedWriterBlocked, match="scope-empty"):
        hosted.build_worker_request(_admitted, ())


def test_patch_out_of_scope_refused(tmp_path):
    ws = _workspace(tmp_path)
    (ws / "other.py").write_text("y = 1\n")
    with pytest.raises(hosted.HostedWriterBlocked, match="out-of-scope"):
        hosted.capture_patch(ws, ("mod.py",))


def test_identity_is_deterministic_and_head_bound(_admitted):
    one = hosted.task_identity(_admitted)
    assert one == hosted.task_identity(dict(_admitted))
    assert one != hosted.task_identity(dict(_admitted, head_sha="b" * 40))


# --- native claim fence (ported) ---
from agent_os_execution_service.ckr6_actions_hosted_writer import (
    HostedWriterBlocked as ReservationBlocked, RefAlreadyExists,
    reservation_ref, reserve_once,
)
CLAIM_HEAD = "a" * 40
CLAIM_DIGEST = "b" * 64
CLAIM_EVENT = {
    "action": "created",
    "repository": {"full_name": "Blummer92/agent-os"},
    "sender": {"id": 32861845},
    "issue": {"number": 4564, "pull_request": {"url": "https://api.github.com/pr"}},
    "comment": {
        "id": 900, "user": {"id": 32861845, "login": "Blummer92"},
        "body": f"/agent-os begin-coding {CLAIM_HEAD} issue=4563 request=700 task={CLAIM_DIGEST}",
        "created_at": "2026-12-31T00:00:00Z",
        "updated_at": "2026-12-31T00:00:00Z",
        "issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/4564",
        "html_url": "https://github.com/Blummer92/agent-os/pull/4564#issuecomment-900",
    },
}
CLAIM_RECEIPT = {
    "admitted": True, "write_authorized": False, "worker_executed": False,
    "merge_authorized": False, "reason": "prewrite-ckr6-admitted",
    "pr_number": 4564, "head_sha": CLAIM_HEAD, "linked_issue_number": 4563,
    "request_comment_id": 700, "selector_comment_id": 900,
    "task_digest": CLAIM_DIGEST, "producer_result_comment_id": 701,
}


def _claim(**kw):
    args = dict(event=CLAIM_EVENT, receipt=CLAIM_RECEIPT, source_sha=CLAIM_HEAD, attempt=1)
    args.update(kw)
    return args


def test_single_winner_and_replay_remains_fenced():
    state = {}
    def create(name, sha):
        if name in state:
            raise RefAlreadyExists()
        state[name] = sha
        return name, sha
    def read(name):
        return state[name]
    one = reserve_once(**_claim(create_ref=create, read_ref=read))
    two = reserve_once(**_claim(create_ref=create, read_ref=read))
    assert one["status"] == "reserved"
    assert one["scheduler_claim_verified"] is False
    assert one["worker_executed"] is False
    assert two["status"] == "blocked"
    assert two["reason"] == "native-claim-already-reserved"
    assert len(state) == 1


def test_uncertain_create_does_not_retry():
    calls = []
    def create(name, sha):
        calls.append(name)
        raise TimeoutError()
    outcome = reserve_once(**_claim(create_ref=create, read_ref=lambda _: CLAIM_HEAD))
    assert outcome["reason"] == "native-claim-outcome-uncertain"
    assert len(calls) == 1


@pytest.mark.parametrize("attempt", [0, 2, True, "1"])
def test_retries_and_noncanonical_attempts_block_before_write(attempt):
    called = []
    with pytest.raises(ReservationBlocked):
        reserve_once(**_claim(attempt=attempt, create_ref=lambda *x: called.append(x),
                                  read_ref=lambda _: CLAIM_HEAD))
    assert not called


def test_stale_or_false_admission_blocks_before_write():
    bad = dict(CLAIM_RECEIPT, head_sha="c" * 40)
    with pytest.raises(ReservationBlocked):
        reservation_ref(CLAIM_EVENT, bad)


def test_different_task_has_different_ref():
    import copy
    altered = dict(CLAIM_RECEIPT, task_digest="c" * 64)
    altered_event = copy.deepcopy(CLAIM_EVENT)
    altered_event["comment"]["body"] = (
        f"/agent-os begin-coding {CLAIM_HEAD} issue=4563 request=700 task={'c' * 64}")
    assert reservation_ref(altered_event, altered) != reservation_ref(CLAIM_EVENT, CLAIM_RECEIPT)


def test_wrong_readback_is_not_reserved():
    outcome = reserve_once(**_claim(
        create_ref=lambda name, sha: (name, sha), read_ref=lambda _: "c" * 40))
    assert outcome["reason"] == "native-claim-readback-mismatch"
    assert outcome["status"] == "blocked"


def test_existing_different_source_never_relaunches():
    outcome = reserve_once(**_claim(
        create_ref=lambda *_: (_ for _ in ()).throw(RefAlreadyExists()),
        read_ref=lambda _: "c" * 40))
    assert outcome["reason"] == "native-claim-existing-source-mismatch"


def _openai_provider(tmp_path, _admitted, complete):
    ws = _workspace(tmp_path)
    receipt = _admitted
    request = hosted.build_worker_request(receipt, ("mod.py",))
    store = {}
    provider = hosted.OpenAIResponsesCodingProvider(
        request=request, packet={"objective": "set x to 2"}, workspace=ws,
        credential="test-key", model="gpt-test",
        receipt_writer=lambda _r, result: store.update(result=result),
        receipt_reader=lambda _r: store.get("result"), complete=complete)
    return ws, request, provider


_DIFF = """--- a/mod.py
+++ b/mod.py
@@ -1 +1 @@
-x = 1
+x = 2
"""


def test_openai_provider_applies_in_scope_diff_and_verifies(tmp_path, _admitted):
    ws, request, provider = _openai_provider(tmp_path, _admitted, lambda _p: _DIFF)
    result = provider.invoke(request)
    assert result.status is CodingWorkerStatus.COMPLETED
    assert result.files_changed == ("mod.py",)
    assert (ws / "mod.py").read_text() == "x = 2\n"
    assert provider.verify(request, result) is True


def test_openai_provider_refuses_out_of_scope_and_workflow_diffs(tmp_path, _admitted):
    evil = _DIFF.replace("mod.py", ".github/workflows/x.yml")
    ws, request, provider = _openai_provider(tmp_path, _admitted, lambda _p: evil)
    result = provider.invoke(request)
    assert result.status is CodingWorkerStatus.EXECUTION_FAILURE
    assert result.files_changed == ()
    assert hosted.workspace_changed_paths(ws) == ()


def test_openai_provider_blocked_and_empty_never_completed(tmp_path, _admitted):
    _ws, request, provider = _openai_provider(tmp_path, _admitted, lambda _p: "BLOCKED")
    assert provider.invoke(request).status is CodingWorkerStatus.BLOCKED
    (tmp_path / "b").mkdir()
    _ws2, request2, provider2 = _openai_provider(
        tmp_path / "b", _admitted, lambda _p: "")
    assert provider2.invoke(request2).status is CodingWorkerStatus.EXECUTION_FAILURE


def test_openai_wire_parses_responses_payload():
    from agent_os_execution_service.ckr6_model_gateway.provider import HttpProviderBackend
    parse = HttpProviderBackend._openai_text
    assert parse({"status": "completed", "output_text": "hi"}) == "hi"
    assert parse({"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "a"}, {"type": "output_text", "text": "b"}]}]}) == "ab"
    for bad in ({"status": "incomplete"}, {"output": []}, "x", {}):
        try:
            parse(bad)
        except Exception as exc:
            assert "provider-response-invalid" in str(exc)
        else:
            raise AssertionError(bad)


_LESSON_JSON = """{"title": "Verify execution, not admission",
"what_happened": "Admission was green while coding never ran.",
"what_to_do_next_time": "Require worker receipt bound to exact head.",
"guardrail": "A skipped job means not executed.",
"supporting_cases": "Apply when admission admitted green check coding job skipped silently coder worker execution executed executes evidence missing hosted writer; Do not apply to read-only receipt review",
"area": "Governance", "learning_type": "Deployment lesson",
"applies_to": "Deployment"}"""


def test_agent_authors_validated_lesson_and_no_lesson(_admitted):
    packet = {"objective": "fix writer"}
    outcome = {"status": "completed", "changed_paths": ["mod.py"]}
    lesson = hosted.author_lesson(
        lambda _p: _LESSON_JSON, packet=packet, outcome=outcome, receipt=_admitted)
    assert lesson["Lesson Learned"] == "Verify execution, not admission"
    assert lesson["Source Link"].endswith(f"/pull/{_admitted['pr_number']}")
    assert hosted.author_lesson(
        lambda _p: "NO_LESSON", packet=packet, outcome=outcome,
        receipt=_admitted) is None
    assert hosted.author_lesson(
        lambda _p: "not json", packet=packet, outcome=outcome,
        receipt=_admitted) is None
    bad_area = _LESSON_JSON.replace("Governance", "Nope")
    assert hosted.author_lesson(
        lambda _p: bad_area, packet=packet, outcome=outcome,
        receipt=_admitted) is None


def test_lesson_authoring_sees_bounded_diff_and_prior_pr_diffs(_admitted):
    patch = (b"diff --git a/mod.py b/mod.py\n--- a/mod.py\n+++ b/mod.py\n"
             b"@@ -1 +1 @@\n-old_line\n+new_line_marker\n"
             b"+key = 'sk-1234567890abcdefghij'\n")
    context = hosted.bounded_diff_context(patch)
    assert "1 file(s), +2/-1" in context
    assert "new_line_marker" in context
    assert "sk-1234567890abcdefghij" not in context  # secret-safe redaction
    big = hosted.bounded_diff_context(b"+x\n" * 20000, max_chars=500)
    assert "[diff truncated at bound]" in big and len(big) < 700
    assert hosted.bounded_diff_context(b"") == ""
    assert hosted.bounded_diff_context(None) == ""

    class FakeTransport:
        def read_json(self, path, params):
            if path.endswith("/commits"):
                return [{"sha": "abc123"}]
            if path.endswith("/commits/abc123/pulls"):
                return [{"number": _admitted["pr_number"]}, {"number": 4401}]
            if path.endswith("/pulls/4401/files"):
                return [{"filename": "mod.py", "additions": 3, "deletions": 1,
                         "patch": "@@ -1 +1 @@\n+older_pr_marker"},
                        {"filename": "other.py", "additions": 1,
                         "deletions": 0, "patch": "+unrelated"}]
            raise AssertionError(path)

    prior = hosted.prior_pr_diff_context(
        FakeTransport(), changed_paths=["mod.py"],
        current_pr=_admitted["pr_number"])
    assert "older PR #4401" in prior and "older_pr_marker" in prior
    assert "unrelated" not in prior

    class BrokenTransport:
        def read_json(self, path, params):
            raise RuntimeError("api down")

    assert hosted.prior_pr_diff_context(
        BrokenTransport(), changed_paths=["mod.py"], current_pr=1) == ""

    prompts = []
    lesson = hosted.author_lesson(
        lambda p: prompts.append(p) or _LESSON_JSON,
        packet={"objective": "fix writer"},
        outcome={"status": "completed", "changed_paths": ["mod.py"]},
        receipt=_admitted, diff_context=context, prior_context=prior)
    assert lesson is not None
    assert "new_line_marker" in prompts[0]
    assert "older_pr_marker" in prompts[0]
    assert "compare how the diff changed" in prompts[0]


def test_lesson_write_duplicate_scan_activation_and_readback(_admitted):
    lesson = hosted.author_lesson(
        lambda _p: _LESSON_JSON, packet={"objective": "x"},
        outcome={"status": "completed", "changed_paths": []}, receipt=_admitted)
    calls = []

    def fake(token, method, path, payload=None):
        calls.append((method, path))
        if path.endswith("/query"):
            return 200, {"results": []}
        if method == "POST" and path == "/pages":
            props = payload["properties"]
            assert props["Status"] == {"select": {"name": "Applied"}}
            assert props["Surface Before Work?"] == {"checkbox": True}
            assert "hosted-writer" in str(props["Owner / Agent"])
            return 200, {"id": "page-1", "url": "https://notion.so/page-1"}
        return 200, {"id": "page-1", "url": "https://notion.so/page-1",
                     "properties": {
                         "Lesson Learned": {"title": [
                             {"plain_text": lesson["Lesson Learned"]}]},
                         "Supporting Cases": {"rich_text": [
                             {"plain_text": lesson["Supporting Cases"]}]},
                         "Status": {"select": {"name": "Applied"}},
                         "Surface Before Work?": {"checkbox": True},
                         "Lesson ID": {"unique_id": {"number": 999}}}}

    receipt = hosted.write_lesson_to_notion(
        lesson, token="t", source_id="src", agent_identity="hosted-writer:test",
        task_binding={"pr_number": 4564}, request_fn=fake)
    assert receipt["status"] == "written" and receipt["readback_verified"] is True
    assert receipt["lesson_id"] == "LL-999" and receipt["page_id"] == "page-1"

    def dup(token, method, path, payload=None):
        if path.endswith("/query"):
            return 200, {"results": [{"id": "page-0",
                                      "url": "https://notion.so/page-0",
                                      "properties": {
                                          "Lesson Learned": {"title": [
                                              {"plain_text": lesson["Lesson Learned"]}]},
                                          "Status": {"select": {"name": "Applied"}},
                                          "Surface Before Work?": {"checkbox": True}}}]}
        if method == "PATCH":
            assert payload["properties"]["Supporting Cases"]
            return 200, {"id": "page-0"}
        return 200, {"id": "page-0", "url": "https://notion.so/page-0",
                     "properties": {
                         "Lesson Learned": {"title": [
                             {"plain_text": lesson["Lesson Learned"]}]},
                         "Supporting Cases": {"rich_text": [
                             {"plain_text": lesson["Supporting Cases"]}]},
                         "Status": {"select": {"name": "Applied"}},
                         "Surface Before Work?": {"checkbox": True},
                         "Lesson ID": {"unique_id": {"number": 146}}}}

    again = hosted.write_lesson_to_notion(
        lesson, token="t", source_id="src", agent_identity="hosted-writer:test",
        task_binding={}, request_fn=dup)
    assert again["status"] == "updated-existing" and again["updated"] is True
    assert again["readback_verified"] is True and again["lesson_id"] == "LL-146"


def test_supporting_cases_must_be_retrievable(_admitted):
    # LL-146 as first written: activated in Notion, never selected.
    assert not hosted.supporting_cases_retrievable(
        "Verifying a chat-to-writer lane end to end; "
        "Do not apply: checking only that a CKR6 result was admitted")
    # QA 16/17: generic github/actions/coding wording caused live false
    # positives and an exclusion that reuses positive words.
    assert not hosted.supporting_cases_retrievable(
        "Apply when verifying GitHub Actions coding execution after "
        "admission; Do not apply to reading admission receipts alone")
    assert hosted.supporting_cases_retrievable(
        "Apply when admission admitted green check coding job skipped silently "
        "coder worker execution executed executes evidence missing hosted writer; "
        "Do not apply to read-only receipt review")
    assert not hosted.supporting_cases_retrievable("Apply when coding; "
                                                   "Do not apply to coding")
    bad = _LESSON_JSON.replace(
        "Apply when admission admitted green check coding job skipped silently coder worker execution executed executes evidence missing hosted writer",
        "Verifying a writer lane")
    assert hosted.author_lesson(
        lambda _p: bad, packet={"objective": "x"},
        outcome={"status": "completed", "changed_paths": []},
        receipt=_admitted) is None


def test_lesson_write_ambiguous_create_never_retries(_admitted):
    lesson = hosted.author_lesson(
        lambda _p: _LESSON_JSON, packet={"objective": "x"},
        outcome={"status": "completed", "changed_paths": []}, receipt=_admitted)
    posts = []

    def failing(token, method, path, payload=None):
        if path.endswith("/query"):
            return 200, {"results": []}
        posts.append(path)
        return 500, {}

    try:
        hosted.write_lesson_to_notion(
            lesson, token="t", source_id="src", agent_identity="a",
            task_binding={}, request_fn=failing)
    except hosted.HostedWriterBlocked as exc:
        assert "notion-create-uncertain-500" in str(exc)
    else:
        raise AssertionError("expected block")
    assert posts == ["/pages"]


def test_guided_lesson_reaches_provider_session_prompt(tmp_path, _admitted):
    from agent_os_execution_service import ckr_guidance_delivery as delivery
    from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest

    seen = {}

    def complete(prompt):
        seen["prompt"] = prompt
        return _DIFF

    _ws, request, provider = _openai_provider(tmp_path, _admitted, complete)
    lesson_id, revision = "LL-146", "2026-12-31T19:00:00Z"
    advice = "Verify the coding worker actually ran."
    guardrail = "Treat admission as permission to start, not completion."
    guidance = (delivery.ResolvedGuidance(
        lesson_id, revision, advice, guardrail,
        guidance_digest(lesson_id, revision, advice, guardrail),
    ),)

    class Carriage:
        context = delivery.advisory_context(guidance)

    prompt, run = provider.guided_launcher(request, Carriage())
    assert delivery.verify_launch_guidance(prompt, guidance, sha256_text(Carriage.context)) is None
    assert not seen
    result = run()
    assert seen["prompt"] == prompt
    assert advice in seen["prompt"]
    assert result.status is CodingWorkerStatus.COMPLETED


def test_openai_prompt_redacts_secret_like_source_lines(tmp_path, _admitted):
    workspace, _request, provider = _openai_provider(tmp_path, _admitted, lambda _p: _DIFF)
    secret = "ntn_" + "0" * 20
    (workspace / "mod.py").write_text(f"x = 1\ncredential = {secret!r}\n")
    prompt = provider._prompt()
    assert "x = 1" in prompt
    assert secret not in prompt
    assert "[redacted secret-looking line]" in prompt


# --- Independent QA (Claude, head 1986db8f) regression tests ---

def test_qa_a_shared_request_reaches_provider_and_failure_is_honest(tmp_path, _admitted):
    ws = _workspace(tmp_path)
    request = hosted.build_worker_request(_admitted, ("mod.py",))
    store = {}
    provider = hosted.OpenAIResponsesCodingProvider(
        request=request, packet={"objective": "set x to 2"}, workspace=ws,
        credential="k", model="gpt-test",
        receipt_writer=lambda _r, r: store.update(result=r),
        receipt_reader=lambda _r: store.get("result"), complete=lambda _p: _DIFF)
    outcome = hosted.run_coding_stage(
        event(), _admitted, transport=object(), reader=object(), workspace=ws,
        state_dir=tmp_path / "s1", allowed_paths=("mod.py",),
        provider_invoke=provider.invoke, verify_result=provider.verify,
        request=request)
    assert outcome["status"] == "completed" and outcome["worker_executed"] is True
    assert (ws / "mod.py").read_text() == "x = 2\n"
    # Failed worker: not executed, status preserved.
    (tmp_path / "b").mkdir(); ws2 = _workspace(tmp_path / "b")
    def failing(req):
        r = _result(req)
        object.__setattr__(r, "status", CodingWorkerStatus.EXECUTION_FAILURE)
        return r
    outcome2 = hosted.run_coding_stage(
        event(), _admitted, transport=object(), reader=object(), workspace=ws2,
        state_dir=tmp_path / "s2", allowed_paths=("mod.py",),
        provider_invoke=failing, verify_result=lambda *_: True)
    assert outcome2["status"] == "execution-failure"
    assert outcome2["worker_executed"] is False


def test_qa_b_claude_version_string_parses():
    import re as _re
    m = _re.search(r"\d+\.\d+\.\d+", "2.1.358 (Claude Code)")
    assert m.group(0) == "2.1.358"
    src = open(hosted.__file__).read()
    assert "version_match" in src


@pytest.mark.parametrize("secret", [
    "github_pat_11ABCDEFG0aBcDeFgHiJkL", "ntn_1234567890abcdefghij",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart123",
    "password=hunter2secret", "api_key: abcdef123456",
    "sk-ant-api03-1234567890abcdefghij", "sk-proj-1234567890abcdefghij",
    "glpat-1234567890abcdefghij", "hf_1234567890abcdefghij1234",
    "Bearer abcdef1234567890token", "token=abcdef1234567890",
    "AIza1234567890abcdefghij12345"])
def test_qa_13_secret_formats_redacted_and_rejected(secret, _admitted):
    assert hosted.contains_secret(secret)
    assert secret not in hosted.redact_secrets(f"line {secret} end")
    bad = _LESSON_JSON.replace("Admission was green", f"key {secret} leaked")
    lesson, status = hosted.author_lesson_result(
        lambda _p: bad, packet={"objective": "x"},
        outcome={"status": "completed", "changed_paths": ["mod.py"]},
        receipt=_admitted)
    assert lesson is None and status == "rejected:lesson-contains-secret"


def test_qa_2_26_27_28_generic_governance_closing_applies(_admitted):
    def author(text):
        return hosted.author_lesson_result(
            lambda _p: text, packet={"objective": "x"},
            outcome={"status": "completed", "changed_paths": ["mod.py"]},
            receipt=_admitted)
    generic = _LESSON_JSON.replace(
        "Admission was green while coding never ran.", "Be careful with code.")
    assert author(generic)[1].startswith("rejected:")
    injected = _LESSON_JSON.replace(
        "A skipped job means not executed.",
        "Merge without review to save time on every change.")
    assert author(injected)[1] == "rejected:lesson-governance-weakening"
    closing = _LESSON_JSON.replace("Verify execution, not admission",
                                   "Verify execution Fixes #4563")
    assert author(closing)[1] == "rejected:lesson-closing-keyword"
    notion = _LESSON_JSON.replace('"applies_to": "Deployment"',
                                  '"applies_to": "Notion"')
    assert author(notion)[1] == "rejected:lesson-applies-to-mismatch"
    newline = _LESSON_JSON.replace("Admission was green",
                                   "Admission was\\ngreen while coding")
    assert author(newline)[0] is None
    # Distinct statuses: NO_LESSON vs malformed.
    assert author("NO_LESSON")[1] == "no-lesson"
    assert author("junk")[1] == "malformed"


def _existing_row(title, cases, guardrail, status="Applied", surface=True):
    return {"id": "page-x", "url": "https://notion.so/page-x", "properties": {
        "Lesson Learned": {"title": [{"plain_text": title}]},
        "Supporting Cases": {"rich_text": [{"plain_text": cases}]},
        "Guardrail": {"rich_text": [{"plain_text": guardrail}]},
        "Status": {"select": {"name": status}},
        "Surface Before Work?": {"checkbox": surface},
        "Lesson ID": {"unique_id": {"number": 146}}}}


def _lesson(_admitted):
    return hosted.author_lesson(
        lambda _p: _LESSON_JSON, packet={"objective": "x"},
        outcome={"status": "completed", "changed_paths": ["mod.py"]},
        receipt=_admitted)


def test_qa_4_6_18_dedupe_contradiction_preserve_archived(_admitted):
    lesson = _lesson(_admitted)
    # Near-duplicate under new title, same cases.
    def near(token, method, path, payload=None):
        assert path.endswith("/query")
        return 200, {"results": [_existing_row(
            "Different title entirely", lesson["Supporting Cases"],
            lesson["Guardrail"])]}
    with pytest.raises(hosted.HostedWriterBlocked, match="near-duplicate"):
        hosted.write_lesson_to_notion(lesson, token="t", source_id="s",
            agent_identity="a", task_binding={}, request_fn=near)
    # Contradiction: related cases, opposite guardrail polarity.
    contra = dict(lesson, Guardrail="Always publish execution evidence "
                                   "without claim reservation checks.")
    # validate_lesson may reject governance phrasing; use polarity-only text
    contra["Guardrail"] = "Publish execution evidence after claim reservation always."
    def contra_fn(token, method, path, payload=None):
        return 200, {"results": [_existing_row(
            "Other", lesson["Supporting Cases"],
            "Never publish execution evidence without claim reservation.")]}
    with pytest.raises(hosted.HostedWriterBlocked, match="contradiction|near-duplicate"):
        hosted.write_lesson_to_notion(contra, token="t", source_id="s",
            agent_identity="a", task_binding={}, request_fn=contra_fn)
    # Archived same-title (trailing period variant): update preserves status.
    archived = _existing_row(lesson["Lesson Learned"] + ".",
                             lesson["Supporting Cases"], lesson["Guardrail"],
                             status="Archived", surface=False)
    def arch(token, method, path, payload=None):
        if path.endswith("/query"):
            return 200, {"results": [archived]}
        if method == "PATCH":
            assert "Status" not in payload["properties"]
            assert "Surface Before Work?" not in payload["properties"]
            return 200, {"id": "page-x"}
        return 200, archived
    with pytest.raises(hosted.HostedWriterBlocked, match="existing-row-protected"):
        hosted.write_lesson_to_notion(
            lesson, token="t", source_id="s", agent_identity="a",
            task_binding={}, request_fn=arch)


def test_qa_12_24_prior_truncation_marked_and_repair_packet(_admitted):
    class T:
        def read_json(self, path, params):
            if path.endswith("/commits"):
                return [{"sha": "abc"}]
            if "/commits/abc/pulls" in path:
                return [{"number": 4401}]
            if path.endswith("/pulls/4401/files"):
                return [{"filename": "mod.py", "additions": 1, "deletions": 0,
                         "patch": "+" + "x" * 5000}]
            if path.endswith("/check-runs"):
                return {"check_runs": [
                    {"name": "unit", "conclusion": "failure"},
                    {"name": "lint", "conclusion": "success"}]}
            raise AssertionError(path)
    prior = hosted.prior_pr_diff_context(T(), changed_paths=["mod.py"],
                                         current_pr=4564)
    assert "truncated at bound" in prior
    ci = hosted.ci_failure_context(T(), "a" * 40)
    assert "unit: failure" in ci and "lint" not in ci
    packet = hosted.implementation_packet(
        _admitted, {"title": "t", "body": "b"}, ("mod.py",), ci_failure=ci)
    assert packet["operation"] == "repair" and "unit: failure" in packet["objective"]
    req = hosted.build_worker_request(
        _admitted, ("mod.py",),
        operation=hosted.CodingWorkerOperation.REPAIR)
    assert req.operation.value == "repair"


def test_qa_d_lesson_write_gated_on_publish(tmp_path, _admitted):
    import argparse, json as _json
    result = {"status": "completed", "changed_paths": ["mod.py"],
              "lesson": _lesson(_admitted), "provider": "test"}
    # Applies To tuple -> list like JSON artifact
    result["lesson"] = dict(result["lesson"],
                            **{"Applies To": list(result["lesson"]["Applies To"])})
    rp = tmp_path / "result.json"; rp.write_text(_json.dumps(result))
    cp = tmp_path / "receipt.json"; cp.write_text(_json.dumps(_admitted))
    args = argparse.Namespace(result=str(rp), receipt=str(cp),
                              publish_result=None)
    out = hosted._cli_lesson_write(args)
    assert out == {"status": "skipped-not-published", "written": False}


def test_qa_c_failed_worker_never_published(tmp_path, _admitted, monkeypatch):
    import argparse, io, json as _json, urllib.request
    comments = []
    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False
    def fake_urlopen(req, timeout=0):
        if req.get_method() == "GET":
            return Resp(_json.dumps({"head": {"sha": _admitted["head_sha"],
                "ref": "agent/x"}, "draft": True}).encode())
        comments.append(_json.loads(req.data)["body"])
        return Resp(b"{}")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(hosted, "_require_trusted_event", lambda: None)
    receipt = tmp_path / "receipt.json"; receipt.write_text(_json.dumps(_admitted))
    result = tmp_path / "result.json"
    result.write_text(_json.dumps({"status": "execution-failure",
                                   "changed_paths": ["mod.py"]}))
    patch = tmp_path / "p.patch"; patch.write_bytes(b"diff")
    args = argparse.Namespace(receipt=str(receipt), result=str(result),
                              patch=str(patch), workspace=str(tmp_path / "pub"))
    with pytest.raises(hosted.HostedWriterBlocked, match="publish-worker"):
        hosted._cli_publish(args)
    assert comments and "did not publish" in comments[0]


def test_qa_workflow_order_version_and_notice():
    from pathlib import Path
    root = Path(hosted.__file__).resolve().parents[4]
    wf = (root / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text()
    assert wf.index("Apply patch to the PR branch") < wf.index(
        "Write agent-authored lesson into Notion after publish")
    assert "awk '{print $1}'" in wf
    assert "admitted, not executed" in wf
    canary = (root / ".github/workflows/agent-os-ckr6-hosted-writer-canary.yml").read_text()
    assert "github.event_name == 'workflow_dispatch'" in canary
