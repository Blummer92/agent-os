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
