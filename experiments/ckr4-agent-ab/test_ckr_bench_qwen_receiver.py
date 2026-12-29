"""Private Qwen receiving-adapter tests: synthetic evidence only, no Ollama."""
from __future__ import annotations

import json
import os

import pytest

from agent_os_execution_service.ckr_guidance_delivery import guidance_identity_sha256
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from ckr_bench_qwen_receiver import (
    ARMS, MODEL, ProtectedQwenBlocked, _hash, _apply_one,
    claim_with_owner_pinned_ckr6_fence, read_local_ollama_digest,
    _run_private_three_arm_attempt, run_private_three_arm_attempt,
)

HEAD = "a" * 40
DIGEST = "d" * 64
HOST = "Repair only the allowlisted Python source and preserve other invariants."
TASK = "The flag should be True; return a unique old/new substring replacement."
PLACEBO = "Unrelated print-layout note: align classroom worksheets and page headers."
SOURCE = "flag = False\n"
NEXT = "Check that previously selected guidance is still current at the source."
GUARD = "Do not treat stale lesson provenance as current."
REVISION = "2026-12-10T15:03:00.000Z"
LESSON_SHA = guidance_digest("LL-38", REVISION, NEXT, GUARD)
IDENTITY = guidance_identity_sha256([("LL-38", REVISION, LESSON_SHA)])


def spec():
    return {
        "schema": "agent-os-ckr-bench/private-qwen-attempt-v1",
        "frozen": True,
        "repository": "Blummer92/agent-os",
        "pr_number": 4529,
        "request_id": 777,
        "head_sha": HEAD,
        "task_id": "development-canary-do-not-score",
        "model": MODEL,
        "model_digest": DIGEST,
        "source_sha256": _hash(SOURCE),
        "host_instructions_sha256": _hash(HOST),
        "task_prompt_sha256": _hash(TASK),
        "placebo_sha256": _hash(PLACEBO),
        "selected_lesson": {
            "lesson_id": "LL-38",
            "source_revision": REVISION,
            "guidance_sha256": LESSON_SHA,
        },
        "interface": "direct", "seed": 20261229,
        "temperature": 0, "num_ctx": 8192, "num_predict": 1200,
        "max_calls_per_arm": 1,
        "arm_order": ["unrelated_placebo", "authenticated_applicable_ckr", "no_lesson"],
    }


def verified(*, identity=IDENTITY, next_time=NEXT):
    return {
        "status": "verified", "delivery_classification": "verified-tool-result-returned",
        "repository": "Blummer92/agent-os",
        "thread": 4529, "kind": "pr", "expected_head_sha": HEAD,
        "request_comment_id": 777, "producer_comment_id": 888,
        "execution_authorized": False,
        "guidance_identity_sha256": identity,
        "guidance": [{
            "lesson_id": "LL-38", "source_revision": REVISION,
            "guidance_sha256": LESSON_SHA,
            "what_to_do_next_time": next_time, "guardrail": GUARD,
        }],
    }


def run(*, configuration=None, reader=None, sender=None, claim=None, source=SOURCE,
        task=TASK, placebo=PLACEBO, model_digest=DIGEST):
    configuration = configuration if configuration is not None else spec()
    reader = reader if reader is not None else (lambda *args: verified())
    sender = sender if sender is not None else (lambda payload: {
        "model": MODEL,
        "message": {"content": json.dumps({"old": "False", "new": "True"})},
        "prompt_eval_count": 123, "eval_count": 45,
    })
    return _run_private_three_arm_attempt(
        spec=configuration, source=source, host_instructions=HOST,
        task_prompt=task, placebo=placebo, claim_once=claim if claim is not None else
        (lambda key: True),
        _read=reader, _send=sender, _local_digest=lambda: model_digest,
    )


