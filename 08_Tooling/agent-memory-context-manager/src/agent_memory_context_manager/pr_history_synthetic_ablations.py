"""Offline, synthetic-only C-history ablations for Phase 2.

This is NOT the blinded #4054 A/B/C lesson-selection evaluation.
It measures whether the existing PR-history index yields *unqualified*
path and symbol leads, without invoking CKR2, GitHub, Notion or a worker.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

from .pr_history_index import (
    HistoricalPrEvidence, build_synthetic_snapshot, probe_synthetic_snapshot,
)

ARMS = ("C-paths", "C-symbols", "C-full")
SHUFFLES = tuple(range(10))
_CASE = re.compile(r"SYN-[A-Z0-9][A-Z0-9_-]{0,62}\Z")
_MAX_CASES = 64


@dataclass(frozen=True, slots=True, kw_only=True)
class SyntheticHistoryCase:
    case_id: str
    repository: str
    task_head_sha: str
    changed_paths: tuple[str, ...]
    changed_symbols: tuple[str, ...]
    kind: Literal["positive", "hard-negative", "negative"]
    expected_pr_numbers: tuple[int, ...] = ()


def _validate_case(case: SyntheticHistoryCase, head: str) -> None:
    if (type(case) is not SyntheticHistoryCase
            or type(case.case_id) is not str
            or _CASE.fullmatch(case.case_id) is None
            or case.task_head_sha != head
            or type(case.repository) is not str
            or type(case.changed_paths) is not tuple
            or type(case.changed_symbols) is not tuple
            or not (case.changed_paths or case.changed_symbols)
            or case.kind not in ("positive", "hard-negative", "negative")
            or type(case.expected_pr_numbers) is not tuple
            or len(set(case.expected_pr_numbers)) != len(case.expected_pr_numbers)
            or any(type(n) is not int or n <= 0 for n in case.expected_pr_numbers)
            or (case.kind == "positive") != bool(case.expected_pr_numbers)):
        raise ValueError("synthetic-case-invalid-or-stale")


def _one_arm(
    path: Path, digest: str, head: str, case: SyntheticHistoryCase, arm: str,
) -> dict[str, object]:
    paths = case.changed_paths if arm != "C-symbols" else ()
    symbols = case.changed_symbols if arm != "C-paths" else ()
    if not paths and not symbols:
        return {"state": "unscorable", "reason": "context-empty", "leads": []}
    result = probe_synthetic_snapshot(
        path, approved_sha256=digest, task_head_sha=head,
        repository=case.repository, changed_paths=paths,
        changed_symbols=symbols,
    )
    if result.state != "scored" or result.snapshot_sha256 != digest:
        raise ValueError("history-ablation-probe-not-verified:" + result.reason)
    leads = [
        {"pr_number": lead.pr_number, "outcome": lead.outcome,
         "finding_disposition": lead.finding_disposition,
         "matched_paths": list(lead.matched_paths),
         "matched_symbols": list(lead.matched_symbols),
         "authoritative": False}
        for lead in result.leads
    ]
    return {"state": result.state, "reason": result.reason, "leads": leads}


def evaluate_synthetic_history_ablations(
    records: Sequence[HistoricalPrEvidence],
    cases: Sequence[SyntheticHistoryCase],
    *,
    task_head_sha: str,
) -> dict[str, object]:
    """Ten-shuffle, byte-pinned C-history comparison on disposable inputs.

    All cases refer to one synthetic head. Empty per-arm context is recorded
    as unscorable, never as a clean negative. Historic outcomes remain
    explanatory labels and never confer lesson-selection authority.
    """
    if type(cases) not in (tuple, list) or not 0 < len(cases) <= _MAX_CASES:
        raise ValueError("synthetic-case-count-invalid")
    for case in cases:
        _validate_case(case, task_head_sha)
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("duplicate-synthetic-case")
    snapshot = build_synthetic_snapshot(records, task_head_sha=task_head_sha)
    digest = hashlib.sha256(snapshot).hexdigest()
    reference = None
    with tempfile.TemporaryDirectory(prefix="agent-os-synthetic-history-") as directory:
        path = Path(directory) / "synthetic-history.sqlite"
        path.write_bytes(snapshot)
        for seed in SHUFFLES:
            shuffled = list(records)
            random.Random(seed).shuffle(shuffled)
            if build_synthetic_snapshot(shuffled, task_head_sha=task_head_sha) != snapshot:
                raise ValueError("synthetic-snapshot-order-drift")
            receipt = {
                case.case_id: {
                    arm: _one_arm(path, digest, task_head_sha, case, arm)
                    for arm in ARMS
                }
                for case in sorted(cases, key=lambda item: item.case_id)
            }
            if reference is None:
                reference = receipt
            elif reference != receipt:
                raise ValueError("synthetic-ablation-shuffle-drift")
    assert reference is not None
    measures: dict[str, dict[str, int]] = {}
    for arm in ARMS:
        scorable = [case for case in cases
                    if reference[case.case_id][arm]["state"] == "scored"]
        positive = [case for case in scorable if case.kind == "positive"]
        hits = sum(bool(
            {lead["pr_number"] for lead in reference[case.case_id][arm]["leads"]}
            & set(case.expected_pr_numbers)
        ) for case in positive)
        hard_negative_leads = sum(
            len(reference[case.case_id][arm]["leads"])
            for case in scorable if case.kind == "hard-negative"
        )
        measures[arm] = {
            "scorable_cases": len(scorable),
            "positive_cases": len(positive),
            "synthetic_positive_case_hits": hits,
            "hard_negative_unqualified_leads": hard_negative_leads,
        }
    payload = {
        "contract": "agent-os-synthetic-history-c-ablations/v1",
        "synthetic_only": True,
        "blinded_evaluation": False,
        "qualification_authorized": False,
        "selection_authorized": False,
        "task_head_sha": task_head_sha,
        "snapshot_sha256": digest,
        "shuffle_seeds": list(SHUFFLES),
        "case_results": reference,
        "measures": measures,
    }
    payload["receipt_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return payload
