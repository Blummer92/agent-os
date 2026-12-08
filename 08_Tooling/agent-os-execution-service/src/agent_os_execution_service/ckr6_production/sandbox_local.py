"""Sandbox-only CKR6 process entrypoint; never publishes GitHub status.

Producer and consumer run separately against a trusted local queue. The local
producer ID is a queue sequence, not a GitHub Actions run. No production gate
can consume these receipts. Run only after installing a reviewed sandbox build.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import pwd
from datetime import datetime, timedelta, timezone

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..host_github_read_transport import HostGitHubReadTransport
from .autonomous_aggregate import AggregateBlocked, _verify_current_binding
from .autonomous_cli import _key, _proposal
from .autonomous_dispatch import DurableHeadDispatcher
from .autonomous_producer import (
    _DOMAIN, _canonical, decode_direct_receipt, produce_direct_head, verify_direct_receipt,
)
from .autonomous_service import Ckr6AutonomyService
from .github_transport import GitHubRestTransport, GitHubTransportError, bind_live_pull_request
from .http import UrllibHttpClient
from .owner_authorization import OwnerAuthorizedIntake, strict_owner_read_json
from .protected_state import ProtectedApprovalState

REPO = "Blummer92/test-ckr"
USER = "ckr6-test-ckr"
STATE = Path("/var/lib/ckr6-test-ckr")
_SANDBOX_DOMAIN = b"agent-os.ckr6.sandbox-local-receipt.v1\0"


def is_sandbox_build() -> bool:
    return GITHUB_REPOSITORY == REPO and _DOMAIN == _SANDBOX_DOMAIN


class SandboxRead(GitHubRestTransport):
    """Reject writes and out-of-scope endpoints before looking up a token."""

    def _call(self, method, path, payload=None, expect=200, *, token=None):
        route = path.partition("?")[0]
        root = f"/repos/{REPO}"
        if (method != "GET" or payload is not None
                or (route != root and not route.startswith(root + "/"))
                or "%" in route or "\\" in route
                or any(part in (".", "..") for part in route.split("/"))):
            raise GitHubTransportError("ckr6-sandbox-request-refused")
        return super()._call(method, path, expect=expect, token=token)


class LocalQualification:
    def __init__(self, *, queue, store, transport, metadata, approval_key, receipt_key, clock):
        if not is_sandbox_build():
            raise AggregateBlocked("ckr6-sandbox-build-required")
        self.queue, self.store, self.transport = queue, store, transport
        self.metadata, self.clock = metadata, clock
        self.approval_key, self.receipt_key = approval_key, receipt_key

    def _proof(self, pr, head, seq, encoded):
        receipt = decode_direct_receipt(encoded)
        p = verify_direct_receipt(receipt, receipt_key=self.receipt_key)
        issued = datetime.fromisoformat(p["issued_at"])
        now = self.clock()
        if (p["repository"] != REPO or p["pr_number"] != pr or p["head_sha"] != head
                or p["producer_run_id"] != str(seq)
                or not now - timedelta(days=1) <= issued <= now + timedelta(minutes=2)):
            raise AggregateBlocked("ckr6-sandbox-receipt-binding-invalid")
        proof = _verify_current_binding(
            p, approval_key=self.approval_key, store=self.store,
            transport=self.transport, clock=self.clock)
        return proof, p["issue_number"]

    def advance(self, pr, *, stage):
        now = self.clock()
        metadata = self.metadata(REPO, pr)
        issue, = metadata.linked_issue_numbers
        self.queue.enqueue_current(transport=self.transport, repository=REPO,
                                   pr_number=pr, issue_number=issue, now=int(now.timestamp()))
        claim = self.queue.claim(repository=REPO, pr_number=pr, now=int(now.timestamp()),
                                 stage=stage, lease_seconds=300)
        if claim is None:
            return {"state": "idle"}
        head = claim.head_sha
        try:
            if stage == "produce":
                receipt = produce_direct_head(
                    store=self.store, transport=self.transport, approval_key=self.approval_key,
                    receipt_key=self.receipt_key, original_metadata=metadata, pr_number=pr,
                    event_head=head, run_id=str(claim.seq), issued_at=now, clock=self.clock)
                data = _canonical({"payload": dict(receipt.payload), "mac": receipt.mac})
                self.queue.produced(claim, data)
                return {"state": "sealed-local-receipt", "head_sha": head}

            proof, _ = self._proof(pr, head, claim.seq, claim.receipt)
            snapshot = self.store.snapshot(REPO, pr)
            if snapshot is None:
                raise AggregateBlocked("ckr6-sandbox-approval-missing")

            def fresh():
                return self._proof(pr, head, claim.seq, claim.receipt)[0] == proof

            def cursor_matches():
                current = self.store.snapshot(REPO, pr)
                return (current is not None and current.record == snapshot.record
                        and current.latest_accepted_head == head)

            self.store._record_verified_head(
                REPO, pr, head, expected_record=snapshot.record,
                compare=self.transport.read_base_comparison, reverify_current=fresh,
                verify_evidence=fresh, commit_fence=lambda: self.queue.cursor_fence(claim))
            if not fresh():
                raise AggregateBlocked("ckr6-sandbox-proof-changed")
            self.queue._complete_verified(claim, verify_evidence=cursor_matches)
            return self.inspect(pr, head)
        except Exception:
            # No external writes. A newer lease/attempt is never overwritten.
            try:
                self.queue.failed(claim, now=int(self.clock().timestamp()), retryable=True)
            except ValueError:
                pass
            raise

    def inspect(self, pr, head):
        target = dict(repository=REPO, pr_number=pr, head_sha=head)
        before = self.queue.read_latest_completed_receipt(**target)
        snapshot = self.store.snapshot(REPO, pr)
        if snapshot is None or snapshot.latest_accepted_head != head:
            raise AggregateBlocked("ckr6-sandbox-cursor-mismatch")
        proof, issue = self._proof(pr, head, before[0], before[2])
        if (self.store.snapshot(REPO, pr) != snapshot
                or self.queue.read_latest_completed_receipt(**target) != before):
            raise AggregateBlocked("ckr6-sandbox-completion-changed")
        bind_live_pull_request(self.transport.read_pull(pr), repository=REPO,
                               pr_number=pr, head_sha=head, issue_number=issue)
        return {"state": "sandbox-verified-no-status", "head_sha": head,
                "receipt_digest": proof.receipt_digest, "result": proof.status,
                "execution_authorized": False, "merge_authorized": False}


def _compose():
    if not is_sandbox_build():
        raise AggregateBlocked("ckr6-sandbox-build-required")
    if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != USER:
        raise AggregateBlocked("ckr6-sandbox-service-account-required")
    clock = lambda: datetime.now(timezone.utc)
    http = UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024)
    token = os.environ.get("CKR6_SANDBOX_READ_TOKEN", "")
    if not token or any(c.isspace() for c in token):
        raise AggregateBlocked("ckr6-sandbox-read-token-missing")
    transport = SandboxRead(http, repository=REPO, token_source=lambda: token)
    no_writer = SandboxRead(http, repository=REPO, token_source=lambda: "")
    a, b = (_key({"path": str(STATE / name)}, "path") for name in ("approval.key", "receipt.key"))
    if a == b:
        raise AggregateBlocked("ckr6-sandbox-keys-not-separated")
    intake = OwnerAuthorizedIntake(
        transport=HostGitHubReadTransport(read_json=strict_owner_read_json(transport.read_json)),
        key=a, clock=clock)
    store = ProtectedApprovalState(STATE / "approvals.db", original_is_active=intake.original_is_active)
    queue = DurableHeadDispatcher(STATE / "heads.db")
    host = Ckr6AutonomyService(transport=transport, status_transport=no_writer,
                               store=store, dispatcher=queue, intake=intake, approval_key=a,
                               receipt_key=b, clock=clock, status_writer_login="disabled")
    return host, LocalQualification(queue=queue, store=store, transport=transport,
                                    metadata=host.assignment, approval_key=a, receipt_key=b, clock=clock)


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("bootstrap")
    sub.add_parser("register").add_argument("proposal")
    for stage in ("produce", "verify-next", "inspect"):
        command = sub.add_parser(stage)
        command.add_argument("pr", type=int)
        if stage == "inspect":
            command.add_argument("head")
    args = parser.parse_args(argv)
    try:
        host, local = _compose()
        if args.action == "bootstrap":
            local.store.bootstrap()
            local.queue.bootstrap()
            result = {"state": "bootstrapped"}
        elif args.action == "register":
            result = {"state": "registered", "head_sha": host.register(_proposal(args.proposal)).head_sha}
        elif args.action == "inspect":
            result = local.inspect(args.pr, args.head)
        else:
            result = local.advance(args.pr, stage="produce" if args.action == "produce" else "publish")
    except Exception as exc:
        reason = str(exc)
        result = {"state": "blocked", "reason": reason if (
            len(reason) <= 144 and reason.startswith("ckr6-") and reason.isascii() and
            all(c.islower() or c.isdigit() or c in "-:" for c in reason)
        ) else "ckr6-sandbox-verification-blocked"}
    print(json.dumps(result, sort_keys=True))
    return int(result["state"] == "blocked")


if __name__ == "__main__":
    raise SystemExit(main())
