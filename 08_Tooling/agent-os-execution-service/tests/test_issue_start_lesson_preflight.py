from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_memory_context_manager import lesson_retrieval_orchestrator as orch
from agent_os_execution_service import ckr6_github_bridge as bridge

from agent_os_execution_service import issue_start_lesson_preflight as preflight
from agent_os_execution_service.issue_start_lesson_preflight import activate_issue_start_lesson_preflight


def _title(text):
    return {"type": "title", "title": [{"plain_text": text}]}


def _rich(text):
    return {"type": "rich_text", "rich_text": [{"plain_text": text}]}


def _select(name):
    return {"type": "select", "select": {"name": name}}


def _lesson():
    return {
        "object": "page",
        "url": "https://www.notion.so/lesson-63",
        "last_edited_time": "2026-09-09T20:09:14Z",
        "properties": {
            "Lesson ID": _rich("LL-63"),
            "Lesson Learned": _title("Lessons Learned preflight is mandatory before each new repair hypothesis, not optional context"),
            "Status": _select("Applied"),
            "Surface Before Work?": {"type": "checkbox", "checkbox": True},
            "Area": _select("Automation"),
            "Applies To": {"type": "multi_select", "multi_select": [{"name": "automation"}]},
            "Learning Type": _select("Mistake"),
            "Source Link": {"type": "url", "url": "https://github.com/Blummer92/agent-os/issues/2065"},
            "Guardrail": _rich("No new repair hypothesis until relevant Lessons Learned have been checked."),
            "What To Do Next Time": _rich("Before the initial implementation or repair hypothesis, retrieve and consume the smallest relevant Lessons Learned set."),
        },
    }


def test_issue_start_preflight_consumes_relevant_lesson_before_hypothesis():
    calls = []
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2247,
        task_reference="issue:#2247",
        capability_keywords=("automation", "repair", "lessons"),
        canonical_rule_refs=("https://github.com/Blummer92/agent-os/issues/2247",),
        specialized_knowledge_required=True,
        execute_read=lambda query: calls.append(query) or {"results": [_lesson()], "has_more": False},
    )
    assert calls
    assert result["lesson_retrieval_status"] == "sufficient"
    assert result["selected_lesson_ids"] == ["LL-63"]
    assert result["substantial_hypothesis_admissible"] is True
    assert result["handoff_projection"]["known_facts"]
    assert result["source_authority"] == "advisory-only"
    assert result["github_writes_authorized"] is False
    assert result["side_effects_performed"] is False


def test_complete_empty_snapshot_can_prove_lessons_not_needed():
    calls = []
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2247,
        task_reference="issue:#2247",
        specialized_knowledge_required=False,
        execute_read=lambda query: calls.append(query) or {"results": [], "has_more": False},
    )
    assert calls
    assert result["lesson_retrieval_status"] == "not-needed"
    assert result["selected_lesson_ids"] == []
    assert result["substantial_hypothesis_admissible"] is True


def test_required_issue_start_lessons_fail_closed_when_reader_unavailable():
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2247,
        task_reference="issue:#2247",
        specialized_knowledge_required=True,
        execute_read=None,
    )
    assert result["lesson_retrieval_status"] == "insufficient"
    assert result["substantial_hypothesis_admissible"] is False
    assert result["handoff_projection"]["stop_conditions"]



def test_2780_ordinary_paths_do_not_make_issue_start_lessons_material():
    calls = []
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2780,
        task_reference="issue:#2780",
        target_path_hints=("src/example.py",),
        execute_read=lambda query: calls.append(query) or {"results": [_lesson()], "has_more": False},
    )
    assert calls
    assert result["lesson_retrieval_status"] == "not-needed"


def test_2780_generic_capability_metadata_does_not_make_lessons_material():
    calls = []
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2780,
        task_reference="issue:#2780",
        capability_keywords=("validation",),
        execute_read=lambda query: calls.append(query) or {"results": [_lesson()], "has_more": False},
    )
    assert calls
    assert result["lesson_retrieval_status"] == "not-needed"


def test_2780_known_lesson_reference_remains_material_without_explicit_override():
    calls = []
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2780,
        task_reference="issue:#2780",
        known_knowledge_refs=("LL-63",),
        execute_read=lambda query: calls.append(query) or {"results": [_lesson()], "has_more": False},
    )
    assert calls
    assert result["lesson_retrieval_status"] != "not-needed"


def test_2780_library_requirement_remains_material_without_explicit_override():
    calls = []
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2780,
        task_reference="issue:#2780",
        library_hints=("specialized-library",),
        execute_read=lambda query: calls.append(query) or {"results": [_lesson()], "has_more": False},
    )
    assert calls
    assert result["lesson_retrieval_status"] != "not-needed"


