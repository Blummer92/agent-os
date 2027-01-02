"""Phase 2 synthetic-only positive, hard-negative, and index fault probes."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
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
    expected = (history.os.O_RDONLY | getattr(history.os, "O_NOFOLLOW", 0)
                | getattr(history.os, "O_NONBLOCK", 0))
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
    assert observed == [history.os.O_RDONLY
                        | getattr(history.os, "O_NONBLOCK", 0)]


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


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO requires POSIX")
def test_phase2_fifo_snapshot_is_rejected_without_hanging(tmp_path):
    # Regression (#4551): opening a FIFO O_RDONLY blocks until a writer
    # appears, so the fstat regular-file check was never reached. Run the
    # public probe in a subprocess so the pre-fix code fails by timeout
    # instead of hanging the test runner.
    fifo = tmp_path / "history.sqlite"
    os.mkfifo(fifo)
    src = Path(history.__file__).resolve().parents[1]
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from agent_memory_context_manager import pr_history_index as history\n"
        "result = history.probe_synthetic_snapshot(\n"
        "    Path(sys.argv[1]), approved_sha256='0' * 64,\n"
        "    task_head_sha='a' * 40, repository='demo/repo',\n"
        "    changed_paths=('src/pkg/selector.py',))\n"
        "print(result.state, result.reason)\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(fifo)],
        capture_output=True, text=True, timeout=10,
        env={**os.environ, "PYTHONPATH": str(src),
             "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "unavailable snapshot-rejected"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO requires POSIX")
def test_phase2_symlink_to_fifo_is_rejected_as_symlink(tmp_path):
    fifo = tmp_path / "history.sqlite"
    os.mkfifo(fifo)
    link = tmp_path / "link.sqlite"
    link.symlink_to(fifo)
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


def test_phase2_sql_schema_and_insert_trace_are_canonical_and_complete(monkeypatch):
    """Freeze statement text because snapshot schema identity is a replay receipt.

    Valid SQLite case-folding is *not* semantic failure; canonical spelling
    matters here solely to make serialized snapshots and provenance reproducible.
    """
    real_connect = sqlite3.connect
    statements = []
    inserts = []

    class Spy:
        def __init__(self, inner):
            self.inner = inner

        def execute(self, sql, parameters=()):
            statements.append(sql)
            if sql.startswith("INSERT INTO history VALUES"):
                inserts.append(tuple(parameters))
            return self.inner.execute(sql, parameters)

        def executemany(self, sql, rows):
            statements.append(sql)
            return self.inner.executemany(sql, tuple(rows))

        def __getattr__(self, name):
            return getattr(self.inner, name)

    def connect(database, *args, **kwargs):
        assert database == ":memory:", "SQLite must remain ephemeral"
        return Spy(real_connect(database, *args, **kwargs))

    monkeypatch.setattr(history.sqlite3, "connect", connect)
    snapshot = history.build_synthetic_snapshot(
        [record(12), record(10)], task_head_sha=HEAD,
    )
    assert snapshot[:16] == b"SQLite format 3\x00"
    # Verify all schema and insert statements, not only final query results.
    expected = [
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "INSERT INTO meta VALUES ('schema', ?)",
        "INSERT INTO meta VALUES ('task_head_sha', ?)",
        "CREATE TABLE history (",
        "CREATE TABLE paths (history_id INTEGER NOT NULL, path TEXT NOT NULL, UNIQUE(history_id, path))",
        "CREATE TABLE symbols (history_id INTEGER NOT NULL, symbol TEXT NOT NULL, UNIQUE(history_id, symbol))",
        "CREATE INDEX paths_by_name ON paths(path)",
        "CREATE INDEX symbols_by_name ON symbols(symbol)",
        "CREATE VIRTUAL TABLE history_fts USING fts5(path_terms, symbol_terms, tokenize='unicode61')",
        "INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, ?)",
        "INSERT INTO paths VALUES (?, ?)",
        "INSERT INTO symbols VALUES (?, ?)",
        "INSERT INTO history_fts(rowid, path_terms, symbol_terms) VALUES (?, ?, ?)",
    ]
    assert len(statements) == len(expected) - 4 + 4 * 2
    assert [q if not q.startswith("CREATE TABLE history (") else "CREATE TABLE history ("
            for q in statements[:9]] == expected[:9]
    assert statements[9:] == expected[9:] * 2
    assert [x[0] for x in inserts] == [1, 2]
    assert [x[2] for x in inserts] == [10, 12]


def test_phase2_indexed_fts_text_uses_exact_whitespace_not_extra_tokens(tmp_path):
    a = record(10, path="src/app/alpha.py", symbol="alpha_function")
    b = replace(a, matched_paths=("src/app/alpha.py", "src/app/beta.py"),
                matched_symbols=("alpha_function", "beta_function"))
    b = replace(b, source_digest=history.evidence_digest(b))
    payload = history.build_synthetic_snapshot([b], task_head_sha=HEAD)
    con = sqlite3.connect(":memory:")
    try:
        con.deserialize(payload)
        assert con.execute("SELECT id FROM history").fetchall() == [(1,)]
        assert con.execute("SELECT path_terms, symbol_terms FROM history_fts").fetchone() == (
            "src/app/alpha.py src/app/beta.py",
            "alpha_function beta_function",
        )
        assert con.execute("SELECT path FROM paths ORDER BY path").fetchall() == [
            ("src/app/alpha.py",), ("src/app/beta.py",),
        ]
        assert con.execute("SELECT symbol FROM symbols ORDER BY symbol").fetchall() == [
            ("alpha_function",), ("beta_function",),
        ]
    finally:
        con.close()


def test_phase2_serialized_snapshot_limit_accepts_equal_rejects_over(monkeypatch):
    rows = [record()]
    payload = history.build_synthetic_snapshot(rows, task_head_sha=HEAD)
    monkeypatch.setattr(history, "_MAX_BYTES", len(payload))
    assert history.build_synthetic_snapshot(rows, task_head_sha=HEAD) == payload
    monkeypatch.setattr(history, "_MAX_BYTES", len(payload) - 1)
    with pytest.raises(ValueError, match="^snapshot-too-large$"):
        history.build_synthetic_snapshot(rows, task_head_sha=HEAD)


def test_phase2_missing_sqlite_serialization_is_refused_with_exact_reason(monkeypatch):
    real_connect = sqlite3.connect

    class NoSerialize:
        def __init__(self, con):
            self.con = con

        def __getattr__(self, name):
            if name == "serialize":
                raise AttributeError(name)
            return getattr(self.con, name)

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *args, **kw: NoSerialize(real_connect(*args, **kw)))
    with pytest.raises(ValueError, match="^sqlite-serialization-unavailable$"):
        history.build_synthetic_snapshot([record()], task_head_sha=HEAD)


def test_phase2_conflicting_duplicate_identity_has_stable_reason():
    with pytest.raises(ValueError, match="^conflicting-pr-identity$"):
        history.build_synthetic_snapshot(
            [record(), record(disposition="dismissed")], task_head_sha=HEAD,
        )


def test_phase2_index_rows_start_at_one_and_retain_stable_order():
    rows = [record(30), record(10), record(20)]
    payload = history.build_synthetic_snapshot(rows, task_head_sha=HEAD)
    con = sqlite3.connect(":memory:")
    try:
        con.deserialize(payload)
        assert con.execute("SELECT id, pr_number FROM history ORDER BY id").fetchall() == [
            (1, 10), (2, 20), (3, 30),
        ]
        assert con.execute("SELECT rowid FROM history_fts ORDER BY rowid").fetchall() == [
            (1,), (2,), (3,),
        ]
    finally:
        con.close()


def test_phase2_validation_separates_lone_path_or_symbol_from_empty():
    path_only = record(path=PATH, symbol="")
    symbol_only = record(path="", symbol=SYMBOL)
    history._validate(path_only)
    history._validate(symbol_only)
    for row in (path_only, symbol_only):
        assert history.build_synthetic_snapshot([row], task_head_sha=HEAD)


@pytest.mark.parametrize("bad", [None, 4, True, [], {}])
def test_phase2_non_string_digest_fails_as_invalid_record_not_unhandled_type(bad):
    row = replace(record(), source_digest=bad)
    with pytest.raises(ValueError, match="^record-invalid$"):
        history._validate(row)


def test_phase2_number_upper_bound_and_exact_rejection_reasons():
    edge = record(10_000_000)
    history._validate(edge)
    wrong = replace(edge, pr_number=10_000_001,
                    canonical_url="https://github.com/demo/repo/pull/10000001")
    wrong = replace(wrong, source_digest=history.evidence_digest(wrong))
    with pytest.raises(ValueError, match="^record-invalid$"):
        history._validate(wrong)
    bad_outcome = replace(record(), outcome="closed-unmerged")
    bad_outcome = replace(bad_outcome, source_digest=history.evidence_digest(bad_outcome))
    with pytest.raises(ValueError, match="^record-outcome-conflict$"):
        history._validate(bad_outcome)
    with pytest.raises(ValueError, match="^task-head-invalid$"):
        history._validate_head("badsignature")


def test_phase2_regular_byte_reader_checks_exact_small_file_bounds(tmp_path, monkeypatch):
    target = tmp_path / "one-byte.bin"
    target.write_bytes(b"Z")
    monkeypatch.setattr(history, "_MAX_BYTES", 1)
    assert history._regular_bytes(target) == b"Z"
    target.write_bytes(b"")
    with pytest.raises(ValueError, match="^snapshot-not-regular-or-bounded$"):
        history._regular_bytes(target)
    target.write_bytes(b"ZZ")
    with pytest.raises(ValueError, match="^snapshot-not-regular-or-bounded$"):
        history._regular_bytes(target)


@pytest.mark.parametrize("read_data,expected_reason", [
    (b"", "snapshot-size-invalid"),
    (b"ABCDE", "snapshot-size-invalid"),
    (b"ABC", None),
])
def test_phase2_file_growth_race_is_bounded_at_the_fd_read(tmp_path, monkeypatch,
                                                            read_data, expected_reason):
    path = tmp_path / "race.bin"
    path.write_bytes(b"ABC")
    monkeypatch.setattr(history, "_MAX_BYTES", 3)
    real_fdopen = history.os.fdopen
    calls = []

    class ReadSpy:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def read(self, length):
            calls.append(length)
            return read_data

    monkeypatch.setattr(
        history.os, "fdopen",
        lambda fd, mode: ReadSpy(real_fdopen(fd, mode)),
    )
    if expected_reason:
        with pytest.raises(ValueError, match="^" + expected_reason + "$"):
            history._regular_bytes(path)
    else:
        assert history._regular_bytes(path) == b"ABC"
    assert calls == [4], "must read at most the approved bound plus one"


def test_phase2_probe_invalid_requests_have_closed_reason_codes(tmp_path):
    path, digest = write(tmp_path, [record()])
    cases = [
        dict(repository="../other"), dict(repository=34),
        dict(paths=("../invalid",), symbols=()),
        dict(paths=(), symbols=("bad name",)),
        dict(paths=(PATH, PATH), symbols=()),
    ]
    for inputs in cases:
        result = probe(path, digest, **inputs)
        assert (result.state, result.reason, result.leads) == (
            "unscorable", "request-invalid", (),
        )
    assert probe(path, digest, paths=(), symbols=()).reason == "context-empty"
    assert probe(path, digest, head=OTHER_HEAD).reason == "context-head-mismatch"


def test_phase2_query_64_terms_is_allowed_but_65_refused(tmp_path):
    path, digest = write(tmp_path, [record()])
    def paths_for(n):
        terms = [f"q{index:03d}" for index in range(n)]
        return tuple("/".join(terms[i:i + 20])
                     for i in range(0, len(terms), 20))
    allowed = probe(path, digest, paths=paths_for(64), symbols=())
    assert allowed.state == "scored"
    too_many = probe(path, digest, paths=paths_for(65), symbols=())
    assert (too_many.state, too_many.reason, too_many.leads) == (
        "unscorable", "search-hints-absent-or-oversized", (),
    )


def test_phase2_probe_sqlite_statement_and_database_name_are_exact(monkeypatch,
                                                                    tmp_path):
    path, digest = write(tmp_path, [record()])
    real_connect = sqlite3.connect
    seen = []

    class Spy:
        def __init__(self, con):
            self.con = con

        def execute(self, sql, params=()):
            seen.append(sql)
            return self.con.execute(sql, params)

        def __getattr__(self, key):
            return getattr(self.con, key)

    def connect(filename, *args, **kwargs):
        assert filename == ":memory:", "no file-backed SQLite allowed"
        return Spy(real_connect(filename, *args, **kwargs))

    monkeypatch.setattr(history.sqlite3, "connect", connect)
    result = probe(path, digest)
    assert result.state == "scored"
    assert seen[0] == "PRAGMA integrity_check"
    assert seen[1] == "SELECT key, value FROM meta"
    assert seen[2:6] == [
        "SELECT COUNT(*) FROM history",
        "SELECT COUNT(*) FROM paths",
        "SELECT COUNT(*) FROM symbols",
        "SELECT COUNT(*) FROM history_fts",
    ]
    assert seen[-2:] == [
        "SELECT path FROM paths WHERE history_id = ?",
        "SELECT symbol FROM symbols WHERE history_id = ?",
    ]


def test_phase2_probe_rejects_missing_deserializer(monkeypatch, tmp_path):
    path, digest = write(tmp_path, [record()])
    real_connect = sqlite3.connect
    class WithoutDeserializer:
        def __init__(self, con):
            self.con = con

        def __getattr__(self, name):
            if name == "deserialize":
                raise AttributeError(name)
            return getattr(self.con, name)

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *args, **kw: WithoutDeserializer(real_connect(*args, **kw)))
    result = probe(path, digest)
    assert (result.state, result.reason) == (
        "unavailable", "sqlite-deserialization-unavailable",
    )


def test_phase2_integrity_check_failure_blocks_all_results(monkeypatch, tmp_path):
    path, digest = write(tmp_path, [record()])
    real_connect = sqlite3.connect
    class Cursor:
        def fetchone(self):
            return ("not ok",)
    class Spy:
        def __init__(self, con):
            self.con = con

        def execute(self, sql, *args):
            if sql == "PRAGMA integrity_check":
                return Cursor()
            return self.con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.con, name)

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *args, **kw: Spy(real_connect(*args, **kw)))
    result = probe(path, digest)
    assert (result.state, result.reason, result.leads) == (
        "unavailable", "history-index-corrupt", (),
    )


@pytest.mark.parametrize("value,reason", [
    ("no such module: fts5", "sqlite-fts5-unavailable"),
    ("malformed database schema", "history-index-corrupt"),
])
def test_phase2_sqlite_error_codes_are_distinct(monkeypatch, tmp_path, value, reason):
    path, digest = write(tmp_path, [record()])
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError(value)

    monkeypatch.setattr(history.sqlite3, "connect", fail)
    result = probe(path, digest)
    assert (result.state, result.reason, result.leads) == ("unavailable", reason, ())


@pytest.mark.parametrize("column,value", [
    ("canonical_url", "https://github.com/forged/repo/pull/10"),
    ("source_digest", "not-a-hash"),
    ("finding_disposition", "forged"),
    ("outcome", "pending"),
])
def test_phase2_corrupt_result_row_is_not_proposed_as_history_lead(tmp_path,
                                                                   column, value):
    path, _digest = write(tmp_path, [record()])
    con = sqlite3.connect(":memory:")
    try:
        con.deserialize(path.read_bytes())
        assert column in ("canonical_url", "source_digest",
                          "finding_disposition", "outcome")
        con.execute("UPDATE history SET " + column + " = ?", (value,))
        con.commit()
        payload = con.serialize()
    finally:
        con.close()
    path.write_bytes(payload)
    result = probe(path, hashlib.sha256(payload).hexdigest())
    assert (result.state, result.reason, result.leads) == (
        "unavailable", "history-row-invalid", (),
    )


def test_phase2_skip_unqualified_first_hit_and_continue_to_valid_history(tmp_path):
    historical = [
        record(10, path="src/other/selector.py", symbol="other_function"),
        record(20, path=PATH, symbol=SYMBOL),
    ]
    path, digest = write(tmp_path, historical)
    result = probe(path, digest)
    assert result.state == "scored"
    assert [item.pr_number for item in result.leads] == [20]
    assert result.leads[0].matched_paths == (PATH,)
    assert result.leads[0].matched_symbols == (SYMBOL,)


def test_phase2_duplicate_conflict_reason_is_exact_not_substring():
    with pytest.raises(ValueError, match="^conflicting-pr-identity$"):
        history.build_synthetic_snapshot(
            [record(10), record(10, disposition="dismissed")], task_head_sha=HEAD,
        )


def test_phase2_snapshot_ids_and_lexical_corpus_are_exact(tmp_path):
    rows = [record(27, path="src/alpha.py", symbol="alpha_function"),
            record(12, path=PATH, symbol=SYMBOL)]
    path, digest = write(tmp_path, rows)
    con = sqlite3.connect(":memory:")
    try:
        con.deserialize(path.read_bytes())
        assert con.execute("SELECT id, pr_number FROM history ORDER BY id").fetchall() == [
            (1, 12), (2, 27),
        ]
        assert con.execute(
            "SELECT rowid, path_terms, symbol_terms FROM history_fts ORDER BY rowid"
        ).fetchall() == [(1, PATH, SYMBOL), (2, "src/alpha.py", "alpha_function")]
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        con.close()
    assert probe(path, digest).state == "scored"


def test_phase2_snapshot_sql_transcript_is_deterministically_canonical(monkeypatch):
    """SQL spelling is part of this reproducible synthetic evidence recipe."""
    original = history.sqlite3.connect
    transcript = []

    def logged(*args, **kwargs):
        con = original(*args, **kwargs)
        con.set_trace_callback(transcript.append)
        return con

    monkeypatch.setattr(history.sqlite3, "connect", logged)
    history.build_synthetic_snapshot([record()], task_head_sha=HEAD)
    required = [
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "INSERT INTO meta VALUES ('schema', ",
        "INSERT INTO meta VALUES ('task_head_sha', ",
        "CREATE TABLE paths (history_id INTEGER NOT NULL, path TEXT NOT NULL, UNIQUE(history_id, path))",
        "CREATE TABLE symbols (history_id INTEGER NOT NULL, symbol TEXT NOT NULL, UNIQUE(history_id, symbol))",
        "CREATE INDEX paths_by_name ON paths(path)",
        "CREATE INDEX symbols_by_name ON symbols(symbol)",
        "CREATE VIRTUAL TABLE history_fts USING fts5(path_terms, symbol_terms, tokenize='unicode61')",
        "INSERT INTO history VALUES (",
        "INSERT INTO paths VALUES (",
        "INSERT INTO symbols VALUES (",
        "INSERT INTO history_fts(rowid, path_terms, symbol_terms) VALUES (",
    ]
    for prefix in required:
        assert any(sql.startswith(prefix) for sql in transcript), prefix


def test_phase2_snapshot_size_contract_accepts_exact_max_and_refuses_over(monkeypatch):
    records = [record()]
    payload = history.build_synthetic_snapshot(records, task_head_sha=HEAD)
    monkeypatch.setattr(history, "_MAX_BYTES", len(payload))
    assert history.build_synthetic_snapshot(records, task_head_sha=HEAD) == payload
    monkeypatch.setattr(history, "_MAX_BYTES", len(payload) - 1)
    with pytest.raises(ValueError, match="^snapshot-too-large$"):
        history.build_synthetic_snapshot(records, task_head_sha=HEAD)


def test_phase2_serializer_unavailable_has_exact_fail_closed_reason(monkeypatch):
    original = history.sqlite3.connect

    class WithoutSerialize:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            if name == "serialize":
                raise AttributeError(name)
            return getattr(self.connection, name)

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *a, **k: WithoutSerialize(original(*a, **k)))
    with pytest.raises(ValueError, match="^sqlite-serialization-unavailable$"):
        history.build_synthetic_snapshot([record()], task_head_sha=HEAD)


def test_phase2_file_read_accepts_single_byte_and_exact_stat_budget(tmp_path, monkeypatch):
    short = tmp_path / "one-byte"
    short.write_bytes(b"x")
    assert history._regular_bytes(short) == b"x"
    path, _digest = write(tmp_path, [record()])
    monkeypatch.setattr(history, "_MAX_BYTES", path.stat().st_size)
    assert history._regular_bytes(path) == path.read_bytes()


def test_phase2_file_read_uses_finite_stat_bound_not_unlimited_read(tmp_path, monkeypatch):
    path, _digest = write(tmp_path, [record()])
    original_fdopen = history.os.fdopen
    read_sizes = []

    class Recorded:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def read(self, amount):
            read_sizes.append(amount)
            return self.stream.read(amount)

    monkeypatch.setattr(history.os, "fdopen",
                        lambda fd, mode: Recorded(original_fdopen(fd, mode)))
    assert history._regular_bytes(path) == path.read_bytes()
    assert read_sizes == [history._MAX_BYTES + 1]


def test_phase2_file_read_rejects_bad_poststat_read_lengths(tmp_path, monkeypatch):
    path, _digest = write(tmp_path, [record()])
    original_fdopen = history.os.fdopen

    class CorruptRead:
        def __init__(self, stream, content):
            self.stream = stream
            self.content = content

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def read(self, amount):
            return self.content

    for content in (b"", b"x" * (history._MAX_BYTES + 1)):
        monkeypatch.setattr(history.os, "fdopen",
                            lambda fd, mode: CorruptRead(original_fdopen(fd, mode), content))
        with pytest.raises(ValueError, match="^snapshot-size-invalid$"):
            history._regular_bytes(path)


def test_phase2_exact_request_invalid_and_empty_reasons(tmp_path):
    path, digest = write(tmp_path, [record()])
    for invalid in (True, 42, "../bad"):
        result = probe(path, digest, repository=invalid)
        assert result.state == "unscorable"
        assert result.reason == "request-invalid"
        assert result.leads == ()
    result = probe(path, digest, paths=(), symbols=())
    assert (result.state, result.reason, result.leads) == ("unscorable", "context-empty", ())


def test_phase2_exact_head_error_is_not_renamed():
    with pytest.raises(ValueError, match="^task-head-invalid$"):
        history.build_synthetic_snapshot([record()], task_head_sha="not-a-head")


def test_phase2_missing_sqlite_deserializer_has_exact_refusal(tmp_path, monkeypatch):
    path, digest = write(tmp_path, [record()])
    original = history.sqlite3.connect

    class WithoutDeserialize:
        def __init__(self, real):
            self.real = real

        def __getattr__(self, name):
            if name == "deserialize":
                raise AttributeError(name)
            return getattr(self.real, name)

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *a, **k: WithoutDeserialize(original(*a, **k)))
    result = probe(path, digest)
    assert (result.state, result.reason, result.leads) == (
        "unavailable", "sqlite-deserialization-unavailable", (),
    )


def test_phase2_integrity_failure_is_explicit_even_with_valid_file_digest(tmp_path, monkeypatch):
    path, digest = write(tmp_path, [record()])
    original = history.sqlite3.connect

    class Cursor:
        def fetchone(self):
            return ("integrity-failed",)

    class BrokenIntegrity:
        def __init__(self, con):
            self.con = con

        def __getattr__(self, name):
            return getattr(self.con, name)

        def execute(self, sql, *args):
            if sql == "PRAGMA integrity_check":
                return Cursor()
            return self.con.execute(sql, *args)

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *a, **k: BrokenIntegrity(original(*a, **k)))
    result = probe(path, digest)
    assert (result.state, result.reason, result.leads) == (
        "unavailable", "history-index-corrupt", (),
    )


@pytest.mark.parametrize("term_count,expected", [
    (63, "scored"), (64, "scored"), (65, "unscorable"),
])
def test_phase2_query_token_limit_uses_exact_maximum(tmp_path, term_count, expected):
    path, digest = write(tmp_path, [record()])
    segments = [f"ab{i:03}" for i in range(term_count)]
    # Hold the independent request's 8-path limit constant while varying
    # the lexical term budget. Otherwise 65 terms creates a ninth path
    # and exercises request-invalid instead of the 64-token guard.
    paths = tuple("/".join(segments[i * 8:(i + 1) * 8])
                  for i in range(7)) + ("/".join(segments[56:]),)
    result = probe(path, digest, paths=paths, symbols=())
    assert result.state == expected
    assert result.reason == (
        "search-hints-absent-or-oversized" if expected == "unscorable"
        else "unqualified-pr-history-only"
    )
    assert result.leads == ()


def test_phase2_nonfts_sqlite_failure_is_not_misreported_as_missing_fts5(tmp_path, monkeypatch):
    path, digest = write(tmp_path, [record()])

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(history.sqlite3, "connect", locked)
    result = probe(path, digest)
    assert (result.state, result.reason, result.leads) == (
        "unavailable", "history-index-corrupt", (),
    )


def test_phase2_untrusted_snapshot_symlink_has_exact_fallback_reason(tmp_path):
    path, digest = write(tmp_path, [record()])
    symlink = tmp_path / "link-to-private"
    symlink.symlink_to(path)
    result = probe(symlink, digest)
    assert (result.state, result.reason, result.leads) == (
        "unavailable", "snapshot-rejected", (),
    )


def test_phase2_selected_history_lead_exposes_exact_digest_and_canonical_url(tmp_path):
    source = record(57)
    path, digest = write(tmp_path, [source])
    result = probe(path, digest)
    assert result.state == "scored"
    assert result.leads == (history.HistoryLead(
        pr_number=57, canonical_url="https://github.com/demo/repo/pull/57",
        outcome="merged", finding_disposition="fixed",
        matched_paths=(PATH,), matched_symbols=(SYMBOL,),
        source_digest=source.source_digest, authoritative=False,
    ),)


def test_phase2_unqualified_first_hit_must_not_stop_next_verified_match(
    monkeypatch, tmp_path,
):
    """Mutant 196: never replace continue with break on an unqualified lead.

    Force an earlier *lexical* hit whose path does not match, followed by an
    exact-match hit. The selector's path/symbol filter must inspect both.
    """
    rows = [
        record(10, path="src/other/selector.py", symbol="other_function"),
        record(20, path=PATH, symbol=SYMBOL),
    ]
    snapshot, digest = write(tmp_path, rows)
    real_connect = sqlite3.connect

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, params=()):
            if query.lstrip().startswith("SELECT h.id, h.pr_number"):
                # The lexical search is already bounded by CKR2's hints.
                # Force the result iterator's nonqualifying-first ordering,
                # independent of SQLite's BM25 implementation/version.
                results = self.connection.execute(
                    """SELECT id, pr_number, canonical_url, outcome,
                              finding_disposition, source_digest, 0.0
                       FROM history ORDER BY pr_number"""
                ).fetchall()
                assert [row[1] for row in results] == [10, 20]
                return Cursor(results)
            return self.connection.execute(query, params)

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *a, **kw: Connection(real_connect(*a, **kw)))
    result = probe(snapshot, digest)
    assert result.state == "scored"
    assert result.reason == "unqualified-pr-history-only"
    assert [lead.pr_number for lead in result.leads] == [20]
    assert result.leads[0].matched_paths == (PATH,)
    assert result.leads[0].matched_symbols == (SYMBOL,)


def test_phase2_boolean_pr_number_cannot_be_accepted_with_string_url(
    monkeypatch, tmp_path,
):
    """Mutant 202: number and URL type checks must reject independently."""
    snapshot, digest = write(tmp_path, [record()])
    real_connect = sqlite3.connect

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, params=()):
            cursor = self.connection.execute(query, params)
            if query.lstrip().startswith("SELECT h.id, h.pr_number"):
                rows = cursor.fetchall()
                assert len(rows) == 1
                item = list(rows[0])
                item[1] = True   # bool is an int subclass, not an exact int.
                item[2] = f"https://github.com/{REPO}/pull/True"
                return Cursor([tuple(item)])
            return cursor

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *a, **kw: Connection(real_connect(*a, **kw)))
    result = probe(snapshot, digest)
    assert (result.state, result.reason, result.leads) == (
        "unavailable", "history-row-invalid", (),
    )


def test_phase2_lexical_false_positive_does_not_prevent_later_exact_path_match(
    tmp_path, monkeypatch,
):
    """A high-ranked lexical-only PR cannot hide a subsequent verified hit.

    We preserve real SQLite rows and deliberately test a valid FTS ordering in
    which the path-near-match precedes the exact-path match.  The discovery
    loop must skip the former rather than terminate the scan.
    """
    first = record(20, path="src/other/selector.py", symbol="other_function")
    second = record(21, path=PATH, symbol="another_function")
    path, digest = write(tmp_path, [first, second])
    connect = history.sqlite3.connect

    class OrderedHits:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class RankedConnection:
        def __init__(self, con):
            self.con = con

        def __getattr__(self, attr):
            return getattr(self.con, attr)

        def execute(self, statement, *params):
            cursor = self.con.execute(statement, *params)
            if "bm25(history_fts)" in statement:
                rows = cursor.fetchall()
                assert {row[1] for row in rows} == {20, 21}
                # Both rows truly match FTS; only the second overlaps the
                # current exact repository-relative path.
                return OrderedHits(sorted(rows, key=lambda row: row[1]))
            return cursor

    monkeypatch.setattr(history.sqlite3, "connect",
                        lambda *args, **kwargs: RankedConnection(connect(*args, **kwargs)))
    result = probe(path, digest, paths=(PATH,), symbols=())
    assert result.state == "scored"
    assert [lead.pr_number for lead in result.leads] == [21]
    assert result.leads[0].matched_paths == (PATH,)
    assert result.leads[0].authoritative is False


def test_phase2_sqlite_text_pr_number_cannot_bypass_type_validation(tmp_path):
    """SQLite's integer-affinity column can still hold nonnumeric TEXT.

    A matching synthetic URL is not a substitute for typed PR identity.
    """
    path, _digest = write(tmp_path, [record()])
    con = sqlite3.connect(":memory:")
    try:
        con.deserialize(path.read_bytes())
        con.execute(
            "UPDATE history SET pr_number = ?, canonical_url = ? WHERE id = 1",
            ("unparseable", "https://github.com/demo/repo/pull/unparseable"),
        )
        con.commit()
        corrupt = con.serialize()
    finally:
        con.close()
    path.write_bytes(corrupt)
    result = probe(path, hashlib.sha256(corrupt).hexdigest())
    assert result.state == "unavailable"
    assert result.reason == "history-row-invalid"
    assert result.leads == ()
