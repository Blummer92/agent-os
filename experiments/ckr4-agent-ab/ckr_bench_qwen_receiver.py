"""Experimental protected-host CKR2/CKR6 -> local Qwen receiving boundary.

Never execute this file in public pull_request jobs with secrets. A protected
owner host must install the canonical private guidance reader and a durable
one-use dispatch fence; tests use fakes but cannot attest deployment.

The independent full-module grader is a DIFFERENT runner. Returned candidate
source and model output remain PRIVATE pending separate leakage review. This
adapter does not publish, merge, edit a repository or grade hidden tests.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
import re
from typing import Callable
from urllib.request import Request, urlopen

from agent_os_execution_service.ckr6_agent_guidance_mcp import (
    retrieve_agent_os_verified_guidance_tool,
)
from agent_os_execution_service.ckr_guidance_delivery import (
    DeliveryRefused, ResolvedGuidance, compose_context, compose_nonmaterial_context,
    guidance_identity_sha256,
)
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest

SCHEMA = "agent-os-ckr-bench/private-qwen-attempt-v1"
MODEL = "qwen3.5:9b"
ARMS = ("no_lesson", "unrelated_placebo", "authenticated_applicable_ckr")
_SHA40 = re.compile(r"[a-f0-9]{40}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_REFUSE = frozenset({
    "trial-identity-invalid", "trial-not-preregistered",
    "source-hash-mismatch", "model-digest-not-pinned",
    "ckr-retrieval-not-verified", "ckr-identity-mismatch",
    "ckr-guidance-digest-mismatch", "ckr-identity-digest-mismatch",
    "ckr-guidance-invalid", "placebo-not-registered",
    "private-host-fence-required", "private-host-fence-rejected",
    "qwen-response-invalid", "qwen-model-mismatch",
    "qwen-model-digest-mismatch", "qwen-edit-invalid",
    "qwen-edit-uncompilable", "qwen-model-digest-unavailable",
    "owner-qwen-trial-not-enabled", "owner-manifest-pin-invalid",
})


class ProtectedQwenBlocked(ValueError):
    """Finite reason only. Never propagate model or private lesson text."""


def _stop(reason: str):
    raise ProtectedQwenBlocked(reason if reason in _REFUSE
                               else "qwen-response-invalid")


def _hash(data: str) -> str:
    return sha256(data.encode("utf-8")).hexdigest()


def _valid_sha(text, pattern):
    return type(text) is str and pattern.fullmatch(text) is not None


def _identity(spec: dict, source: str):
    if (type(spec) is not dict or spec.get("schema") != SCHEMA
            or spec.get("frozen") is not True
            or spec.get("repository") != "Blummer92/agent-os"
            or type(spec.get("pr_number")) is not int or spec["pr_number"] < 1
            or type(spec.get("request_id")) is not int or spec["request_id"] < 1
            or not _valid_sha(spec.get("head_sha"), _SHA40)
            or not isinstance(spec.get("task_id"), str) or not spec["task_id"]
            or spec.get("model") != MODEL):
        _stop("trial-identity-invalid")
    if (not _valid_sha(spec.get("source_sha256"), _SHA256)
            or _hash(source) != spec["source_sha256"]):
        _stop("source-hash-mismatch")
    if not _valid_sha(spec.get("model_digest"), _SHA256):
        _stop("model-digest-not-pinned")
    if (type(spec.get("selected_lesson")) is not dict
            or set(spec["selected_lesson"]) !=
                {"lesson_id", "source_revision", "guidance_sha256"}
            or not _valid_sha(spec["selected_lesson"].get("guidance_sha256"), _SHA256)
            or any(type(spec["selected_lesson"].get(k)) is not str or
                   not spec["selected_lesson"][k].strip()
                   for k in ("lesson_id", "source_revision"))):
        _stop("trial-not-preregistered")
    if not _valid_sha(spec.get("placebo_sha256"), _SHA256):
        _stop("placebo-not-registered")
    if (not _valid_sha(spec.get("host_instructions_sha256"), _SHA256)
            or not _valid_sha(spec.get("task_prompt_sha256"), _SHA256)
            or type(spec.get("arm_order")) is not list
            or len(spec["arm_order"]) != 3
            or set(spec["arm_order"]) != set(ARMS)):
        _stop("trial-not-preregistered")
    if (spec.get("interface") != "direct"
            or spec.get("seed") != 20261229
            or spec.get("temperature") != 0
            or spec.get("num_ctx") != 8192
            or spec.get("num_predict") != 1200
            or spec.get("max_calls_per_arm") != 1):
        _stop("trial-not-preregistered")


def _get_verified_guidance(spec: dict, *, loader: Callable):
    # The only production loader is the existing owner-host CKR2/CKR6
    # verified private reader; this test seam cannot be caller data.
    try:
        r = loader(spec["repository"], spec["pr_number"],
                   spec["request_id"], "pr", spec["head_sha"])
    except Exception:
        _stop("ckr-retrieval-not-verified")
    if (type(r) is not dict or r.get("status") != "verified"
            or r.get("delivery_classification") != "verified-tool-result-returned"
            or r.get("repository") != spec["repository"]
            or r.get("thread") != spec["pr_number"]
            or r.get("kind") != "pr"
            or r.get("expected_head_sha") != spec["head_sha"]
            or r.get("request_comment_id") != spec["request_id"]
            or r.get("execution_authorized") is not False
            or type(r.get("producer_comment_id")) is not int):
        _stop("ckr-retrieval-not-verified")
    lessons = r.get("guidance")
    if type(lessons) is not list or len(lessons) != 1 or type(lessons[0]) is not dict:
        _stop("ckr-identity-mismatch")
    item = lessons[0]
    expected = spec["selected_lesson"]
    if any(item.get(k) != expected[k] for k in expected):
        _stop("ckr-identity-mismatch")
    try:
        g = ResolvedGuidance(
            lesson_id=item["lesson_id"],
            source_revision=item["source_revision"],
            what_to_do_next_time=item["what_to_do_next_time"],
            guardrail=item["guardrail"],
            digest=item["guidance_sha256"],
        )
        computed = guidance_digest(g.lesson_id, g.source_revision,
                                   g.what_to_do_next_time, g.guardrail)
        identity = guidance_identity_sha256([
            (g.lesson_id, g.source_revision, g.digest)])
    except (KeyError, TypeError, ValueError, AttributeError):
        _stop("ckr-guidance-invalid")
    if computed != g.digest:
        _stop("ckr-guidance-digest-mismatch")
    if r.get("guidance_identity_sha256") != identity:
        _stop("ckr-identity-digest-mismatch")
    return g, identity


def _prompts(host: str, task: str, guidance: ResolvedGuidance,
             placebo: str) -> dict[str, str]:
    # Identical authoritative host/task fields across arms. Only the
    # advisory/negative-control material differs.
    if any(type(x) is not str or not x.strip() for x in (host, task, placebo)):
        _stop("trial-not-preregistered")
    no_lesson = compose_nonmaterial_context(host, task)
    irrelevant = compose_nonmaterial_context(
        host, task + "\n\n[UNRELATED NEGATIVE CONTROL - NOT CKR GUIDANCE]\n"
        + placebo)
    actual = compose_context(host, task, (guidance,))
    return dict(zip(ARMS, (no_lesson, irrelevant, actual)))


def _payload(context: str, spec: dict) -> dict:
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content":
             "Repair only the supplied Python source. No network, arbitrary "
             "commands, hidden test access or extra files. Return one JSON "
             "object with only 'old' and 'new' for a unique source replacement."},
            {"role": "user", "content": context},
        ],
        "stream": False, "think": False, "format": "json",
        "options": {
            "num_ctx": spec["num_ctx"],
            "num_predict": spec["num_predict"],
            "temperature": spec["temperature"],
            "seed": spec["seed"],
            "num_thread": 4,
        },
    }


def read_local_ollama_digest() -> str:
    """Require one current full local Ollama digest, not a caller assertion."""
    try:
        with urlopen("http://127.0.0.1:11434/api/tags", timeout=10) as conn:
            if conn.status != 200:
                _stop("qwen-model-digest-unavailable")
            raw = conn.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024:
            _stop("qwen-model-digest-unavailable")
        rows = json.loads(raw).get("models")
        matches = [row.get("digest") for row in rows
                   if type(row) is dict and row.get("name") == MODEL]
        if len(matches) != 1 or not _valid_sha(matches[0], _SHA256):
            _stop("qwen-model-digest-unavailable")
        return matches[0]
    except ProtectedQwenBlocked:
        raise
    except Exception:
        _stop("qwen-model-digest-unavailable")


def send_to_local_ollama(payload: dict) -> dict:
    """Only the loopback Ollama endpoint; never send private lessons remotely."""
    data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    req = Request("http://127.0.0.1:11434/api/chat", data=data,
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=380) as conn:
        if conn.status != 200:
            _stop("qwen-response-invalid")
        answer = conn.read(2 * 1024 * 1024 + 1)
    if len(answer) > 2 * 1024 * 1024:
        _stop("qwen-response-invalid")
    try:
        return json.loads(answer)
    except (TypeError, ValueError, UnicodeError):
        _stop("qwen-response-invalid")


def claim_with_owner_pinned_ckr6_fence(identity: str) -> bool:
    """Reuse the existing protected CKR6 O_EXCL+fsync one-use dispatch fence.

    The stable private directory path comes ONLY from owner-installed service
    environment, never a PR file, task manifest or model response. A missing,
    unsafe or previously claimed fence fails without dispatch.
    """
    from agent_os_execution_service.ckr6_private_coder_delivery import (
        PrivateCoderDeliveryRefused, _claim_dispatch_fence,
        _open_dispatch_fence_dir,
    )
    fd = None
    try:
        fd = _open_dispatch_fence_dir(os.environ)
        _claim_dispatch_fence(fd, identity)
        return True
    except (PrivateCoderDeliveryRefused, OSError, ValueError):
        return False
    finally:
        if fd is not None:
            os.close(fd)


def _apply_one(source: str, answer: dict) -> str | None:
    """Pure source-only patch. None denotes invalid patch, not a failure of CI."""
    if type(answer) is not dict or type(answer.get("message")) is not dict:
        return None
    text = answer["message"].get("content")
    if type(text) is not str or len(text) > 200_000:
        return None
    try:
        edit = json.loads(text)
        if (type(edit) is not dict or set(edit) != {"old", "new"}
                or type(edit["old"]) is not str or not edit["old"]
                or type(edit["new"]) is not str or edit["new"] == edit["old"]
                or source.count(edit["old"]) != 1):
            return None
        candidate = source.replace(edit["old"], edit["new"], 1)
        compile(candidate, "<candidate-source-only>", "exec")
        return candidate
    except (ValueError, TypeError, SyntaxError, UnicodeError):
        return None


def _run_private_three_arm_attempt(
    *, spec: dict, source: str, host_instructions: str, task_prompt: str,
    placebo: str,
    claim_once: Callable[[str], bool] | None,
    # Internal test seam. Only run_private_three_arm_attempt is a live entrypoint.
    _read=None, _send=None, _local_digest=None,
) -> dict:
    """Run one matched task PRIVATELY; never treat local claims as independent QA.

    Nothing in this function may be called with public-CI secrets. Output
    contains private patch source; only the nested text-free 'receipts' may
    be considered for publication *after* independent provenance review.
    """
    _identity(spec, source)
    if (_hash(host_instructions) != spec.get("host_instructions_sha256")
            or _hash(task_prompt) != spec.get("task_prompt_sha256")):
        _stop("trial-not-preregistered")
    actual_digest = (_local_digest or read_local_ollama_digest)()
    if not _valid_sha(actual_digest, _SHA256) or actual_digest != spec["model_digest"]:
        _stop("qwen-model-digest-mismatch")
    if type(placebo) is not str or _hash(placebo) != spec["placebo_sha256"]:
        _stop("placebo-not-registered")
    if claim_once is None or not callable(claim_once):
        _stop("private-host-fence-required")
    g, identity = _get_verified_guidance(
        spec, loader=_read or retrieve_agent_os_verified_guidance_tool)
    try:
        prompt_by_arm = _prompts(host_instructions, task_prompt, g, placebo)
    except (DeliveryRefused, TypeError, ValueError, AttributeError):
        _stop("trial-not-preregistered")
    # One durable fence for all three arms. Exactly one experimental
    # claim per task/head/request; a retry cannot spend or overwrite.
    claim_key = _hash("|".join((spec["head_sha"], spec["task_id"],
                               str(spec["request_id"]), identity)))
    try:
        claimed = claim_once(claim_key)
    except Exception:
        claimed = False
    if claimed is not True:
        _stop("private-host-fence-rejected")
    submit = _send or send_to_local_ollama
    receipts, private_candidates = [], {}
    for arm in spec["arm_order"]:
        payload = _payload(prompt_by_arm[arm], spec)
        request_sha = _hash(json.dumps(payload, sort_keys=True,
                                       separators=(",", ":")))
        response = None
        reason = None
        try:
            response = submit(payload)
            if type(response) is not dict or response.get("model") != MODEL:
                reason = "qwen-model-mismatch"
            else:
                patch = _apply_one(source, response)
                if patch is None:
                    reason = "qwen-edit-invalid"
                else:
                    private_candidates[arm] = patch
        except Exception:
            reason = "qwen-response-invalid"
        receipts.append({
            "arm": arm, "task_id": spec["task_id"],
            "source_sha256": spec["source_sha256"],
            "candidate_sha256": _hash(private_candidates[arm])
                                if arm in private_candidates else None,
            "request_bytes_sha256": request_sha,
            "private_guidance_identity_sha256": identity if arm == ARMS[2] else None,
            "ckr2_ckr6_reader_status": "verified-before-dispatch",
            "ollama_http_response_observed": response is not None and reason != "qwen-model-mismatch",
            "delivery_classification": "local-client-request-and-http-response-only",
            "independent_provider_input_receipt": False,
            "independent_hidden_grader": "not-run",
            "model_calls": 1,
            "prompt_tokens": (response.get("prompt_eval_count") if
                              type(response) is dict and type(response.get("prompt_eval_count")) is int
                              else None),
            "completion_tokens": (response.get("eval_count") if
                                  type(response) is dict and type(response.get("eval_count")) is int
                                  else None),
            "error_code": reason,
        })
    return {
        "schema": "agent-os-ckr-bench/private-three-arm-output-v1",
        "classification": "PRIVATE_UNGRADED_NOT_CANONICAL_EFFICACY",
        "private_candidate_sources_DO_NOT_PUBLISH": private_candidates,
        "text_free_receipts_REQUIRE_INDEPENDENT_AUDIT": receipts,
        "independent_effectiveness_grades": 0,
    }


def run_private_three_arm_attempt(
    *, spec: dict, source: str, host_instructions: str, task_prompt: str,
    placebo: str,
) -> dict:
    """Sealed owner-host entrypoint: NO injectable reader, sender, or fence.

    The owner independently pins the exact preregistered JSON object digest
    in the private service unit and enables execution. PR-supplied YAML,
    task text, manifest content or CKR result cannot enable the host.
    The source checkout containing this module must itself be reviewed and
    installed by the owner, not run from a public PR checkout with secrets.
    """
    if os.environ.get("AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED") != "enabled":
        _stop("owner-qwen-trial-not-enabled")
    pinned = os.environ.get("AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256")
    try:
        encoded = (json.dumps(spec, sort_keys=True, separators=(",", ":"),
                              allow_nan=False) if type(spec) is dict else "")
    except (ValueError, TypeError, OverflowError):
        _stop("owner-manifest-pin-invalid")
    if (len(encoded.encode("utf-8")) > 256 * 1024
            or not _valid_sha(pinned, _SHA256) or _hash(encoded) != pinned):
        _stop("owner-manifest-pin-invalid")
    return _run_private_three_arm_attempt(
        spec=spec, source=source, host_instructions=host_instructions,
        task_prompt=task_prompt, placebo=placebo,
        claim_once=claim_with_owner_pinned_ckr6_fence,
        _read=retrieve_agent_os_verified_guidance_tool,
        _send=send_to_local_ollama,
        _local_digest=read_local_ollama_digest,
    )
