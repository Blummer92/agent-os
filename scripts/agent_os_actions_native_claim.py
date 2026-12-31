"""GitHub-native one-use execution reservation for the existing CKR6 Actions route.

This is a *reservation*, not a replacement Scheduler or permission to run a
provider. It fences duplicate dispatch across ephemeral Actions runners using
GitHub's create-only Git ref operation. A claim remains fenced if a job crashes
or GitHub's response is lost; no automatic retry or ref deletion is allowed.
"""
from __future__ import annotations

import argparse, hashlib, json, os, re, sys, urllib.error, urllib.request
from typing import Callable

from agent_os_execution_service.ckr6_actions_prewrite import GITHUB_REPOSITORY
from agent_os_execution_service.ckr6_actions_receipt_guard import receipt_is_admitted
from agent_os_execution_service.ckr6_private_github_handoff import (
    read_bounded_regular_file, strict_json_loads,
)

_SHA = re.compile(r"[0-9a-f]{40}\Z", re.ASCII)
_DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_MAX_FILE = 1_048_576


class ReservationBlocked(ValueError):
    """Finite, non-secret refusal."""


class RefAlreadyExists(Exception):
    """GitHub reports a ref collision; do not create a second claim."""


def reservation_ref(event: object, receipt: object) -> str:
    """Bind a persistent one-use ref to the immutable owner task and PR head."""
    if not receipt_is_admitted(receipt, event):
        raise ReservationBlocked("native-claim-ckr6-unverified")
    if type(receipt) is not dict:
        raise ReservationBlocked("native-claim-receipt-invalid")
    digest = receipt.get("task_digest")
    head = receipt.get("head_sha")
    if (type(digest) is not str or not _DIGEST.fullmatch(digest)
            or type(head) is not str or not _SHA.fullmatch(head)):
        raise ReservationBlocked("native-claim-identity-invalid")
    canonical = "\0".join((
        GITHUB_REPOSITORY, str(receipt["linked_issue_number"]),
        str(receipt["pr_number"]), head, digest,
    )).encode("ascii")
    return "refs/heads/agent-os-claims/" + hashlib.sha256(
        b"agent-os-native-claim:v1\0" + canonical
    ).hexdigest()


def reserve_once(
    event: object, receipt: object, *,
    source_sha: object, attempt: object,
    create_ref: Callable[[str, str], object],
    read_ref: Callable[[str], object],
) -> dict[str, object]:
    """Return one exact reservation or a final refusal, never retry a write.

    The ref is a durable *external fence* for the original Scheduler launch.
    Reconstructing and validating that original durable Scheduler claim is a
    distinct prerequisite, not something a Git ref can establish.
    """
    name = reservation_ref(event, receipt)
    if (type(source_sha) is not str or not _SHA.fullmatch(source_sha)
            or type(attempt) is not int or attempt != 1):
        raise ReservationBlocked("native-claim-source-or-attempt-invalid")
    out: dict[str, object] = {
        "schema": "agent-os-native-execution-reservation/v1",
        "ref": name, "status": "blocked",
        "scheduler_claim_verified": False,
        "worker_executed": False, "publication_authorized": False,
        "merge_authorized": False,
    }
    try:
        created = create_ref(name, source_sha)
    except RefAlreadyExists:
        # A collision is a definitive duplicate, not a second grant. An
        # unreadable ref is an uncertain claim, never a reason to retry.
        try:
            prior = read_ref(name)
        except Exception:
            return {**out, "reason": "native-claim-existing-unreadable"}
        return {**out, "reason": (
            "native-claim-already-reserved" if prior == source_sha
            else "native-claim-existing-source-mismatch"
        )}
    except Exception:
        return {**out, "reason": "native-claim-outcome-uncertain"}
    if created != (name, source_sha):
        return {**out, "reason": "native-claim-create-unconfirmed"}
    try:
        observed = read_ref(name)
    except Exception:
        return {**out, "reason": "native-claim-readback-unavailable"}
    if observed != source_sha:
        return {**out, "reason": "native-claim-readback-mismatch"}
    return {**out, "status": "reserved", "reason": "native-claim-reserved"}


class GitHubRefClient:
    """GitHub REST create-only ref port; no UPDATE, DELETE or token logging."""

    def __init__(self, token: str):
        if type(token) is not str or not token:
            raise ReservationBlocked("native-claim-token-missing")
        self._token = token

    def _request(self, method: str, path: str, payload: object = None) -> object:
        data = None if payload is None else json.dumps(
            payload, separators=(",", ":"), sort_keys=True
        ).encode("ascii")
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/{path}",
            data=data,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "agent-os-native-claim",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                if (method == "POST" and response.status != 201
                        or method == "GET" and response.status != 200):
                    raise ReservationBlocked("native-claim-api-response-invalid")
                raw = response.read(8193)
                if not 0 < len(raw) <= 8192:
                    raise ReservationBlocked("native-claim-api-response-invalid")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if method == "POST" and exc.code == 422:
                raise RefAlreadyExists() from None
            raise ReservationBlocked("native-claim-github-api-unavailable") from None

    @staticmethod
    def _ref(result: object) -> tuple[str, str]:
        if type(result) is not dict or type(result.get("object")) is not dict:
            raise ReservationBlocked("native-claim-api-response-invalid")
        return result.get("ref"), result["object"].get("sha")

    def create_ref(self, name: str, sha: str) -> tuple[str, str]:
        return self._ref(self._request("POST", "git/refs", {"ref": name, "sha": sha}))

    def read_ref(self, name: str) -> str:
        if not name.startswith("refs/heads/agent-os-claims/"):
            raise ReservationBlocked("native-claim-ref-invalid")
        result = self._ref(self._request("GET", "git/ref/" + name.removeprefix("refs/")))
        if result[0] != name:
            raise ReservationBlocked("native-claim-readback-mismatch")
        return result[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
    try:
        if (os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY
                or os.getenv("GITHUB_REF") != "refs/heads/main"
                or os.getenv("GITHUB_EVENT_NAME") != "issue_comment"):
            raise ReservationBlocked("native-claim-event-untrusted")
        source = os.environ.get("GITHUB_SHA", "")
        attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "0"))
        event = strict_json_loads(
            read_bounded_regular_file(args.event, max_bytes=_MAX_FILE),
            max_bytes=_MAX_FILE)
        receipt = strict_json_loads(
            read_bounded_regular_file(args.receipt, max_bytes=_MAX_FILE),
            max_bytes=_MAX_FILE)
        client = GitHubRefClient(os.getenv("GITHUB_TOKEN", ""))
        result = reserve_once(
            event, receipt, source_sha=source, attempt=attempt,
            create_ref=client.create_ref, read_ref=client.read_ref,
        )
    except (OSError, ValueError, TypeError, RecursionError):
        result = {"status": "blocked", "reason": "native-claim-input-unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("status") == "reserved" else 1


if __name__ == "__main__":
    sys.exit(main())
