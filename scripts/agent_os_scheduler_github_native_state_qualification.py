"""Read-only synthetic review for a proposed GitHub-native Scheduler claim store.

This is NOT a Scheduler implementation, a remote GitHub reader, an atomic
claim issuer, or an execution authorization gate. User-supplied observations
can only establish internal fixture consistency, never live provenance.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

SCHEMA = "agent-os.scheduler-github-native-state-qualification/1"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class ClaimObservation:
    repository: str
    assignment_id: str
    pr_head: str
    store_identity: str
    run_id: int
    run_attempt: int
    claim_accepted: bool
    original_claim_digest: str


@dataclass(frozen=True)
class SyntheticTrial:
    """Two supposed runner observations, plus a simulated recovery decision."""
    first: ClaimObservation
    second: ClaimObservation
    restart_preserved_original_claim: bool
    ambiguous_outcome_redispatched: bool


def _well_formed(o: ClaimObservation) -> bool:
    return (
        type(o) is ClaimObservation
        and type(o.repository) is str
        and o.repository == "Blummer92/agent-os"
        and type(o.assignment_id) is str
        and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", o.assignment_id))
        and type(o.pr_head) is str
        and _SHA.fullmatch(o.pr_head) is not None
        and type(o.store_identity) is str
        and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", o.store_identity))
        and type(o.run_id) is int and o.run_id > 0
        and type(o.run_attempt) is int and o.run_attempt > 0
        and type(o.claim_accepted) is bool
        and type(o.original_claim_digest) is str
        and _DIGEST.fullmatch(o.original_claim_digest) is not None
    )


def assess(trial: SyntheticTrial) -> dict[str, object]:
    """Fail closed; even a coherent synthetic trial grants no runtime powers."""
    if type(trial) is not SyntheticTrial:
        raise TypeError("scheduler-native-trial-invalid")
    a, b = trial.first, trial.second
    valid_a, valid_b = _well_formed(a), _well_formed(b)
    valid = valid_a and valid_b
    checks = {
        "well_formed_observations": valid,
        "independent_run_identities": valid and a.run_id != b.run_id,
        "same_assignment": valid and a.assignment_id == b.assignment_id,
        "same_exact_pr_head": valid and a.pr_head == b.pr_head,
        "same_repository": valid and a.repository == b.repository,
        "same_remote_store_identity": valid and a.store_identity == b.store_identity,
        "one_claim_winner": valid and (a.claim_accepted is not b.claim_accepted),
        "same_original_claim_readback": valid and a.original_claim_digest == b.original_claim_digest,
        "restart_preserves_original_claim": trial.restart_preserved_original_claim is True,
        "ambiguous_outcome_not_redispatched": trial.ambiguous_outcome_redispatched is False,
    }
    failed = sorted(name for name, ok in checks.items() if not ok)
    report: dict[str, object] = {
        "schema": SCHEMA,
        "status": "synthetic-consistent" if not failed else "blocked",
        "checks": checks,
        "failed_checks": failed,
        "evidence_origin": "caller-supplied-synthetic-untrusted",
        # Never infer these from caller-supplied records or a CI fixture:
        "independent_live_provenance_verified": False,
        "remote_atomic_claim_verified": False,
        "cross_runner_claim_verified": False,
        "durable_recovery_verified": False,
        "owner_authorization_verified": False,
        "execution_authorized": False,
        "redispatch_authorized": False,
        "production_activated": False,
    }
    raw = json.dumps(report, sort_keys=True, separators=(",", ":")).encode("utf-8")
    report["evidence_sha256"] = hashlib.sha256(raw).hexdigest()
    return report


def main() -> int:
    """Operator-visible status, deliberately non-authorizing and read-only."""
    print(json.dumps({
        "schema": SCHEMA,
        "status": "blocked-until-independent-live-qualification",
        "github_native_state_qualified": False,
        "execution_authorized": False,
        "production_activated": False,
    }, sort_keys=True))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