def test_authenticated_guidance_reaches_local_qwen_only_in_treatment():
    seen, claims, reads = [], [], []
    def loader(*args):
        reads.append(args)
        return verified()
    def sender(payload):
        seen.append(payload)
        return {
            "model": MODEL,
            "message": {"content": '{"old":"False","new":"True"}'},
            "prompt_eval_count": 123, "eval_count": 45,
        }
    result = run(reader=loader, sender=sender, claim=lambda key: claims.append(key) or True)
    assert len(reads) == 1
    assert reads[0] == ("Blummer92/agent-os", 4529, 777, "pr", HEAD)
    assert len(claims) == 1
    assert len(seen) == 3
    assert all(p["model"] == MODEL and p["format"] == "json" and
               p["options"]["num_predict"] == 1200 and
               p["options"]["seed"] == 20261229 for p in seen)
    text = {arm: p["messages"][1]["content"]
            for arm, p in zip(spec()["arm_order"], seen)}
    assert NEXT in text["authenticated_applicable_ckr"]
    assert GUARD in text["authenticated_applicable_ckr"]
    assert NEXT not in text["no_lesson"]
    assert GUARD not in text["unrelated_placebo"]
    assert PLACEBO in text["unrelated_placebo"]
    assert PLACEBO not in text["authenticated_applicable_ckr"]
    assert PLACEBO not in text["no_lesson"]
    assert {p["messages"][0]["content"] for p in seen} == {
        seen[0]["messages"][0]["content"]}
    assert set(result["private_candidate_sources_DO_NOT_PUBLISH"]) == set(ARMS)
    assert all(v == "flag = True\n" for v in
               result["private_candidate_sources_DO_NOT_PUBLISH"].values())
    assert result["independent_effectiveness_grades"] == 0
    receipts = result["text_free_receipts_REQUIRE_INDEPENDENT_AUDIT"]
    assert [r["arm"] for r in receipts] == spec()["arm_order"]
    assert all(r["error_code"] is None and r["model_calls"] == 1
               for r in receipts)
    assert all(r["independent_provider_input_receipt"] is False for r in receipts)
    assert receipts[1]["private_guidance_identity_sha256"] == IDENTITY
    assert receipts[0]["private_guidance_identity_sha256"] is None
    assert receipts[2]["private_guidance_identity_sha256"] is None
    public_receipts = json.dumps(receipts)
    assert NEXT not in public_receipts and GUARD not in public_receipts
    assert PLACEBO not in public_receipts
    assert "PRIVATE_UNGRADED_NOT_CANONICAL_EFFICACY" == result["classification"]


@pytest.mark.parametrize("bad", [
    {"status": "blocked", "guidance": [], "reason_code": "host-unconfigured"},
    {"status": "sufficient", "guidance": [], "reason_code": None},
    {**verified(), "execution_authorized": True},
    {**verified(), "request_comment_id": 888},
    {**verified(), "expected_head_sha": "b" * 40},
    {**verified(), "guidance_identity_sha256": "f" * 64},
])
def test_fake_or_stale_retrieval_fails_before_qwen(bad):
    calls = []
    with pytest.raises(ProtectedQwenBlocked):
        run(reader=lambda *args: bad, sender=lambda p: calls.append(p))
    assert not calls


def test_tampered_guidance_digest_rejected_without_exposing_private_text():
    private_text = "super secret lesson should not appear in errors"
    calls = []
    with pytest.raises(ProtectedQwenBlocked) as exc:
        run(reader=lambda *args: verified(next_time=private_text),
            sender=lambda p: calls.append(p))
    assert str(exc.value) == "ckr-guidance-digest-mismatch"
    assert private_text not in str(exc.value)
    assert calls == []


def test_no_durable_host_claim_refuses_before_any_model_call():
    calls = []
    with pytest.raises(ProtectedQwenBlocked, match="private-host-fence-required"):
        _run_private_three_arm_attempt(
            spec=spec(), source=SOURCE, host_instructions=HOST,
            task_prompt=TASK, placebo=PLACEBO,
            claim_once=None, _read=lambda *args: verified(),
            _send=lambda p: calls.append(p), _local_digest=lambda: DIGEST)
    assert calls == []


