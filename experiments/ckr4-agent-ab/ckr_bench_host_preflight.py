"""Owner-host read-only Qwen/CKR6 deployment preflight, zero model calls.

Run ONLY in independently reviewed source on a dedicated private Ubuntu host.
Never run with credentials on public pull_request CI. This check does not claim
receipt delivery to a model and does not authorize dispatch or mutate a fence.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re

from agent_os_execution_service.ckr6_private_github_handoff import (
    private_attestation_from_host_config, valid_credential,
)
from agent_os_execution_service.ckr6_private_coder_delivery import (
    PrivateCoderDeliveryRefused, _open_dispatch_fence_dir,
)
from ckr_bench_qwen_receiver import (
    _get_verified_guidance, _hash, _identity,
    read_local_ollama_digest, retrieve_agent_os_verified_guidance_tool,
)

_SHA = re.compile(r"^[0-9a-f]{64}$")
EXPECTED_PRIVATE_REPO = "Blummer92/agent-os-ckr6-lessons"


def readiness(spec, source, *, env=None, model_digest_reader=None,
              fence_opener=None, guidance_reader=None):
    """No secrets, lesson content, or source snippets in returned result."""
    e = os.environ if env is None else env
    problems = []
    if e.get("GITHUB_ACTIONS") == "true":
        problems.append("public-actions-host-not-allowed")
    if e.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY") != EXPECTED_PRIVATE_REPO:
        problems.append("approved-private-inbox-unconfigured")
    if not valid_credential(e.get("GITHUB_TOKEN")):
        problems.append("public-proof-read-credential-unavailable")
    if not valid_credential(e.get("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN")):
        problems.append("private-repo-read-credential-unavailable")
    verification_key = e.get("AGENT_OS_CKR6_PRIVATE_RECEIPT_VERIFY_KEY")
    if not isinstance(verification_key, str) or not _SHA.fullmatch(verification_key):
        problems.append("owner-signing-verification-key-unconfigured")
    if e.get("AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED") != "enabled":
        problems.append("owner-trial-activation-not-enabled")
    if not isinstance(spec, dict):
        problems.append("frozen-trial-spec-unavailable")
        spec = {}
    try:
        encoded = json.dumps(spec, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()
    except (TypeError, ValueError, OverflowError):
        encoded = b""
    approved = e.get("AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256")
    if (len(encoded) > 256 * 1024 or not _SHA.fullmatch(approved or "")
            or _hash(encoded.decode()) != approved):
        problems.append("owner-trial-manifest-not-pinned")
    if source is None:
        problems.append("source-not-provided")
    else:
        try:
            _identity(spec, source)
        except Exception:
            problems.append("frozen-source-or-trial-identity-invalid")
    if not problems or all(code in {
            "owner-trial-activation-not-enabled",
            "owner-trial-manifest-not-pinned",
        } for code in problems):
        # Check model and fence even before activation. Both calls are read-only.
        try:
            observed = (model_digest_reader or read_local_ollama_digest)()
            if observed != spec.get("model_digest"):
                problems.append("installed-qwen-model-digest-mismatch")
        except Exception:
            problems.append("local-qwen-model-unavailable")
        fd = None
        try:
            fd = (fence_opener or _open_dispatch_fence_dir)(e)
        except (PrivateCoderDeliveryRefused, ValueError, OSError, TypeError):
            problems.append("protected-durable-fence-unavailable")
        finally:
            if fd is not None:
                os.close(fd)
    if not problems:
        att = private_attestation_from_host_config(
            e, repository=EXPECTED_PRIVATE_REPO,
            thread=spec["pr_number"], request_id=spec["request_id"],
        )
        if att is None:
            problems.append("owner-installed-record-attestation-missing")
        else:
            try:
                g, identity = _get_verified_guidance(
                    spec, loader=guidance_reader or retrieve_agent_os_verified_guidance_tool)
                if not g.lesson_id or not identity:
                    problems.append("private-ckr6-guidance-not-verified")
            except Exception:
                problems.append("private-ckr6-guidance-not-verified")
    return {
        "schema": "agent-os-ckr-bench/host-preflight-v1",
        "status": "READY_FOR_SEPARATE_OWNER_DISPATCH" if not problems
                  else "BLOCKED_NO_DISPATCH",
        "reasons": sorted(set(problems)),
        "model_requests": 0,
        "private_guidance_text_returned": False,
        "dispatch_fence_claimed": False,
        "independent_qa_performed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    try:
        # Only read host-owned local files; do not print private content.
        if (args.spec.is_symlink() or args.source.is_symlink()
                or not args.spec.is_file() or not args.source.is_file()
                or args.spec.stat().st_size > 256 * 1024
                or args.source.stat().st_size > 1024 * 1024):
            raise ValueError("untrusted-local-preflight-input")
        spec = json.loads(args.spec.read_text())
        source = args.source.read_text()
        result = readiness(spec, source)
    except Exception:
        result = {
            "schema": "agent-os-ckr-bench/host-preflight-v1",
            "status": "BLOCKED_NO_DISPATCH",
            "reasons": ["host-input-unavailable"],
            "model_requests": 0,
            "private_guidance_text_returned": False,
            "dispatch_fence_claimed": False,
            "independent_qa_performed": False,
        }
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "READY_FOR_SEPARATE_OWNER_DISPATCH" else 2


if __name__ == "__main__":
    raise SystemExit(main())
