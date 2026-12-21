"""Phase 2 synthetic-only positive, hard-negative, and index fault probes."""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_context_manager import pr_history_index as history


HEAD = "a" * 40
OTHER_HEAD = "b" * 40
MERGE = "c" * 40
REPO = "demo/repo"
PATH = "src/pkg/selector.py"
SYMBOL = "select_coding_knowledge"


def record(number=10, *, path=PATH, symbol=SYMBOL, outcome="merged",
           disposition="fixed", repository=REPO):
    rec = history.HistoricalPrEvidence(
        repository=repository,
        pr_number=number,
        merge_commit_sha=MERGE if outcome == "merged" else None,
        outcome=outcome,
        matched_paths=(path,) if path else (),
        matched_symbols=(symbol,) if symbol else (),
        finding_disposition=disposition,
        canonical_url=f"https://github.com/{repository}/pull/{number}",
        observed_at="2026-12-01T00:00:00Z",
        source_digest="0" * 64,
    )
    return replace(rec, source_digest=history.evidence_digest(rec))


def write(tmp_path, records, *, head=HEAD):
    payload = history.build_synthetic_snapshot(records, task_head_sha=head)
    output = tmp_path / "history.sqlite"
    output.write_bytes(payload)
    return output, hashlib.sha256(payload).hexdigest()


def probe(path, digest, *, head=HEAD, repository=REPO, paths=(PATH,),
          symbols=(SYMBOL,)):
    return history.probe_synthetic_snapshot(
        path, approved_sha256=digest, task_head_sha=head, repository=repository,
        changed_paths=paths, changed_symbols=symbols,
    )


def test_synthetic_positive_matches_exact_path_and_symbol_without_authority(tmp_path):
    path, digest = write(tmp_path, [record()])
    result = probe(path, digest)
    assert result.state == "scored"
    assert result.reason == "unqualified-pr-history-only"
    assert result.snapshot_sha256 == digest
    assert len(result.leads) == 1
    lead = result.leads[0]
    assert lead.pr_number == 10 and lead.matched_paths == (PATH,)
    assert lead.matched_symbols == (SYMBOL,)
    assert lead.finding_disposition == "fixed"
    assert lead.outcome == "merged"
    assert lead.authoritative is False
    assert not hasattr(lead, "selected_lesson_ids")


def test_outcome_classification_never_collapses_fixed_and_dismissed(tmp_path):
    rows = [
        record(10), record(11, disposition="dismissed"),
        record(12, outcome="closed-unmerged", disposition="unresolved"),
        record(13, outcome="reverted", disposition="none"),
    ]
    path, digest = write(tmp_path, rows)
    result = probe(path, digest)
    assert result.state == "scored"
    assert {x.pr_number: (x.outcome, x.finding_disposition) for x in result.leads} == {
        10: ("merged", "fixed"), 11: ("merged", "dismissed"),
        12: ("closed-unmerged", "unresolved"), 13: ("reverted", "none"),
    }
    assert all(x.authoritative is False for x in result.leads)


def test_cross_repo_or_lexically_similar_but_unrelated_path_does_not_match(tmp_path):
    path, digest = write(tmp_path, [
        record(10), record(11, path="src/other/selector.py", symbol="other_function"),
        record(12, repository="other/repository"),
    ])
    assert [x.pr_number for x in probe(path, digest).leads] == [10]
    assert probe(path, digest, paths=("src/different/selector.py",),
                 symbols=("another_function",)).leads == ()


def test_path_only_and_symbol_only_contexts_produce_specific_overlaps(tmp_path):
    path, digest = write(tmp_path, [record()])
    a = probe(path, digest, paths=(PATH,), symbols=())
    b = probe(path, digest, paths=(), symbols=(SYMBOL,))
    assert a.leads[0].matched_paths == (PATH,) and a.leads[0].matched_symbols == ()
    assert b.leads[0].matched_paths == () and b.leads[0].matched_symbols == (SYMBOL,)


def test_input_order_does_not_affect_snapshot_bytes_or_leads(tmp_path):
    a = [record(21), record(10), record(13)]
    b = list(reversed(a))
    blob_a = history.build_synthetic_snapshot(a, task_head_sha=HEAD)
    blob_b = history.build_synthetic_snapshot(b, task_head_sha=HEAD)
    assert blob_a == blob_b
    path, digest = write(tmp_path, a)
    assert [x.pr_number for x in probe(path, digest).leads] == [10, 13, 21]