def test_2780_explicit_specialized_decision_remains_authoritative():
    calls = []
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2780,
        task_reference="issue:#2780 architecture-sensitive",
        capability_keywords=("architecture",),
        specialized_knowledge_required=True,
        execute_read=lambda query: calls.append(query) or {"results": [_lesson()], "has_more": False},
    )
    # The caller declaration still forces a real search (#2780). A verified
    # empty one is then not-needed (#4539), never a zero-read bypass.
    assert calls
    assert result["lesson_retrieval_status"] == "not-needed"
    assert result["selection_reason_codes"] == ["no-applicable-lesson-after-complete-snapshot"]


_DIAGNOSTIC_KEYS = {
    "read_count", "observed_rows", "normalized_rows", "skipped_rows",
    "missing_identity_rows", "missing_revision_rows",
    "missing_source_guidance_rows", "ambiguous_metadata_rows", "candidate_count",
}


def _material_call(reader):
    return activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=3986,
        task_reference="issue:#3986",
        capability_keywords=("automation", "repair", "lessons"),
        specialized_knowledge_required=True,
        execute_read=reader,
    )


def test_issue_start_preserves_retrieval_diagnostics_for_normal_read():
    result = _material_call(lambda query: {"results": [_lesson()], "has_more": False})
    diagnostics = result["retrieval_diagnostics"]
    assert isinstance(diagnostics, dict)
    assert _DIAGNOSTIC_KEYS <= set(diagnostics)
    assert diagnostics["read_count"] == 1
    assert diagnostics["observed_rows"] == 1
    assert diagnostics["candidate_count"] == 1
    # Existing selection behavior is unchanged.
    assert result["lesson_retrieval_status"] == "sufficient"
    assert result["selected_lesson_ids"] == ["LL-63"]
    assert "incomplete_reason_code" not in diagnostics


def test_issue_start_diagnostics_are_a_copy_not_the_orchestrator_mapping(monkeypatch):
    # Compare mappings from ONE orchestration call; two separate calls each
    # construct a new mapping and cannot detect a shared-reference alias.
    produced = []
    original_orchestrate = preflight.orchestrate_lesson_retrieval

    def capture_orchestrator_result(*args, **kwargs):
        result = original_orchestrate(*args, **kwargs)
        produced.append(result.retrieval_diagnostics)
        return result

    monkeypatch.setattr(preflight, "orchestrate_lesson_retrieval", capture_orchestrator_result)
    result = _material_call(lambda query: {"results": [_lesson()], "has_more": False})
    assert len(produced) == 1
    returned = result["retrieval_diagnostics"]
    assert returned == produced[0]
    assert returned is not produced[0]
    returned["read_count"] = 99
    assert produced[0]["read_count"] == 1


def test_issue_start_bounded_page_with_more_preserves_row_bound_and_read_count():
    # Snapshot A is bounded at 100 rows/page and the shared 32-read ceiling.
    # Even a relevant first page cannot admit a partial corpus.
    calls = []

    def reader(query):
        calls.append(dict(query))
        return {
            "results": [_lesson() for _ in range(100)],
            "has_more": True,
            "next_cursor": "SENSITIVE-CURSOR-DO-NOT-LEAK-" + str(len(calls)),
        }

    result = _material_call(reader)
    assert len(calls) == orch.SNAPSHOT_MAX_PAGES == 32
    assert calls[0]["page_size"] == 100
    assert result["lesson_retrieval_status"] == "insufficient"
    assert result["substantial_hypothesis_admissible"] is False
    assert result["selected_lesson_ids"] == []
    assert result["retrieval_diagnostics"]["incomplete_reason_code"] == "row-bound-exceeded"
    assert result["retrieval_diagnostics"]["read_count"] == 32
    assert "SENSITIVE-CURSOR-DO-NOT-LEAK" not in repr(result)


def test_issue_start_governance_flags_unchanged_with_diagnostics():
    result = _material_call(lambda query: {"results": [_lesson()], "has_more": False})
    assert result["source_authority"] == "advisory-only"
    for flag in ("github_writes_authorized", "execution_authorized", "side_effects_performed"):
        assert result[flag] is False
    assert set(result) - {"retrieval_diagnostics"} == {
        "repository", "issue_number", "lesson_retrieval_status", "selected_lesson_ids",
        "selected_lessons", "rejected_candidate_provenance", "materiality_source",
        "selection_reason_codes", "canonical_github_refs", "knowledge_refs",
        "handoff_projection", "substantial_hypothesis_admissible", "preflight_resolved",
        "source_authority", "github_writes_authorized", "execution_authorized",
        "side_effects_performed",
    }