def test_one_use_fence_refuses_replay_without_qwen_call():
    keys, calls = set(), []
    def claim(key):
        if key in keys:
            return False
        keys.add(key)
        return True
    first = run(claim=claim, sender=lambda p: {
        "model": MODEL, "message": {"content": '{"old":"False","new":"True"}'}})
    assert len(first["text_free_receipts_REQUIRE_INDEPENDENT_AUDIT"]) == 3
    with pytest.raises(ProtectedQwenBlocked, match="private-host-fence-rejected"):
        run(claim=claim, sender=lambda p: calls.append(p))
    assert not calls


@pytest.mark.parametrize("change,reason", [
    ({"frozen": False}, "trial-identity-invalid"),
    ({"head_sha": "not-a-sha"}, "trial-identity-invalid"),
    ({"request_id": True}, "trial-identity-invalid"),
    ({"source_sha256": "f" * 64}, "source-hash-mismatch"),
    ({"model_digest": None}, "model-digest-not-pinned"),
    ({"arm_order": ["no_lesson"] * 3}, "trial-not-preregistered"),
    ({"seed": 1}, "trial-not-preregistered"),
    ({"task_prompt_sha256": "0" * 64}, "trial-not-preregistered"),
])
def test_preregistration_and_hashes_fail_closed(change, reason):
    configuration = spec()
    configuration.update(change)
    with pytest.raises(ProtectedQwenBlocked) as exc:
        run(configuration=configuration)
    assert str(exc.value) == reason


def test_provider_response_never_becomes_independent_qa():
    r = run(sender=lambda p: {
        "model": MODEL, "message": {"content": '{"old":"x","new":"y"}'},
        "prompt_eval_count": 200, "eval_count": 8})
    assert not r["private_candidate_sources_DO_NOT_PUBLISH"]
    receipts = r["text_free_receipts_REQUIRE_INDEPENDENT_AUDIT"]
    assert all(x["error_code"] == "qwen-edit-invalid" for x in receipts)
    assert all(x["independent_hidden_grader"] == "not-run" for x in receipts)


def test_wrong_model_or_pin_refuses_production_of_successful_patch():
    assert all(x["error_code"] == "qwen-model-mismatch" for x in
               run(sender=lambda p: {"model": "other", "message": {
                   "content": '{"old":"False","new":"True"}'}})[
                       "text_free_receipts_REQUIRE_INDEPENDENT_AUDIT"])
    with pytest.raises(ProtectedQwenBlocked, match="qwen-model-digest-mismatch"):
        run(model_digest="f" * 64)


def test_source_edit_restricted_to_unique_compilable_replacement():
    assert _apply_one("x = False\n", {"message": {
        "content": '{"old":"False","new":"True"}'}}) == "x = True\n"
    assert _apply_one("x = False\ny = False\n", {"message": {
        "content": '{"old":"False","new":"True"}'}}) is None
    assert _apply_one("x = False\n", {"message": {
        "content": '{"old":"False","new":"def invalid"}'}}) is None
    assert _apply_one("x = False\n", {"message": {
        "content": '{"old":"False","new":"True","path":"/tmp/secret"}'}}) is None