def test_idempotent_duplicate_allowed_but_conflicting_outcome_refused(tmp_path):
    row = record()
    _, digest = write(tmp_path, [row, row])
    assert len(digest) == 64
    with pytest.raises(ValueError, match="conflicting-pr-identity"):
        history.build_synthetic_snapshot([row, record(disposition="dismissed")],
                                         task_head_sha=HEAD)


@pytest.mark.parametrize("bad_row", [
    record(10),
    replace(record(), pr_number=True),
    replace(record(), repository="../other"),
    replace(record(), canonical_url="https://example.org/not-github"),
    replace(record(), matched_paths=("../escape.py",)),
    replace(record(), matched_paths=("src//invalid.py",)),
    replace(record(), matched_paths=("src/unsafe\\path.py",)),
    replace(record(), matched_symbols=("symbol;DROP",)),
    replace(record(), matched_symbols=(SYMBOL, SYMBOL)),
    replace(record(), source_digest="f" * 64),
    replace(record(), merge_commit_sha=None),
])
def test_invalid_record_never_indexes_untrusted_metadata(bad_row):
    # The first row is valid; the rest require strict rejection.
    if bad_row == record():
        assert history.build_synthetic_snapshot([bad_row], task_head_sha=HEAD)
    else:
        with pytest.raises(ValueError, match="record-invalid|record-outcome-conflict"):
            history.build_synthetic_snapshot([bad_row], task_head_sha=HEAD)


@pytest.mark.parametrize("head", [
    "not-a-sha", "A" * 40, True, "a" * 39, "a" * 41,
])
def test_bad_task_head_is_rejected_before_index_construction(head):
    with pytest.raises(ValueError, match="task-head-invalid"):
        history.build_synthetic_snapshot([record()], task_head_sha=head)


def test_stale_head_is_not_a_clean_no_match(tmp_path):
    path, digest = write(tmp_path, [record()])
    result = probe(path, digest, head=OTHER_HEAD)
    assert result.state == "unscorable"
    assert result.reason == "context-head-mismatch"
    assert result.leads == ()


def test_digest_mismatch_and_partial_snapshot_are_unavailable_not_clean(tmp_path):
    path, digest = write(tmp_path, [record()])
    path.write_bytes(path.read_bytes()[:128])
    mismatch = probe(path, digest)
    assert mismatch.state == "unavailable"
    assert mismatch.reason == "snapshot-sha256-mismatch"
    truncated_digest = hashlib.sha256(path.read_bytes()).hexdigest()
    corrupt = probe(path, truncated_digest)
    assert corrupt.state == "unavailable"
    assert corrupt.leads == ()


def test_symbolic_link_and_directory_are_refused(tmp_path):
    path, digest = write(tmp_path, [record()])
    link = tmp_path / "history-link.sqlite"
    link.symlink_to(path)
    assert probe(link, digest).state == "unavailable"
    assert probe(tmp_path, digest).state == "unavailable"


def test_synthetic_snapshot_rejects_missing_fts5_table(tmp_path):
    original = history.build_synthetic_snapshot([record()], task_head_sha=HEAD)
    con = sqlite3.connect(":memory:")
    try:
        con.deserialize(original)
        con.execute("DROP TABLE history_fts")
        broken = con.serialize()
    finally:
        con.close()
    path = tmp_path / "missing-fts.sqlite"
    path.write_bytes(broken)
    output = probe(path, hashlib.sha256(broken).hexdigest())
    assert output.state == "unavailable"
    assert output.leads == ()


def test_missing_fts5_is_not_reported_as_no_relevant_history(tmp_path, monkeypatch):
    path, digest = write(tmp_path, [record()])
    real_connect = history.sqlite3.connect

    def broken_connect(*args, **kwargs):
        raise sqlite3.OperationalError("no such module: fts5")

    monkeypatch.setattr(history.sqlite3, "connect", broken_connect)
    try:
        result = probe(path, digest)
        assert result.state == "unavailable"
        assert result.reason == "sqlite-fts5-unavailable"
    finally:
        monkeypatch.setattr(history.sqlite3, "connect", real_connect)


