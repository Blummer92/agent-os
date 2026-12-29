"""Synthetic-only C-history ablation contract; not a blinded #4054 study."""
from __future__ import annotations

from dataclasses import replace

import pytest

from agent_memory_context_manager import pr_history_index as index
from agent_memory_context_manager import pr_history_synthetic_ablations as ablations

HEAD = "a" * 40
REPO = "demo/repo"
PATH = "src/pkg/selector.py"
SYMBOL = "select_coding_knowledge"


def record(number, paths=(), symbols=(), disposition="fixed"):
    row = index.HistoricalPrEvidence(
        repository=REPO, pr_number=number, merge_commit_sha="c" * 40,
        outcome="merged", matched_paths=paths, matched_symbols=symbols,
        finding_disposition=disposition,
        canonical_url=f"https://github.com/{REPO}/pull/{number}",
        observed_at="2026-12-01T00:00:00Z", source_digest="0" * 64,
    )
    return replace(row, source_digest=index.evidence_digest(row))


def case(name, paths=(), symbols=(), kind="positive", expected=(10,)):
    return ablations.SyntheticHistoryCase(
        case_id=name, repository=REPO, task_head_sha=HEAD,
        changed_paths=paths, changed_symbols=symbols,
        kind=kind, expected_pr_numbers=expected,
    )


def dataset():
    records = (
        record(10, paths=(PATH,)),
        record(11, symbols=(SYMBOL,), disposition="dismissed"),
        record(12, paths=(PATH,), symbols=(SYMBOL,), disposition="unresolved"),
        record(13, paths=("src/other/selector.py",), symbols=("other_function",)),
    )
    cases = (
        case("SYN-PATH", paths=(PATH,), expected=(10, 12)),
        case("SYN-SYMBOL", symbols=(SYMBOL,), expected=(11, 12)),
        case("SYN-HARD", paths=(PATH,), symbols=(SYMBOL,),
             kind="hard-negative", expected=()),
        case("SYN-NEG", paths=("src/unknown/selector.py",),
             symbols=("unrelated_function",), kind="negative", expected=()),
    )
    return records, cases


def test_c_paths_symbols_full_ablate_separately_and_never_select():
    records, cases = dataset()
    report = ablations.evaluate_synthetic_history_ablations(
        records, cases, task_head_sha=HEAD,
    )
    assert report["synthetic_only"] is True
    assert report["blinded_evaluation"] is False
    assert report["qualification_authorized"] is False
    assert report["selection_authorized"] is False
    assert report["shuffle_seeds"] == list(range(10))
    assert len(report["receipt_sha256"]) == 64
    by_case = report["case_results"]
    assert by_case["SYN-PATH"]["C-symbols"]["state"] == "unscorable"
    assert by_case["SYN-SYMBOL"]["C-paths"]["state"] == "unscorable"
    assert {lead["pr_number"] for lead in by_case["SYN-PATH"]["C-paths"]["leads"]} == {10, 12}
    assert {lead["pr_number"] for lead in by_case["SYN-SYMBOL"]["C-symbols"]["leads"]} == {11, 12}
    assert {lead["pr_number"] for lead in by_case["SYN-HARD"]["C-full"]["leads"]} == {10, 11, 12}
    assert by_case["SYN-NEG"]["C-full"]["state"] == "scored"
    assert by_case["SYN-NEG"]["C-full"]["leads"] == []
    assert all(
        lead["authoritative"] is False
        for rows in by_case.values() for arm in rows.values() for lead in arm["leads"]
    )
    assert "selected_lesson_ids" not in str(report)
    assert report["measures"]["C-full"]["synthetic_positive_case_hits"] == 2
    assert report["measures"]["C-full"]["hard_negative_unqualified_leads"] == 3


def test_case_and_record_order_do_not_change_snapshot_or_receipts():
    records, cases = dataset()
    original = ablations.evaluate_synthetic_history_ablations(
        records, cases, task_head_sha=HEAD,
    )
    reversed_order = ablations.evaluate_synthetic_history_ablations(
        tuple(reversed(records)), tuple(reversed(cases)), task_head_sha=HEAD,
    )
    assert original["snapshot_sha256"] == reversed_order["snapshot_sha256"]
    assert original["case_results"] == reversed_order["case_results"]
    assert original["receipt_sha256"] == reversed_order["receipt_sha256"]