def test_not_needed_and_unbound_reader_diagnostics_stay_finite_and_zero_reads():
    skipped = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=1, task_reference="issue:#1",
        specialized_knowledge_required=False,
        execute_read=lambda q: {"results": [], "has_more": False},
    )
    assert skipped["lesson_retrieval_status"] == "not-needed"
    # A completed negative assessment includes a real counted provider read.
    assert skipped["retrieval_diagnostics"]["read_count"] > 0
    unbound = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=1, task_reference="issue:#1",
        specialized_knowledge_required=True, execute_read=None,
    )
    assert unbound["lesson_retrieval_status"] == "insufficient"
    # An unavailable reader also exits before the counted-read loop.
    assert unbound["retrieval_diagnostics"] == {}


def _archived_lesson(lesson_id):
    row = _lesson()
    row["properties"]["Lesson ID"] = _rich(lesson_id)
    row["properties"]["Status"] = _select("Archived note")
    return row


def _is_known_query(query):
    return "Lesson ID" in json.dumps(query.get("filter", {}))


def _issue_start(**overrides):
    args = dict(
        repository="Blummer92/agent-os",
        issue_number=4016,
        task_reference="issue:#4016",
        capability_keywords=("testing",),
        known_knowledge_refs=("LL-42",),
    )
    args.update(overrides)
    return activate_issue_start_lesson_preflight(**args)


def test_requested_skip_dropped_when_retrieval_fails_closed():
    # #4016 R-4: a skip observed on a page the canonical reader later rejects
    # as incomplete must not survive into rejected-candidate provenance.
    def read(query):
        if _is_known_query(query):
            return {"results": [_archived_lesson("LL-42")], "has_more": False}
        if "start_cursor" not in query:
            return {"results": [_lesson()], "has_more": True, "next_cursor": "c1"}
        return {"results": [_lesson()]}  # missing has_more -> rejected

    result = _issue_start(execute_read=read)
    assert result["lesson_retrieval_status"] == "insufficient"
    assert result["retrieval_diagnostics"]["incomplete_reason_code"] == "malformed-pagination"
    assert result["selected_lesson_ids"] == []
    assert "LL-42" not in [
        item["lesson_id"] for item in result["rejected_candidate_provenance"]
    ]


def test_requested_skip_reported_when_retrieval_completes():
    # Same archived requested lesson, but the retrieval completes: the skip
    # is genuine rejected-candidate evidence and is reported.
    def read(query):
        if _is_known_query(query):
            return {"results": [_archived_lesson("LL-42")], "has_more": False}
        if "start_cursor" not in query:
            return {"results": [_lesson()], "has_more": True, "next_cursor": "c1"}
        return {"results": [_lesson()], "has_more": False}

    result = _issue_start(execute_read=read)
    assert result["lesson_retrieval_status"] == "insufficient"
    assert "incomplete_reason_code" not in result["retrieval_diagnostics"]
    rejected = result["rejected_candidate_provenance"]
    assert "LL-42" in [item["lesson_id"] for item in rejected]


def test_requested_skip_found_beyond_row_25_on_snapshot_page():
    # #4016 R-4: the diagnostic inspection cap is the snapshot page bound, so
    # a requested lesson at index 30 of a 100-row page is still diagnosed.
    # The filler rows carry no Lesson ID, so they are not candidates and do
    # not fill the five-record rejected list; only the requested skip is
    # reported. (When five canonical eligible rejections already fill the
    # cap, a requested skip still cannot surface: that precedence is pinned
    # by test_eligible_rejections_precede_requested_skips_regardless_of_row_order
    # and is out of scope for this repair.)
    page = []
    for _ in range(30):
        row = _lesson()
        del row["properties"]["Lesson ID"]
        page.append(row)
    page.append(_archived_lesson("LL-42"))

    def read(query):
        if _is_known_query(query):
            return {"results": [], "has_more": False}
        return {"results": page, "has_more": False}

    result = _issue_start(execute_read=read)
    rejected = result["rejected_candidate_provenance"]
    assert "LL-42" in [item["lesson_id"] for item in rejected]



def _hosted_selection(
    monkeypatch, row, *,
    task_reference="Review guidance before proposing a repair hypothesis.",
    capability_keywords=("automation", "repair", "lessons"),
    expected_status="sufficient", expected_ids=("LL-63",),
):
    calls = []

    def read(query):
        calls.append(query)
        return {"results": [row], "has_more": False}

    monkeypatch.setattr(
        bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read),
    )
    envelope = bridge.parse_envelope({
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 2247,
        "task_reference": task_reference,
        "capability_keywords": list(capability_keywords),
        "specialized_knowledge_required": True,
    })
    result = bridge.execute_envelope(envelope, retrieval_required=True)
    assert len(calls) == 1
    assert result["status"] == expected_status
    assert result["selected_lesson_ids"] == list(expected_ids)
    return result