def test_owner_pinned_existing_fence_is_crash_safe_and_one_use(tmp_path, monkeypatch):
    from agent_os_execution_service import ckr6_private_coder_delivery as old
    rootfd = os.open(str(tmp_path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        monkeypatch.setattr(old, "_open_dispatch_fence_dir",
                            lambda env: os.dup(rootfd))
        key = _hash("protected-experiment-claim")
        assert claim_with_owner_pinned_ckr6_fence(key) is True
        assert (tmp_path / (key + ".json")).is_file()
        record = json.loads((tmp_path / (key + ".json")).read_text())
        assert record["state"] == "dispatch-uncertain"
        assert record["identity_sha256"] == key
        assert claim_with_owner_pinned_ckr6_fence(key) is False
    finally:
        os.close(rootfd)


def test_unconfigured_protected_fence_refuses(monkeypatch):
    from agent_os_execution_service import ckr6_private_coder_delivery as old
    from agent_os_execution_service.ckr6_private_coder_delivery import PrivateCoderDeliveryRefused
    def unavailable(env):
        raise PrivateCoderDeliveryRefused("dispatch-fence-unconfigured")
    monkeypatch.setattr(old, "_open_dispatch_fence_dir", unavailable)
    assert claim_with_owner_pinned_ckr6_fence(_hash("task")) is False


def test_real_local_digest_contract_checks_exact_model(monkeypatch):
    import ckr_bench_qwen_receiver as receiver
    calls = []
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, n):
            return json.dumps({"models": [
                {"name": "qwen3.5:9b", "digest": DIGEST},
                {"name": "other", "digest": "f" * 64},
            ]}).encode()
    monkeypatch.setattr(receiver, "urlopen", lambda url, timeout: (
        calls.append(url) or Response()))
    assert read_local_ollama_digest() == DIGEST
    assert calls == ["http://127.0.0.1:11434/api/tags"]


def test_no_model_tag_never_uses_unpinned_qwen(monkeypatch):
    import ckr_bench_qwen_receiver as receiver
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, n):
            return b'{"models":[{"name":"qwen3.5:9b","digest":"unverified"}]}'
    monkeypatch.setattr(receiver, "urlopen", lambda url, timeout: Response())
    with pytest.raises(ProtectedQwenBlocked, match="qwen-model-digest-unavailable"):
        read_local_ollama_digest()


def test_live_entrypoint_is_default_off_before_ckr_reader_or_model(monkeypatch):
    monkeypatch.delenv("AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED", raising=False)
    monkeypatch.delenv("AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256", raising=False)
    with pytest.raises(ProtectedQwenBlocked, match="owner-qwen-trial-not-enabled"):
        run_private_three_arm_attempt(
            spec=spec(), source=SOURCE, host_instructions=HOST,
            task_prompt=TASK, placebo=PLACEBO)


def test_owner_manifest_pin_must_match_pre_registered_exact_object(monkeypatch):
    monkeypatch.setenv("AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256", "f" * 64)
    with pytest.raises(ProtectedQwenBlocked, match="owner-manifest-pin-invalid"):
        run_private_three_arm_attempt(
            spec=spec(), source=SOURCE, host_instructions=HOST,
            task_prompt=TASK, placebo=PLACEBO)


def test_sealed_live_entrypoint_cannot_inject_public_reader_or_fence():
    import inspect
    parameters = inspect.signature(run_private_three_arm_attempt).parameters
    assert set(parameters) == {
        "spec", "source", "host_instructions", "task_prompt", "placebo"}
    assert "_read" not in parameters
    assert "_send" not in parameters
    assert "claim_once" not in parameters


def test_exact_owner_manifest_pin_uses_only_canonical_private_dependencies(monkeypatch):
    import ckr_bench_qwen_receiver as receiver
    configuration = spec()
    canonical = json.dumps(configuration, sort_keys=True, separators=(",", ":"),
                           allow_nan=False)
    monkeypatch.setenv("AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256", _hash(canonical))
    captured = []
    def internal(**kwargs):
        captured.append(kwargs)
        return {"stub_only": True}
    monkeypatch.setattr(receiver, "_run_private_three_arm_attempt", internal)
    result = run_private_three_arm_attempt(
        spec=configuration, source=SOURCE, host_instructions=HOST,
        task_prompt=TASK, placebo=PLACEBO)
    assert result == {"stub_only": True}
    assert len(captured) == 1
    assert captured[0]["_read"] is receiver.retrieve_agent_os_verified_guidance_tool
    assert captured[0]["_send"] is receiver.send_to_local_ollama
    assert captured[0]["_local_digest"] is receiver.read_local_ollama_digest
    assert captured[0]["claim_once"] is receiver.claim_with_owner_pinned_ckr6_fence


def test_owner_manifest_pin_refuses_unserializable_input(monkeypatch):
    monkeypatch.setenv("AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256", "a" * 64)
    bad = spec()
    bad["unknown"] = object()
    with pytest.raises(ProtectedQwenBlocked, match="owner-manifest-pin-invalid"):
        run_private_three_arm_attempt(
            spec=bad, source=SOURCE, host_instructions=HOST,
            task_prompt=TASK, placebo=PLACEBO)