@pytest.mark.parametrize("alter", [
    lambda s: replace(s, case_id="not-synthetic"),
    lambda s: replace(s, task_head_sha="b" * 40),
    lambda s: replace(s, expected_pr_numbers=(True,)),
    lambda s: replace(s, kind="positive", expected_pr_numbers=()),
    lambda s: replace(s, kind="hard-negative", expected_pr_numbers=(10,)),
    lambda s: replace(s, changed_paths=["src/pkg/selector.py"]),
])
def test_malformed_or_stale_case_fails_closed(alter):
    records, cases = dataset()
    with pytest.raises(ValueError, match="synthetic-case-invalid-or-stale"):
        ablations.evaluate_synthetic_history_ablations(
            records, [alter(cases[0])], task_head_sha=HEAD,
        )


def test_duplicate_case_identity_is_rejected_before_a_receipt():
    records, cases = dataset()
    with pytest.raises(ValueError, match="duplicate-synthetic-case"):
        ablations.evaluate_synthetic_history_ablations(
            records, [cases[0], cases[0]], task_head_sha=HEAD,
        )


def test_probe_unavailable_does_not_become_no_relevant_history(monkeypatch):
    records, cases = dataset()
    monkeypatch.setattr(
        ablations, "probe_synthetic_snapshot",
        lambda *args, **kwargs: index.HistoryProbe("unavailable", "sqlite-fts5-unavailable"),
    )
    with pytest.raises(ValueError, match="probe-not-verified:sqlite-fts5-unavailable"):
        ablations.evaluate_synthetic_history_ablations(
            records, [cases[0]], task_head_sha=HEAD,
        )


def test_records_require_valid_self_consistency_digest_and_no_text():
    records, cases = dataset()
    with pytest.raises(ValueError, match="record-invalid"):
        ablations.evaluate_synthetic_history_ablations(
            [replace(records[0], source_digest="f" * 64)], [cases[0]],
            task_head_sha=HEAD,
        )
    assert all(not hasattr(record, "review_text") for record in records)