def test_github_result_attests_the_selected_snapshot_without_publishing_text(monkeypatch):
    row = _lesson()
    revision = "2026-09-09T20:09:14.067Z"
    recommendation = "Check the repair’s prerequisites."
    guardrail = "Do not skip the bound check."
    row["last_edited_time"] = revision
    row["properties"]["What To Do Next Time"] = _rich(recommendation)
    row["properties"]["Guardrail"] = _rich(guardrail)

    result = _hosted_selection(monkeypatch, row)
    comment = bridge.serialize_ckr6_result_comment(result, request_comment_id=1)
    payload = bridge.consume_ckr6_result_comment(
        {
            "id": 2,
            "body": comment,
            "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
            "created_at": "2026-09-09T20:11:00Z",
            "updated_at": "2026-09-09T20:11:00Z",
            "issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/2247",
            "html_url": "https://github.com/Blummer92/agent-os/issues/2247#issuecomment-2",
        },
        expected_request_comment_id=1,
        expected_request_created_at="2026-09-09T20:10:00Z",
        expected_issue_number=2247,
        expected_repository="Blummer92/agent-os",
        expected_operation="issue-start",
    )
    assert bridge.ckr6_result_admits_boundary(payload)
    # Independent wire-format oracle, including Unicode and the original
    # provider timestamp bytes. No call to the production digest helper.
    exact = (
        '{"guardrail":"Do not skip the bound check.","lesson_id":"LL-63",'
        '"source_revision":"2026-09-09T20:09:14.067Z",'
        '"what_to_do_next_time":"Check the repair’s prerequisites."}'
    ).encode("utf-8")
    selected = payload["selected_lessons"][0]
    assert selected["source_revision"] == revision
    assert selected.get("guidance_sha256") == hashlib.sha256(exact).hexdigest()
    assert recommendation not in comment
    assert guardrail not in comment
    assert payload["mutation_admissible"] is False
    assert payload["execution_authorized"] is False
    assert payload["github_writes_authorized"] is False
    assert payload["merge_authorized"] is False


@pytest.mark.parametrize("field", ["What To Do Next Time", "Guardrail"])
def test_github_result_digest_changes_when_guidance_changes_at_same_revision(monkeypatch, field):
    row = _lesson()
    old = _hosted_selection(monkeypatch, row)["selected_lessons"][0]
    row["properties"][field] = _rich("Do the required validation against the pinned input.")
    new = _hosted_selection(monkeypatch, row)["selected_lessons"][0]
    assert new["source_revision"] == old["source_revision"]
    assert "guidance_sha256" in old and "guidance_sha256" in new
    assert new["guidance_sha256"] != old["guidance_sha256"]


def test_github_result_digest_preserves_legacy_mcp_handoff(monkeypatch):
    from agent_os_execution_service.mcp_server import _verified_ckr6_lesson_handoff

    modern = _hosted_selection(monkeypatch, _lesson())
    legacy = {
        **modern,
        "selected_lessons": [
            {key: value for key, value in record.items() if key != "guidance_sha256"}
            for record in modern["selected_lessons"]
        ],
    }
    assert modern != legacy
    assert _verified_ckr6_lesson_handoff(modern) == _verified_ckr6_lesson_handoff(legacy)


@pytest.mark.parametrize("value", [None, "x" * 64, "a" * 63, "A" * 64])
def test_mcp_handoff_refuses_malformed_optional_digest(monkeypatch, value):
    from agent_os_execution_service.mcp_server import _verified_ckr6_lesson_handoff

    result = _hosted_selection(monkeypatch, _lesson())
    result["selected_lessons"][0]["guidance_sha256"] = value
    with pytest.raises(ValueError, match="guidance digest invalid"):
        _verified_ckr6_lesson_handoff(result)


def test_github_result_does_not_attest_an_unselected_lesson(monkeypatch):
    result = _hosted_selection(
        monkeypatch, _lesson(), task_reference="Review Postgres query plan statistics.",
        capability_keywords=("postgres", "database", "query optimizer"),
        expected_status="not-needed", expected_ids=(),
    )
    comment = bridge.serialize_ckr6_result_comment(result, request_comment_id=1)
    assert result["selected_lessons"] == []
    assert "guidance_sha256" not in comment


