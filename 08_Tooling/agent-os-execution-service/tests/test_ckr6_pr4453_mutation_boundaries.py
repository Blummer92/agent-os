"""PR #4453 survivor regressions: observational read truth and PR admission.

Exercise the real bridge functions against synthetic hostile data and
assert exact call arguments; no GitHub/Notion network or production writes.
These tests are shared by the positive and negative mutmut lanes.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

REPO = "Blummer92/agent-os"
PATH = "src/pipeline/verified_context.py"
OTHER = "src/other/untouched.py"
BASE = "b" * 40
HEAD = "a" * 40
BLOB = "c" * 40


def _project(source, reasons=None):
    return bridge.retrieval_diagnostics_projection({
        "retrieval_diagnostics": source,
        "selection_reason_codes": ["none"] if reasons is None else reasons,
    })


def _required_projection(source):
    result = _project(source)
    assert result is not None
    return result


@pytest.mark.parametrize("malformed", [None, False, 42, [], "private-text"])
def test_pr4453_malformed_diagnostic_source_never_becomes_public_data(malformed):
    result = _project(malformed, ["notion-http-429"])
    assert result is not None
    assert result["retrieval_reason_code"] == "notion-http-429"
    assert result["incomplete_reason_code"] == "none"
    assert all(result[key] == 0 for key in bridge._RETRIEVAL_COUNTERS)
    assert "selection_basis" not in result
    assert "provider_read_count" not in result
    assert "provider_read_attempted" not in result


@pytest.mark.parametrize("value,expected", [
    (0, 0), (1, 1), (bridge._MAX_DIAGNOSTIC_COUNTER, bridge._MAX_DIAGNOSTIC_COUNTER),
    (-1, 0), (bridge._MAX_DIAGNOSTIC_COUNTER + 1, 0), (True, 0),
    ("42", 0),
])
@pytest.mark.parametrize("field", bridge._RETRIEVAL_COUNTERS)
def test_pr4453_exact_counter_limits_and_types(field, value, expected):
    assert _required_projection({field: value})[field] == expected


@pytest.mark.parametrize("count,attempted,accept", [
    (0, False, True), (1, True, True),
    (bridge._MAX_DIAGNOSTIC_COUNTER, True, True),
    (0, True, False), (1, False, False),
    (True, True, False), (-1, True, False),
    (bridge._MAX_DIAGNOSTIC_COUNTER + 1, True, False),
    ("1", True, False), (1, "true", False),
])
def test_pr4453_provider_attempts_are_atomic_bounded_and_boolean(count, attempted, accept):
    result = _required_projection({
        "provider_read_count": count, "provider_read_attempted": attempted,
    })
    assert ("provider_read_count" in result) is accept
    assert ("provider_read_attempted" in result) is accept
    if accept:
        assert result["provider_read_count"] == count
        assert result["provider_read_attempted"] is attempted


@pytest.mark.parametrize("partial", [
    {"provider_read_count": 1},
    {"provider_read_attempted": True},
])
def test_pr4453_partial_provider_fields_never_escape(partial):
    result = _required_projection(partial)
    assert "provider_read_count" not in result
    assert "provider_read_attempted" not in result


def test_pr4453_read_observation_must_survive_without_other_source_fields():
    result = _required_projection({
        "provider_read_count": 0, "provider_read_attempted": False,
    })
    assert result["provider_read_count"] == 0
    assert result["provider_read_attempted"] is False
    assert "selection_basis" not in result


@pytest.mark.parametrize("value,expected", [
    (0, 0), (bridge._MAX_DIAGNOSTIC_COUNTER, bridge._MAX_DIAGNOSTIC_COUNTER),
    (-1, 0), (bridge._MAX_DIAGNOSTIC_COUNTER + 1, 0), ("123", 0), (True, 0),
])
@pytest.mark.parametrize("field", bridge._NO_MATCH_COUNTERS)
def test_pr4453_complete_no_match_diagnostics_are_finite(field, value, expected):
    source = {"selection_basis": "no-relevant-signal"}
    source.update({key: 2 for key in bridge._NO_MATCH_COUNTERS})
    source[field] = value
    projected = _required_projection(source)
    assert projected[field] == expected
    assert set(bridge._NO_MATCH_COUNTERS) <= projected.keys()


def test_pr4453_no_match_counts_require_complete_schema_and_correct_basis():
    counters = {name: 4 for name in bridge._NO_MATCH_COUNTERS}
    for deleted in bridge._NO_MATCH_COUNTERS:
        result = _required_projection({
            "selection_basis": "no-relevant-signal",
            **{name: n for name, n in counters.items() if name != deleted},
        })
        assert not (set(bridge._NO_MATCH_COUNTERS) & result.keys())
    wrong_basis = _required_projection({"selection_basis": "generic-unique", **counters})
    assert not (set(bridge._NO_MATCH_COUNTERS) & wrong_basis.keys())


def test_pr4453_terminal_page_evidence_requires_complete_triple():
    source = {
        "terminal_query_bucket": "workspace",
        "terminal_page_row_count_bucket": "0-99",
        "terminal_page_has_more": "true",
        "terminal_page_cursor_present": True,
        "incomplete_reason_code": "missing-cursor",
    }
    expected = {key: source[key] for key in bridge._TERMINAL_PAGE_KEYS}
    result = _required_projection(source)
    assert all(result[key] == value for key, value in expected.items())
    for field in bridge._TERMINAL_PAGE_KEYS:
        without = {k: v for k, v in source.items() if k != field}
        reduced = _required_projection(without)
        assert not (set(bridge._TERMINAL_PAGE_KEYS) & reduced.keys())
    without_bucket = _required_projection({
        k: v for k, v in source.items() if k != "terminal_query_bucket"
    })
    assert not (set(bridge._TERMINAL_PAGE_KEYS) & without_bucket.keys())
    complete_read = _required_projection({
        **source, "incomplete_reason_code": "none",
    })
    assert not (set(bridge._TERMINAL_PAGE_KEYS) & complete_read.keys())


def test_pr4453_zero_read_record_does_not_claim_attempt():
    sink = []
    bridge._record_diagnostics(
        sink, {"retrieval_diagnostics": {"read_count": 0}}, provider_read_count=0,
    )
    assert sink and sink[0]["provider_read_count"] == 0
    assert sink[0]["provider_read_attempted"] is False


@pytest.mark.parametrize("bad", [
    {"provider_read_count": 0},
    {"provider_read_attempted": False},
    {"provider_read_count": 0, "provider_read_attempted": True},
    {"provider_read_count": False, "provider_read_attempted": False},
])
def test_pr4453_diagnostic_export_rejects_partial_or_untruthful_attempts(bad):
    base = {
        "retrieval_reason_code": "none",
        "incomplete_reason_code": "none",
        **{name: 0 for name in bridge._RETRIEVAL_COUNTERS},
    }
    assert bridge._exportable_retrieval_diagnostics({**base, **bad}) is None


@pytest.fixture
def pr_context(monkeypatch):
    """Exact arguments are part of the evidence contract, not test mock noise."""
    envelope = bridge.Ckr6Envelope(
        operation="issue-start", repository=REPO, issue_number=4308,
        task_reference="PR #4308 at " + HEAD,
    )
    subject = {
        "pr": 4308, "issue": 4190, "head": HEAD, "base": BASE,
        "issue_scope": {"required_files": [PATH], "body_sha256": "f" * 64},
    }
    finding = SimpleNamespace(source_path=PATH, line_start=10, line_end=12, head_sha=HEAD, blob_sha1=BLOB)
    state = {
        "subject": subject,
        "subsequent": subject,
        "changed": [PATH],
        "comparison": {
            "truncated": False,
            "files": [
                {"filename": PATH, "status": "modified", "sha": BLOB},
                {"filename": OTHER, "status": "modified", "sha": "d" * 40},
            ],
        },
        "touched": {PATH: {10, 12}},
        "observed": (finding,),
        "calls": [],
        "scope_reads": 0,
    }

    def scope(*args):
        state["scope_reads"] += 1
        state["calls"].append(("scope",))
        return deepcopy(state["subject"] if state["scope_reads"] == 1 else state["subsequent"])

    def changed(github, base, head, hints):
        assert github is state["github"]
        assert (base, head, hints) == (BASE, HEAD, [PATH])
        state["calls"].append(("changed", base, head))
        return state["changed"]

    def definitions(github, repository, subject_arg, base, blobs):
        assert github is state["github"]
        assert repository == REPO
        assert subject_arg == state["subject"]
        assert base == BASE
        assert blobs == {PATH: {BLOB}}, blobs
        state["calls"].append(("definitions",))
        return state["observed"], state["touched"]

    def compare(base, head):
        assert (base, head) == (BASE, HEAD), (base, head)
        state["calls"].append(("compare", base, head))
        return deepcopy(state["comparison"])

    state["github"] = SimpleNamespace(read_base_comparison=compare)
    monkeypatch.setattr(evidence, "build_issue_scope_projection", scope)
    monkeypatch.setattr(evidence, "_changed_review_targets", changed)
    monkeypatch.setattr(evidence, "_changed_definitions", definitions)
    state["envelope"] = envelope
    state["event"] = {}
    return state


def _run_context(state):
    return bridge._verified_issue_start_pr_context(
        state["event"], state["envelope"], state["github"]
    )


def test_pr4453_context_uses_exact_verified_provenance_and_ast_boundaries(pr_context):
    s = pr_context
    enriched, findings = _run_context(s)
    assert enriched.target_path_hints == (PATH,)
    assert findings == s["observed"]
    assert s["envelope"].target_path_hints == ()
    assert s["calls"] == [
        ("scope",), ("changed", BASE, HEAD),
        ("compare", BASE, HEAD), ("definitions",), ("scope",),
    ]


@pytest.mark.parametrize("changed", [None, [], {"pr": 4308}])
def test_pr4453_context_abstains_without_verified_issue_scope(pr_context, changed):
    s = pr_context
    s["subject"] = changed
    enriched, findings = _run_context(s)
    assert enriched == s["envelope"] and findings == ()
    assert s["calls"] == [("scope",)]


@pytest.mark.parametrize("comparison", [
    None, {}, [], {"truncated": True, "files": []},
    {"files": [{"filename": PATH, "sha": BLOB}]},
    {"truncated": "false", "files": []},
    {"truncated": False, "files": None},
    {"truncated": False, "files": [{"filename": PATH, "sha": BLOB}] * 300},
])
def test_pr4453_incomplete_or_malformed_second_compare_abstains(pr_context, comparison):
    s = pr_context
    s["comparison"] = comparison
    enriched, findings = _run_context(s)
    assert enriched == s["envelope"] and findings == ()
    assert ("definitions",) not in s["calls"]


@pytest.mark.parametrize("filename", [
    None, [], {"forged": "path"}, "../escape.py",
])
def test_pr4453_malformed_compare_path_fails_closed(pr_context, filename):
    s = pr_context
    s["comparison"]["files"].append({"filename": filename, "sha": BLOB})
    enriched, findings = _run_context(s)
    assert enriched == s["envelope"] and findings == ()
    assert ("definitions",) not in s["calls"]


@pytest.mark.parametrize("invalid_blob", [
    None, "", "not-a-git-blob", True, 123, "0" * 39,
])
def test_pr4453_missing_or_invalid_blob_never_fabricates_ast(pr_context, invalid_blob):
    s = pr_context
    s["comparison"]["files"][0]["sha"] = invalid_blob
    enriched, findings = _run_context(s)
    # Missing or malformed Git blob provenance refuses the entire optional
    # context, including paths. Do not turn an unverified path into a hint.
    assert enriched == s["envelope"]
    assert findings == ()
    assert ("definitions",) not in s["calls"]


@pytest.mark.parametrize("line", [10, 12])
def test_pr4453_ast_accepts_exact_start_and_end_line(pr_context, line):
    s = pr_context
    s["touched"] = {PATH: {line}}
    _, findings = _run_context(s)
    assert findings == s["observed"]


@pytest.mark.parametrize("touched", [{}, {PATH: {9, 13}}])
def test_pr4453_ast_abstains_without_changed_line_overlap(pr_context, touched):
    s = pr_context
    s["touched"] = touched
    _, findings = _run_context(s)
    assert findings == ()


@pytest.mark.parametrize("key,changed_value", [
    ("pr", 9999), ("issue", 9919), ("head", "e" * 40),
    ("base", "9" * 40),
    ("issue_scope", {"required_files": [PATH], "body_sha256": "0" * 64}),
])
def test_pr4453_postread_revalidation_blocks_each_stale_identity(pr_context, key, changed_value):
    s = pr_context
    s["subsequent"] = {**s["subject"], key: changed_value}
    with pytest.raises(ValueError, match="^issue-start PR context became stale$"):
        _run_context(s)
    assert s["calls"][-1] == ("scope",)


def test_pr4453_disappeared_scope_after_io_is_not_accepted(pr_context):
    s = pr_context
    s["subsequent"] = None
    with pytest.raises(ValueError, match="^issue-start PR context became stale$"):
        _run_context(s)


# Exact-head 229214d survivors: failed-call truth, the GitHub compare cap,
# the complete changed-status allowlist, and missing AST provenance metadata.
# These are behavioral oracles, not mutant-ID-dependent assertions.


@pytest.mark.parametrize("invalid", [True, "1", 1.0, ["unexpected"], {"read": 1}])
def test_pr4453_record_diagnostics_rejects_noninteger_provider_call_counts(invalid):
    sink = []
    bridge._record_diagnostics(
        sink, {"retrieval_diagnostics": {"read_count": 0}},
        provider_read_count=invalid,
    )
    assert len(sink) == 1
    assert sink[0]["provider_read_count"] == 0
    assert sink[0]["provider_read_attempted"] is False


def test_pr4453_context_abstains_at_exact_three_hundred_distinct_files(pr_context):
    s = pr_context
    # A 300-row comparison must stop BEFORE AST reads. A duplicated filename
    # would already fail the separate uniqueness check and miss this boundary.
    s["comparison"]["files"] = [
        {"filename": PATH, "status": "modified", "sha": BLOB},
        *(
            {"filename": f"docs/disjoint-{n}.md", "status": "modified", "sha": "d" * 40}
            for n in range(299)
        ),
    ]
    assert len({row["filename"] for row in s["comparison"]["files"]}) == 300
    enriched, findings = _run_context(s)
    assert enriched == s["envelope"]
    assert findings == ()
    assert ("definitions",) not in s["calls"]


@pytest.mark.parametrize("status", ["added", "modified", "renamed", "copied"])
def test_pr4453_context_accepts_each_verified_git_changed_status(pr_context, status):
    s = pr_context
    s["comparison"]["files"][0]["status"] = status
    enriched, findings = _run_context(s)
    assert enriched.target_path_hints == (PATH,)
    assert findings == s["observed"]
    assert ("definitions",) in s["calls"]


@pytest.mark.parametrize("missing_attribute", ["source_path", "head_sha", "blob_sha1"])
def test_pr4453_context_missing_ast_provenance_attribute_abstains(pr_context, missing_attribute):
    s = pr_context
    original = vars(s["observed"][0])
    s["observed"] = (SimpleNamespace(**{
        key: value for key, value in original.items()
        if key != missing_attribute
    }),)
    enriched, findings = _run_context(s)
    assert enriched.target_path_hints == (PATH,)
    assert findings == ()
    assert ("definitions",) in s["calls"]
