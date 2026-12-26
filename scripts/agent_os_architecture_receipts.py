"""Collect CKR6 run receipts for the published architecture snapshot (read-only).

A receipt says that one owner ``/agent-os ckr6`` issue-start request was
answered by the canonical ``agent-os-ckr6.yml`` run on ``main``. It is written
only when ``ckr6_producer_verification.verify_producer`` - the same proof that
begin-coding admission already requires - binds the request, the run, its
successful execute job, the run-owned attestation and the exact result bytes
to the one posted result comment. Nothing else is accepted: a bot-authored
comment, a green check or an unproven run produces no receipt.

This module adds no new trust logic. It reuses the bridge's request parser,
the mutation gate's owner identity and the producer verifier, reads GitHub
only, writes nothing to GitHub, and records identifiers, timestamps, a result
digest and counts. It never records comment, request or lesson text. It never
fails the snapshot: an error is written as ``status: unavailable`` with a
reason code, and previously published receipts are carried forward.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable, Mapping

from scripts import agent_os_architecture_snapshot as snap

WORKFLOW_FILE = "agent-os-ckr6.yml"
# verify_producer refuses results older than its own window; reading older
# runs would only produce refusals.
WINDOW = timedelta(hours=24)
MAX_RUNS = 50
OPERATION = "issue-start"


class Unproven(ValueError):
    """A finite refusal code; never carries request or result text."""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _stamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _runtime() -> dict[str, Any]:
    """The existing execution-service owners this collector reuses."""
    from agent_os_execution_service import ckr6_github_bridge as bridge
    from agent_os_execution_service import ckr6_mutation_gate as gate
    from agent_os_execution_service.ckr6_producer_verification import ProducerUnproven, verify_producer
    return {"bridge": bridge, "owner_login": gate.DEFAULT_ALLOWED_ACTOR,
            "owner_id": gate.DEFAULT_ALLOWED_ACTOR_ID, "verify": verify_producer,
            "unproven": ProducerUnproven}


def _request(transport: Any, proof: Mapping[str, Any], rt: Mapping[str, Any]) -> tuple[str, str]:
    """Reread the owner request and bind it to the attestation; return (kind, body)."""
    bridge, repo = rt["bridge"], snap.REPO
    thread, request_id = proof["thread_number"], proof["request_comment_id"]
    record = transport.read_comment(request_id)
    user = record.get("user") if isinstance(record.get("user"), Mapping) else {}
    issue_url = f"https://api.github.com/repos/{repo}/issues/{thread}"
    kind = "pr" if record.get("html_url") == f"https://github.com/{repo}/pull/{thread}#issuecomment-{request_id}" \
        else "issue"
    body = record.get("body")
    if (record.get("id") != request_id or record.get("issue_url") != issue_url
            or record.get("html_url") != (f"https://github.com/{repo}/{'pull' if kind == 'pr' else 'issues'}"
                                          f"/{thread}#issuecomment-{request_id}")
            or user.get("id") != rt["owner_id"] or user.get("login") != rt["owner_login"]
            or record.get("created_at") != proof["request_created_at"]
            or record.get("updated_at") != record.get("created_at")):
        raise Unproven("request-untrusted")
    if (type(body) is not str or not body.startswith(bridge.COMMAND_PREFIX)
            or hashlib.sha256(body.encode("utf-8")).hexdigest() != proof["request_sha256"]):
        raise Unproven("request-not-attested")
    try:
        envelope = bridge.parse_envelope(bridge._command_payload(body[len(bridge.COMMAND_PREFIX):]))
    except (TypeError, ValueError):
        raise Unproven("request-invalid") from None
    if envelope.operation != OPERATION:
        raise Unproven("operation-not-receipted")
    if envelope.repository != repo or envelope.issue_number != thread:
        raise Unproven("request-scope-mismatch")
    return kind, body


def receipt_for_run(run: Mapping[str, Any], *, transport: Any, reader: Any, rt: Mapping[str, Any],
                    now: datetime) -> dict:
    """Return one receipt for a canonical CKR6 run, or raise ``Unproven``."""
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if type(run_id) is not int or type(attempt) is not int or run_id < 1 or attempt < 1:
        raise Unproven("run-identity-invalid")
    try:
        proof = json.loads(transport.download_run_artifact(
            str(run_id), name=f"agent-os-ckr6-proof-{run_id}-{attempt}",
            member="producer-attestation.json", max_bytes=4096))
    except Exception:  # noqa: BLE001 - expired or missing proof is a refusal, never a receipt
        raise Unproven("attestation-unavailable") from None
    if (type(proof) is not dict or proof.get("schema") != "agent-os-ckr6-producer-v2"
            or proof.get("repository") != snap.REPO or proof.get("run_id") != run_id
            or proof.get("run_attempt") != attempt
            or any(type(proof.get(k)) is not int or proof[k] < 1
                   for k in ("thread_number", "request_comment_id", "posted_comment_id"))
            or not snap.TIMESTAMP.fullmatch(str(proof.get("request_created_at")))
            or not snap.DIGEST.fullmatch(str(proof.get("request_sha256")))
            or not snap.DIGEST.fullmatch(str(proof.get("result_sha256")))):
        raise Unproven("attestation-invalid")
    kind, body = _request(transport, proof, rt)
    result = transport.read_comment(proof["posted_comment_id"])
    result_at = result.get("created_at")
    if result.get("id") != proof["posted_comment_id"] or not snap.TIMESTAMP.fullmatch(str(result_at)):
        raise Unproven("result-unavailable")
    try:
        verified = rt["verify"](
            transport, reader, thread=proof["thread_number"], kind=kind,
            request_id=proof["request_comment_id"], request_created=proof["request_created_at"],
            request_body=body, selector_created=result_at,
            expected_run_id=run_id, expected_run_attempt=attempt)
    except rt["unproven"] as exc:
        raise Unproven(str(exc) if snap.REFUSAL_CODE.fullmatch(str(exc)) else "producer-unproven") from None
    if verified != proof["posted_comment_id"]:
        raise Unproven("producer-comment-mismatch")
    try:
        payload = rt["bridge"].parse_ckr6_result_comment(result.get("body"))
    except (TypeError, ValueError):
        raise Unproven("result-invalid") from None
    selected = payload.get("selected_lesson_ids")
    return {
        "evidence_class": snap.live.RUNTIME_VERIFIED, "operation": OPERATION,
        "thread": proof["thread_number"], "thread_kind": kind,
        "request_comment_id": proof["request_comment_id"], "request_created_at": proof["request_created_at"],
        "result_comment_id": proof["posted_comment_id"], "result_created_at": result_at,
        "result_sha256": proof["result_sha256"],
        "producer_run_id": run_id, "producer_run_attempt": attempt,
        "selected_lesson_count": len(selected) if isinstance(selected, list) else 0,
        "lesson_source_read": payload.get("notion_read_performed") is True,
        "verified_at": _stamp(now),
    }


def collect(*, transport: Any, reader: Any, rt: Mapping[str, Any] | None = None,
            now: datetime | None = None, carried: list | None = None) -> dict:
    """Collect receipts from recent completed runs through the canonical producer verifier."""
    now = now or _now()
    out: dict[str, Any] = {"status": "collected", "collected_at": _stamp(now), "refused": {},
                           "receipts": list(carried or [])}
    try:
        rt = rt or _runtime()
        runs = []
        # Most completed runs are comments the workflow skipped. Ask for each
        # provable conclusion so skipped runs cannot fill the bounded page.
        for conclusion in ("success", "failure"):
            response = transport.list_workflow_runs(WORKFLOW_FILE, {
                "event": "issue_comment", "branch": "main", "status": conclusion,
                "created": ">=" + _stamp(now - WINDOW), "per_page": str(MAX_RUNS)})
            page = response.get("workflow_runs") if isinstance(response, Mapping) else None
            if type(page) is not list:
                raise Unproven("runs-unavailable")
            runs.extend(page[:MAX_RUNS])
    except Exception as exc:  # noqa: BLE001 - collection never blocks the snapshot
        out.update(status="unavailable",
                   reason=str(exc) if isinstance(exc, Unproven) else "runs-unavailable")
        return out
    known = {r.get("result_comment_id") for r in out["receipts"] if isinstance(r, Mapping)}
    for run in runs:
        try:
            receipt = receipt_for_run(run, transport=transport, reader=reader, rt=rt, now=now)
        except Unproven as exc:
            out["refused"][str(exc)] = out["refused"].get(str(exc), 0) + 1
            continue
        except Exception:  # noqa: BLE001 - one unreadable run is a refusal, not an outage
            out["refused"]["run-unreadable"] = out["refused"].get("run-unreadable", 0) + 1
            continue
        if receipt["result_comment_id"] not in known:
            known.add(receipt["result_comment_id"])
            out["receipts"].append(receipt)
    return out


def carried_receipts(*, token: str | None, opener: Callable[..., Any] | None = None) -> list:
    """Receipts already sealed into the published main snapshot (digest-checked)."""
    try:
        published = snap.PublishedSnapshot(snap.MAIN_BRANCH, token=token,
                                           **({"opener": opener} if opener else {}))
        value = published.read(snap.RECEIPTS_FILE)
    except Exception:  # noqa: BLE001 - first run, or the main snapshot is unavailable
        return []
    rows = value.get("receipts") if type(value) is dict else None
    return [r for r in rows if snap._receipt_row(r, snap.REPO) == r] if type(rows) is list else []


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    token = env.get("GITHUB_TOKEN") or None
    carried = carried_receipts(token=token)
    try:
        from agent_os_execution_service import ckr6_mutation_gate as gate
        from agent_os_execution_service.ckr6_production.github_transport import (
            GitHubRestTransport, env_token_source)
        from agent_os_execution_service.ckr6_production.http import UrllibHttpClient
        transport = GitHubRestTransport(
            UrllibHttpClient(timeout=15, max_response_bytes=4 * 1024 * 1024),
            repository=snap.REPO, token_source=env_token_source(env))
        reader = gate.PaginatedIssueCommentReader(token_provider=gate._EnvTokenProvider(env))
        result = collect(transport=transport, reader=reader, carried=carried)
    except Exception:  # noqa: BLE001 - runtime not installed or token missing
        result = {"status": "unavailable", "reason": "collector-unavailable",
                  "collected_at": _stamp(_now()), "receipts": carried}
    args.output.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "receipts": len(result["receipts"]),
                      "refused": result.get("refused", {})}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