@pytest.mark.parametrize(("source_system", "guidance"), [
    ("other-catalog", ("Recommendation.", "Guardrail.")),
    ("notion-lessons-learned", ()),
    ("notion-lessons-learned", ("Recommendation.",)),
    ("notion-lessons-learned", ("Recommendation.", "Guardrail.", "Unexpected third field.")),
])
def test_selected_provenance_never_attests_an_unsupported_guidance_shape(source_system, guidance):
    row = {**_lesson(), "last_edited_time": "2026-09-09T20:09:14.067Z"}
    got = preflight.orchestrate_lesson_retrieval(
        preflight.CodingKnowledgeRequest(
            task_reference="Review repair guidance", capability_keywords=("automation", "repair", "lessons"),
            specialized_knowledge_required=True,
        ),
        execute_read=lambda _: {"results": [row], "has_more": False},
    )
    selected, = got.selection.selected
    candidate = replace(selected.candidate, source_system=source_system, use_when=guidance)
    changed = replace(got, selection=replace(got.selection, selected=(replace(selected, candidate=candidate),)))

    assert preflight.selected_lesson_provenance(changed, include_guidance_digest=True) == [{
        "lesson_id": "LL-63",
        "source_revision": row["last_edited_time"],
        "selection_reason_codes": list(selected.reason_codes),
    }]

@pytest.mark.parametrize("repository", [
    "../repo", "owner/..", "owner/repo?x=y", "owner/repo/extra", " owner/repo",
])
def test_issue_start_preflight_rejects_malformed_repository_before_read(repository):
    def unexpected_reader(_query):
        raise AssertionError("invalid repository must be rejected before reading lessons")

    with pytest.raises(ValueError, match="bounded owner/name syntax"):
        activate_issue_start_lesson_preflight(
            repository=repository, issue_number=2247,
            task_reference="issue:#2247", execute_read=unexpected_reader,
        )

def test_matched_evidence_sinks_remain_unchanged_if_a_later_pair_is_missing(monkeypatch):
    """Do not mutate either caller-owned sink before all records are validated."""
    def malformed_provenance(*_args, **_kwargs):
        return [
            {
                "lesson_id": "LL-63", "source_revision": "2026-09-09T20:09:14Z",
                "selection_reason_codes": ["applicability-evidence-text-match"],
                "matched_cases": [{"case_index": 0, "source_revision": "2026-09-09T20:09:14Z"}],
                "matched_terms": ["cursor", "pagination"],
            },
            {
                "lesson_id": "LL-64", "source_revision": "2026-09-09T20:09:14Z",
                "selection_reason_codes": [], "matched_cases": [{"case_index": 0}],
                # Matched terms deliberately missing: old code leaked the
                # LL-63 record before raising KeyError for the second record.
            },
        ]

    monkeypatch.setattr(preflight, "selected_lesson_provenance", malformed_provenance)
    matches = {"keep": {"matched_cases": [], "matched_terms": []}}
    cards = {"keep": (("safe",),)}
    with pytest.raises(ValueError, match="matched cases and terms must be paired"):
        activate_issue_start_lesson_preflight(
            repository="Blummer92/agent-os", issue_number=2247,
            task_reference="issue:#2247", capability_keywords=("automation", "repair", "lessons"),
            execute_read=lambda _: {"results": [_lesson()], "has_more": False},
            match_evidence_sink=matches, card_match_sink=cards,
        )
    assert matches == {"keep": {"matched_cases": [], "matched_terms": []}}
    assert cards == {"keep": (("safe",),)}


def test_valid_matched_evidence_moves_only_paired_trace_into_sink(monkeypatch):
    def matched_provenance(*_args, **_kwargs):
        return [{
            "lesson_id": "LL-63", "source_revision": "2026-09-09T20:09:14Z",
            "selection_reason_codes": ["applicability-evidence-text-match"],
            "matched_cases": [{"case_index": 0, "source_revision": "2026-09-09T20:09:14Z"}],
            "matched_terms": ["cursor", "pagination"],
        }]

    monkeypatch.setattr(preflight, "selected_lesson_provenance", matched_provenance)
    matches = {}
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=2247,
        task_reference="issue:#2247", capability_keywords=("automation", "repair", "lessons"),
        execute_read=lambda _: {"results": [_lesson()], "has_more": False},
        match_evidence_sink=matches,
    )
    assert matches["LL-63"]["matched_terms"] == ["cursor", "pagination"]
    assert matches["LL-63"]["matched_cases"][0]["case_index"] == 0
    assert "matched_cases" not in result["selected_lessons"][0]
    assert "matched_terms" not in result["selected_lessons"][0]