@pytest.mark.parametrize("changed_paths,changed_symbols", [
    ((), ()), (("../attack",), ()), ((PATH, PATH), ()),
    ((PATH,), ("bad symbol",)),
])
def test_invalid_or_empty_query_cannot_produce_leads(tmp_path, changed_paths, changed_symbols):
    path, digest = write(tmp_path, [record()])
    result = probe(path, digest, paths=changed_paths, symbols=changed_symbols)
    assert result.state == "unscorable"
    assert result.leads == ()


def test_invalid_pin_does_not_promote_or_escape(tmp_path):
    path, digest = write(tmp_path, [record()])
    for invalid in ("x" * 64, 123, "short"):
        result = probe(path, invalid)
        assert result.leads == ()
        assert result.state in ("unavailable", "unscorable")


def test_max_records_max_leads_and_no_runtime_authority(tmp_path):
    rows = [record(index) for index in range(1, 129)]
    path, digest = write(tmp_path, rows)
    output = probe(path, digest)
    assert output.state == "scored"
    assert len(output.leads) == 10
    assert [x.pr_number for x in output.leads] == list(range(1, 11))
    with pytest.raises(ValueError, match="record-count-invalid"):
        history.build_synthetic_snapshot(rows + [record(129)], task_head_sha=HEAD)


def test_private_prose_has_no_relational_or_fts_field(tmp_path):
    path, _digest = write(tmp_path, [record()])
    raw = path.read_bytes()
    assert b"notion_guidance" not in raw
    assert b"review_body" not in raw
    assert b"prompt" not in raw
    assert b"https://github.com/demo/repo/pull/10" in raw


def test_authority_cannot_be_smuggled_in_through_frozen_fixture():
    row = record()
    object.__setattr__(row, "authoritative", True)
    with pytest.raises(ValueError, match="record-invalid"):
        history.build_synthetic_snapshot([row], task_head_sha=HEAD)


def test_phase2_canonical_record_has_independent_exact_key_and_digest_contract():
    import json
    row = record(19)
    expected = {
        "repository": REPO, "pr_number": 19,
        "merge_commit_sha": MERGE, "outcome": "merged",
        "matched_paths": [PATH], "matched_symbols": [SYMBOL],
        "finding_disposition": "fixed",
        "canonical_url": "https://github.com/demo/repo/pull/19",
        "observed_at": "2026-12-01T00:00:00Z",
    }
    assert history._canonical_record(row) == expected
    independent_json = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    assert history.evidence_digest(row) == hashlib.sha256(independent_json).hexdigest()


@pytest.mark.parametrize("value,valid", [
    ("A", True), ("X" * 192, True), ("X" * 193, False),
    ("/home/path", False), ("./src/file.py", False),
    ("src/./file.py", False), ("src//file.py", False),
    ("src/../file.py", False), ("src/file\\path.py", False),
    ("src/nul\x00file.py", False), ("src/file.py", True),
    ("README.md", True), ("src/name.with-dash.py", True),
    ("src/#unsafe.py", False), (False, False), (None, False),
])
def test_phase2_path_bounds_and_exact_untrusted_byte_refusal(value, valid):
    assert history._path(value) is valid


def test_phase2_links_allow_exactly_eight_unique_valid_tuples():
    good = tuple("a" + str(i) for i in range(8))
    assert history._links(good, history._path)
    assert history._links((), history._path)
    assert not history._links(good + ("a8",), history._path)
    assert not history._links(list(good), history._path)
    assert not history._links(good[:3] + (good[0],), history._path)
    assert not history._links(("ok", "../attack"), history._path)


def test_phase2_normalized_query_terms_are_casefolded_and_stopwords_filtered():
    assert history._terms(("Src/Alpha/TestSelector.py",), ("FooBar", "A_B")) == (
        "a_b", "alpha", "foobar", "testselector",
    )
    assert history._terms(("README.md",), ()) == ("readme",)
    assert history._terms((), ()) == ()


def test_phase2_empty_snapshot_records_refused():
    with pytest.raises(ValueError, match="^record-count-invalid$"):
        history.build_synthetic_snapshot([], task_head_sha=HEAD)


def test_phase2_record_type_and_exact_finite_validation_errors():
    with pytest.raises(ValueError, match="^record-type-invalid$"):
        history._validate(object())
    with pytest.raises(ValueError, match="^record-type-invalid$"):
        history._validate({"repository": REPO})