# Survivor-directed specification tests. These test exact public contracts, not
# implementation shortcuts; all original positives, negatives, and assertions stay.
def test_full_ablation_receipt_matches_canonical_digest_and_finite_fields():
    import hashlib
    import json

    records, cases = dataset()
    report = ablations.evaluate_synthetic_history_ablations(
        records, cases, task_head_sha=HEAD,
    )
    assert set(report) == {
        "contract", "synthetic_only", "blinded_evaluation",
        "qualification_authorized", "selection_authorized", "task_head_sha",
        "snapshot_sha256", "shuffle_seeds", "case_results", "measures",
        "receipt_sha256",
    }
    assert report["contract"] == "agent-os-synthetic-history-c-ablations/v1"
    assert report["task_head_sha"] == HEAD
    assert len(report["snapshot_sha256"]) == 64
    assert report["measures"] == {
        "C-paths": {
            "scorable_cases": 3, "positive_cases": 1,
            "synthetic_positive_case_hits": 1,
            "hard_negative_unqualified_leads": 2,
        },
        "C-symbols": {
            "scorable_cases": 3, "positive_cases": 1,
            "synthetic_positive_case_hits": 1,
            "hard_negative_unqualified_leads": 2,
        },
        "C-full": {
            "scorable_cases": 4, "positive_cases": 2,
            "synthetic_positive_case_hits": 2,
            "hard_negative_unqualified_leads": 3,
        },
    }
    unsigned = {key: value for key, value in report.items()
                if key != "receipt_sha256"}
    expected_digest = hashlib.sha256(
        json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert report["receipt_sha256"] == expected_digest


def test_each_arm_preserves_complete_reason_and_public_lead_fields():
    records, cases = dataset()
    result = ablations.evaluate_synthetic_history_ablations(
        records, cases, task_head_sha=HEAD,
    )["case_results"]
    assert result["SYN-PATH"]["C-symbols"] == {
        "state": "unscorable", "reason": "context-empty", "leads": [],
    }
    assert result["SYN-SYMBOL"]["C-paths"] == {
        "state": "unscorable", "reason": "context-empty", "leads": [],
    }
    assert result["SYN-NEG"]["C-full"] == {
        "state": "scored", "reason": "unqualified-pr-history-only",
        "leads": [],
    }
    leads = result["SYN-HARD"]["C-full"]["leads"]
    assert {lead["pr_number"] for lead in leads} == {10, 11, 12}
    assert all(set(lead) == {
        "pr_number", "outcome", "finding_disposition",
        "matched_paths", "matched_symbols", "authoritative",
    } for lead in leads)
    by_id = {lead["pr_number"]: lead for lead in leads}
    assert by_id[10] == {
        "pr_number": 10, "outcome": "merged",
        "finding_disposition": "fixed", "matched_paths": [PATH],
        "matched_symbols": [], "authoritative": False,
    }
    assert by_id[11] == {
        "pr_number": 11, "outcome": "merged",
        "finding_disposition": "dismissed", "matched_paths": [],
        "matched_symbols": [SYMBOL], "authoritative": False,
    }
    assert by_id[12] == {
        "pr_number": 12, "outcome": "merged",
        "finding_disposition": "unresolved", "matched_paths": [PATH],
        "matched_symbols": [SYMBOL], "authoritative": False,
    }
    for arms in result.values():
        for arm in arms.values():
            assert set(arm) == {"state", "reason", "leads"}
            assert arm["reason"] in {"context-empty", "unqualified-pr-history-only"}


@pytest.mark.parametrize("state,snapshot_digest", [
    ("unavailable", "d" * 64),
    ("scored", "b" * 64),
    ("unscorable", "d" * 64),
])
def test_arm_requires_both_scored_state_and_exact_pinned_digest(
        monkeypatch, state, snapshot_digest):
    monkeypatch.setattr(
        ablations, "probe_synthetic_snapshot",
        lambda *args, **kwargs: index.HistoryProbe(
            state, "fake-probe", (), snapshot_digest
        ),
    )
    sample = case("SYN-ARM", paths=(PATH,))
    with pytest.raises(ValueError) as exc:
        ablations._one_arm(
            __import__("pathlib").Path("/does-not-need-to-exist"),
            "d" * 64, HEAD, sample, "C-paths",
        )
    assert str(exc.value) == "history-ablation-probe-not-verified:fake-probe"


@pytest.mark.parametrize("alter", [
    lambda s: replace(s, changed_paths=(), changed_symbols=()),
    lambda s: replace(s, changed_symbols=[SYMBOL]),
    lambda s: replace(s, kind="not-a-kind"),
    lambda s: replace(s, expected_pr_numbers=[10]),
    lambda s: replace(s, expected_pr_numbers=(0,)),
    lambda s: replace(s, expected_pr_numbers=(10, 10)),
])
def test_validator_rejects_independent_malformed_fields_with_exact_error(alter):
    value = alter(case("SYN-VALID", paths=(PATH,), symbols=(SYMBOL,)))
    with pytest.raises(ValueError) as exc:
        ablations._validate_case(value, HEAD)
    assert str(exc.value) == "synthetic-case-invalid-or-stale"


def test_validator_rejects_structurally_similar_non_dataclass():
    from types import SimpleNamespace

    sample = case("SYN-VALID", paths=(PATH,))
    lookalike = SimpleNamespace(**{
        "case_id": sample.case_id,
        "repository": sample.repository,
        "task_head_sha": sample.task_head_sha,
        "changed_paths": sample.changed_paths,
        "changed_symbols": sample.changed_symbols,
        "kind": sample.kind,
        "expected_pr_numbers": sample.expected_pr_numbers,
    })
    with pytest.raises(ValueError) as exc:
        ablations._validate_case(lookalike, HEAD)
    assert str(exc.value) == "synthetic-case-invalid-or-stale"


def test_valid_expected_pr_number_one_is_not_rejected():
    ablations._validate_case(
        case("SYN-LOWER", paths=(PATH,), expected=(1,)),
        HEAD,
    )


@pytest.mark.parametrize("bad_cases", [None, {}, "not-a-sequence", (), []])
def test_ablation_rejects_invalid_or_empty_case_collection(bad_cases):
    records, _ = dataset()
    with pytest.raises(ValueError) as exc:
        ablations.evaluate_synthetic_history_ablations(
            records, bad_cases, task_head_sha=HEAD,
        )
    assert str(exc.value) == "synthetic-case-count-invalid"


def test_ablation_accepts_exact_maximum_and_rejects_one_over(monkeypatch):
    records, original = dataset()
    candidate = original[0]
    cases = [
        replace(candidate, case_id=f"SYN-BOUND-{number}")
        for number in range(65)
    ]
    monkeypatch.setattr(
        ablations, "_one_arm", lambda *args: {
            "state": "scored", "reason": "unqualified-pr-history-only",
            "leads": [],
        },
    )
    with pytest.raises(ValueError) as exc:
        ablations.evaluate_synthetic_history_ablations(
            records, cases, task_head_sha=HEAD,
        )
    assert str(exc.value) == "synthetic-case-count-invalid"
    output = ablations.evaluate_synthetic_history_ablations(
        records, cases[:64], task_head_sha=HEAD,
    )
    assert len(output["case_results"]) == 64
    assert output["measures"]["C-full"]["positive_cases"] == 64


def test_duplicate_case_error_is_exact():
    records, cases = dataset()
    with pytest.raises(ValueError) as exc:
        ablations.evaluate_synthetic_history_ablations(
            records, (cases[0], cases[0]), task_head_sha=HEAD,
        )
    assert str(exc.value) == "duplicate-synthetic-case"


def test_positive_hit_requires_intersection_with_actual_leads():
    records, _ = dataset()
    miss = case(
        "SYN-NOT-A-HIT", paths=(PATH,), expected=(9999,),
    )
    result = ablations.evaluate_synthetic_history_ablations(
        records, (miss,), task_head_sha=HEAD,
    )
    metrics = result["measures"]["C-full"]
    assert metrics == {
        "scorable_cases": 1, "positive_cases": 1,
        "synthetic_positive_case_hits": 0,
        "hard_negative_unqualified_leads": 0,
    }
    assert {row["pr_number"] for row
            in result["case_results"]["SYN-NOT-A-HIT"]["C-full"]["leads"]} == {
        10, 12,
    }


def test_shuffles_and_disposable_snapshot_paths_are_exact(monkeypatch):
    import random
    import tempfile
    from pathlib import Path

    actual_random = random.Random
    actual_temporary = tempfile.TemporaryDirectory
    actual_write = Path.write_bytes
    seen_seeds, seen_prefixes, seen_files = [], [], []

    class Seeded:
        def __init__(self, seed):
            seen_seeds.append(seed)
            self.generator = actual_random(seed)

        def shuffle(self, rows):
            self.generator.shuffle(rows)

    def temporary_directory(*args, **kwargs):
        seen_prefixes.append(kwargs.get("prefix"))
        return actual_temporary(*args, **kwargs)

    def write_snapshot(self, content):
        seen_files.append(self.name)
        return actual_write(self, content)

    monkeypatch.setattr(ablations.random, "Random", Seeded)
    monkeypatch.setattr(ablations.tempfile, "TemporaryDirectory",
                        temporary_directory)
    monkeypatch.setattr(ablations.Path, "write_bytes", write_snapshot)
    records, cases = dataset()
    report = ablations.evaluate_synthetic_history_ablations(
        records, cases[:1], task_head_sha=HEAD,
    )
    assert report["shuffle_seeds"] == list(range(10))
    assert seen_seeds == list(range(10))
    assert seen_prefixes == ["agent-os-synthetic-history-"]
    assert seen_files == ["synthetic-history.sqlite"]


def test_snapshot_order_drift_is_rejected_with_exact_reason(monkeypatch):
    records, cases = dataset()
    original = ablations.build_synthetic_snapshot
    calls = []

    def changed_order(rows, *, task_head_sha):
        result = original(rows, task_head_sha=task_head_sha)
        calls.append(1)
        return result if len(calls) == 1 else b"mismatched-bytes"

    monkeypatch.setattr(ablations, "build_synthetic_snapshot", changed_order)
    with pytest.raises(ValueError) as exc:
        ablations.evaluate_synthetic_history_ablations(
            records, (cases[0],), task_head_sha=HEAD,
        )
    assert str(exc.value) == "synthetic-snapshot-order-drift"


def test_repeated_ablation_receipt_drift_is_rejected_with_exact_reason(monkeypatch):
    records, cases = dataset()
    calls = []

    def changed_arm(*args):
        calls.append(1)
        return {
            "state": "scored",
            "reason": "unqualified-pr-history-only"
                      if len(calls) <= 3 else "different-receipt",
            "leads": [],
        }

    monkeypatch.setattr(ablations, "_one_arm", changed_arm)
    with pytest.raises(ValueError) as exc:
        ablations.evaluate_synthetic_history_ablations(
            records, (cases[0],), task_head_sha=HEAD,
        )
    assert str(exc.value) == "synthetic-ablation-shuffle-drift"