@pytest.mark.parametrize("changes", [
    {"repository": "../invalid", "canonical_url": "https://github.com/../invalid/pull/10"},
    {"pr_number": 0, "canonical_url": "https://github.com/demo/repo/pull/0"},
    {"pr_number": 10_000_001, "canonical_url": "https://github.com/demo/repo/pull/10000001"},
    {"pr_number": True, "canonical_url": "https://github.com/demo/repo/pull/True"},
    {"outcome": "unknown"},
    {"finding_disposition": "unknown"},
    {"merge_commit_sha": "not-a-sha"},
    {"matched_paths": ("bad?path",)},
    {"matched_paths": ("path", "path")},
    {"matched_symbols": ("bad symbol",)},
    {"matched_symbols": ("name", "name")},
    {"matched_paths": (), "matched_symbols": ()},
    {"observed_at": "2026-12-01T00:00:00+00:00"},
    {"canonical_url": "https://example.org/pull/10"},
    {"merge_commit_sha": None},
    {"outcome": "closed-unmerged", "merge_commit_sha": MERGE},
])
def test_phase2_invalid_fields_fail_even_with_self_consistent_digest(changes):
    row = replace(record(), **changes)
    row = replace(row, source_digest=history.evidence_digest(row))
    with pytest.raises(ValueError, match="record-invalid|record-outcome-conflict"):
        history.build_synthetic_snapshot([row], task_head_sha=HEAD)


def test_phase2_snapshot_read_exact_bytes_and_no_follow_flags(tmp_path, monkeypatch):
    path, _digest = write(tmp_path, [record()])
    original = history.os.open
    calls = []

    def capture(filename, flags):
        calls.append(flags)
        return original(filename, flags)

    monkeypatch.setattr(history.os, "open", capture)
    assert history._regular_bytes(path) == path.read_bytes()
    assert len(calls) == 1
    expected = history.os.O_RDONLY | getattr(history.os, "O_NOFOLLOW", 0)
    assert calls[0] == expected


def test_phase2_nofollow_optional_os_support_does_not_enable_unknown_flags(tmp_path, monkeypatch):
    path, _digest = write(tmp_path, [record()])
    original = history.os.open
    observed = []

    def capture(filename, flags):
        observed.append(flags)
        return original(filename, flags)

    monkeypatch.setattr(history.os, "open", capture)
    monkeypatch.delattr(history.os, "O_NOFOLLOW", raising=False)
    assert history._regular_bytes(path)
    assert observed == [history.os.O_RDONLY]


def test_phase2_specific_snapshot_file_errors_are_truthful(tmp_path):
    path, _digest = write(tmp_path, [record()])
    with pytest.raises(ValueError, match="^snapshot-unavailable$"):
        history._regular_bytes(tmp_path / "not-found")
    with pytest.raises(ValueError, match="^snapshot-not-regular-or-bounded$"):
        history._regular_bytes(tmp_path)
    empty = tmp_path / "empty.sqlite"
    empty.write_bytes(b"")
    with pytest.raises(ValueError, match="^snapshot-not-regular-or-bounded$"):
        history._regular_bytes(empty)
    link = tmp_path / "link.sqlite"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="^snapshot-symlink$"):
        history._regular_bytes(link)


def test_phase2_corrupt_unqualified_history_row_is_unavailable_not_selected(tmp_path):
    path, _digest = write(tmp_path, [record()])
    connection = sqlite3.connect(":memory:")
    try:
        connection.deserialize(path.read_bytes())
        connection.execute("UPDATE history SET finding_disposition='not-a-disposition'")
        connection.commit()
        changed = connection.serialize()
    finally:
        connection.close()
    path.write_bytes(changed)
    result = probe(path, hashlib.sha256(changed).hexdigest())
    assert result.state == "unavailable"
    assert result.reason == "history-row-invalid"
    assert result.leads == ()


def test_phase2_corrupt_schema_is_unavailable_not_clean_no_match(tmp_path):
    path, _digest = write(tmp_path, [record()])
    connection = sqlite3.connect(":memory:")
    try:
        connection.deserialize(path.read_bytes())
        connection.execute("UPDATE meta SET value='bogus-schema' WHERE key='schema'")
        connection.commit()
        changed = connection.serialize()
    finally:
        connection.close()
    path.write_bytes(changed)
    result = probe(path, hashlib.sha256(changed).hexdigest())
    assert result.state == "unavailable"
    assert result.reason == "snapshot-schema-invalid"
    assert result.leads == ()
