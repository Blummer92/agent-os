"""#3418: production consumers of the existing learning seams, receipts and metrics."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service import lesson_learning_loop as loop
from agent_os_execution_service.issue_start_lesson_preflight import activate_issue_start_lesson_preflight
from agent_os_execution_service.lesson_learning_metrics import derive_lesson_metrics

import receipt_fixtures as rf

REVISION = "2026-10-08T12:00:00.000Z"
TASK = "https://github.com/Blummer92/agent-os/issues/3418"


def _rt(text):
    return {"type": "rich_text", "rich_text": [{"plain_text": text, "text": {"content": text}}]}


def row(number=999, revision=REVISION, *, status="New", area="Governance", learning_type="Mistake"):
    return {
        "object": "page", "last_edited_time": revision,
        "url": f"https://www.notion.so/{number}",
        "properties": {
            "Lesson ID": {"type": "unique_id", "unique_id": {"prefix": "LL", "number": number}},
            "Lesson Learned": {"type": "title", "title": [{"plain_text": "Verify labels after issue creation"}]},
            "Status": {"type": "select", "select": None if status is None else {"name": status}},
            "Surface Before Work?": {"type": "checkbox", "checkbox": True},
            "Area": {"type": "select", "select": {"name": area}},
            "Learning Type": {"type": "select", "select": {"name": learning_type}},
            "Applies To": {"type": "multi_select", "multi_select": [{"name": "Notion"}]},
            "Source Link": {"type": "url", "url": "https://github.com/Blummer92/agent-os/issues/3305"},
            "Guardrail": _rt("Prove label convergence through readback."),
            "What To Do Next Time": _rt("Verify labels after creating a GitHub issue."),
            "What Happened": _rt("Some created issues lacked labels."),
        },
    }


def reader(rows):
    calls = []

    def execute_read(query):
        calls.append(deepcopy(query))
        return {"results": deepcopy(rows), "has_more": False}

    execute_read.calls = calls
    return execute_read


# --------------------------------------------------------- CKR6 provenance


def test_issue_start_returns_exact_lesson_revision_and_selection_provenance():
    read = reader([row()])
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=3418, task_reference="issue:#3418",
        capability_keywords=("failure-avoidance",), known_knowledge_refs=("LL-999",),
        specialized_knowledge_required=True, execute_read=read,
    )
    assert result["lesson_retrieval_status"] == "sufficient"
    assert result["selected_lessons"] == [{
        "lesson_id": "LL-999", "source_revision": REVISION,
        "selection_reason_codes": result["selected_lessons"][0]["selection_reason_codes"],
    }]
    assert result["selected_lessons"][0]["selection_reason_codes"]
    assert result["materiality_source"] == "caller-asserted-material"


def test_issue_start_selection_follows_notion_data_and_task_context():
    testing = {"area": "Testing", "learning_type": "Testing lesson"}
    governance = {"area": "Governance", "learning_type": "Scope/permission lesson"}
    python_testing = {"ecosystem_hints": ("python",), "capability_keywords": ("testing",)}
    agent_os_routing = {"ecosystem_hints": ("agent-os",), "capability_keywords": ("authorization-routing",)}

    def selected(rows, **task):
        return activate_issue_start_lesson_preflight(
            repository="Blummer92/agent-os", issue_number=3418, task_reference="issue:#3418",
            specialized_knowledge_required=True, execute_read=reader(rows), **task,
        )["selected_lesson_ids"]

    # Same task, different Notion data: a different lesson, and an empty result selects nothing.
    assert selected([row(201, **testing)], **python_testing) == ["LL-201"]
    assert selected([row(202, **testing)], **python_testing) == ["LL-202"]
    assert selected([], **python_testing) == []
    # Same Notion data, different task: a different lesson.
    both = [row(201, **testing), row(202, **governance)]
    assert selected(both, **python_testing) == ["LL-201"]
    assert selected(both, **agent_os_routing) == ["LL-202"]


def test_issue_start_projects_real_rejected_candidate_provenance():
    # Previously dropped by the issue-start projection (only a stub carried it).
    unverifiable = row()
    unverifiable["properties"]["Source Link"]["url"] = None
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=3418, task_reference="issue:#3418",
        capability_keywords=("failure-avoidance",), known_knowledge_refs=("LL-999",),
        specialized_knowledge_required=True, execute_read=reader([unverifiable]),
    )
    assert result["lesson_retrieval_status"] != "sufficient"
    assert result["selected_lessons"] == []
    assert result["rejected_candidate_provenance"][0]["lesson_id"] == "LL-999"
    assert result["rejected_candidate_provenance"][0]["source_revision"] == REVISION


def test_omitted_materiality_is_reported_as_inferred_never_silent():
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=3418, task_reference="issue:#3418",
        capability_keywords=("ckr6",), execute_read=reader([]),
    )
    assert result["lesson_retrieval_status"] == "not-needed"
    assert result["materiality_source"] == "independent-assessment-required"
    assert "coding-knowledge-materiality:independent-assessment-required" in result["handoff_projection"]["known_facts"]
    asserted = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=3418, task_reference="issue:#3418",
        specialized_knowledge_required=False, execute_read=reader([]),
    )
    assert asserted["materiality_source"] == "independent-assessment-required"


def test_bridge_result_carries_revision_provenance(monkeypatch):
    read = reader([row()])
    monkeypatch.setattr(bridge, "resolve_lesson_read_route",
                        lambda: type("Route", (), {"execute_read": staticmethod(read)})())
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": "Blummer92/agent-os", "issue_number": 3418,
        "task_reference": "issue:#3418", "capability_keywords": ["failure-avoidance"],
        "known_knowledge_refs": ["LL-999"], "specialized_knowledge_required": True,
    })
    result = bridge.execute_envelope(envelope, retrieval_required=True)
    assert result["selected_lessons"][0]["source_revision"] == REVISION
    parsed = bridge.parse_ckr6_result_comment(bridge.serialize_ckr6_result_comment(result, request_comment_id=5))
    assert parsed["selected_lessons"] == result["selected_lessons"]


# ---------------------------------------------------------------- capture


def candidate(**changes):
    value = {
        "source_reference": "PR #3392 repair",
        "signal": "repeated-repair",
        "failure_signature": "issue-creation-path-skips-label-plan",
        "ecosystem": "agent-os",
        "capability_kind": "failure-avoidance",
        "lesson_summary": "Every issue-creation path must consume the canonical label plan",
        "what_happened": "Two repairs failed because one host creation path skipped the label plan.",
        "severity": "High",
        "owner_agent": "github-service-agent",
        "canonical_github_refs": ["https://github.com/Blummer92/agent-os/issues/3092"],
        "evidence_refs": ["https://github.com/Blummer92/agent-os/pull/3421"],
        "what_to_do_next_time": "Route every creation path through the label plan and read labels back.",
        "guardrail": "Terminal success requires label convergence by readback.",
        "reusable_rule_proven": True,
    }
    value.update(changes)
    return value


def _learning_envelope(operation, key, detail):
    return bridge.parse_envelope({
        "operation": operation, "repository": "Blummer92/agent-os", "issue_number": 3418,
        "task_reference": "issue:#3418", key: detail,
    })


def _no_route(monkeypatch):
    monkeypatch.setattr(bridge, "resolve_lesson_read_route",
                        lambda: type("NoRoute", (), {
                            "execute_read": None,
                            "reason_code": "connector-surface-unavailable",
                        })())


def test_capture_runs_producer_ckr5_and_projection_through_the_ingress(monkeypatch):
    _no_route(monkeypatch)
    calls = []
    for name in ("normalize_learning_outcome", "evaluate_coding_failure", "project_lesson_to_notion"):
        original = getattr(loop, name)
        monkeypatch.setattr(loop, name, lambda *a, _o=original, _n=name, **k: (calls.append(_n), _o(*a, **k))[1])
    envelope = _learning_envelope("lesson-candidate", "candidate", candidate())
    assert bridge.classify_envelope(envelope)["retrieval_required"] is True
    result = bridge.execute_envelope(envelope, retrieval_required=False)
    assert calls == ["normalize_learning_outcome", "evaluate_coding_failure", "project_lesson_to_notion"]
    assert result["status"] == "reusable-new"
    proposal = result["lesson_proposal"]
    draft = proposal["catalog_entry_draft"]
    assert draft["target_lesson_id"] is None
    assert draft["properties"]["Learning Type"] == "Mistake"
    assert draft["properties"]["Source Link"] == "https://github.com/Blummer92/agent-os/issues/3092"
    assert {"Status", "Surface Before Work?"}.isdisjoint(draft["properties"])
    assert proposal["catalog_ready"] is True
    assert not any(proposal[k] for k in ("authority_created", "notion_write_performed", "publication_authorized"))
    assert result["notion_read_performed"] is False
    comment = bridge.serialize_ckr6_result_comment(result, request_comment_id=9)
    assert bridge.parse_ckr6_result_comment(comment)["lesson_proposal"]["lesson_identity"] == proposal["lesson_identity"]


@pytest.mark.parametrize(("change", "status"), [
    ({"signal": "ordinary-pass"}, "non-reusable"),
    ({"signal": "transient-environment"}, "non-reusable"),
    ({"reusable_rule_proven": False}, "non-reusable"),
    ({"guardrail": None}, "insufficient-evidence"),
    ({"evidence_refs": []}, "insufficient-evidence"),
])
def test_materiality_threshold_excludes_noise_without_proposal(monkeypatch, change, status):
    _no_route(monkeypatch)
    result = bridge.execute_envelope(_learning_envelope("lesson-candidate", "candidate", candidate(**change)),
                                     retrieval_required=False)
    assert (result["status"], result["lesson_proposal"]) == (status, None)


def test_candidate_envelope_is_strict():
    # Malformed detail is refused as a bounded rejection receipt, never a proposal.
    for detail in (candidate(Status="Applied"), candidate(signal="anything")):
        result = bridge.execute_envelope(_learning_envelope("lesson-candidate", "candidate", detail),
                                         retrieval_required=False)
        assert (result["status"], result["lesson_proposal"]) == ("rejected", None)
    with pytest.raises(ValueError):
        _learning_envelope("lesson-candidate", "candidate", "text")
    with pytest.raises(ValueError):
        bridge.parse_envelope({"operation": "lesson-candidate", "repository": "Blummer92/agent-os",
                               "issue_number": 3418, "task_reference": "x", "candidate": candidate(),
                               "refinement": {}})


# ------------------------------------------------------------- refinement

# Names the fixture chain's receipt comment (receipt_fixtures.RECEIPT_ID).
RECEIPT_REF = rf.receipt_html_ref()


def refinement(**changes):
    value = {
        "lesson_id": "LL-999", "source_revision": REVISION, "receipt_refs": [RECEIPT_REF],
        "evidence": [{
            "reference": "https://github.com/Blummer92/agent-os/issues/3092",
            "effect": "improves-root-cause",
            "canonical_github_refs": ["https://github.com/Blummer92/agent-os/issues/3092"],
            "evidence_refs": ["https://github.com/Blummer92/agent-os/pull/3421"],
            "revised_next_time": "Every issue-creation path must consume the canonical label plan and prove convergence through readback before terminal success.",
        }],
    }
    value.update(changes)
    return value


def _route(monkeypatch, rows):
    read = reader(rows)
    monkeypatch.setattr(bridge, "resolve_lesson_read_route",
                        lambda: type("Route", (), {"execute_read": staticmethod(read)})())
    return read


def _verified_receipt_route(monkeypatch, rows):
    """Notion route plus the trusted GitHub comment read the barrier needs.

    The fixture receipt/result chain is produced by the production
    serializers for the default RECEIPT_REF chain (LL-999 @ REVISION), so
    the happy path exercises the real barrier instead of bypassing it.
    """
    read = _route(monkeypatch, rows)
    fetch = rf.fetch_from(rf.verified_chain())
    monkeypatch.setattr(bridge, "_receipt_comment_fetch", lambda: fetch)
    return read, fetch


def test_refinement_reads_exact_lesson_and_runs_ckr7(monkeypatch):
    read, fetch = _verified_receipt_route(monkeypatch, [row()])
    calls = []
    original = loop.evaluate_lesson_enrichment
    monkeypatch.setattr(loop, "evaluate_lesson_enrichment",
                        lambda *a, **k: (calls.append("ckr7"), original(*a, **k))[1])
    envelope = _learning_envelope("lesson-refinement", "refinement", refinement())
    assert bridge.classify_envelope(envelope)["retrieval_required"] is True
    result = bridge.execute_envelope(envelope, retrieval_required=True)
    assert calls == ["ckr7"]
    # The barrier retrieved the exact cited comment through the trusted read.
    assert rf.RECEIPT_ID in fetch.calls
    assert read.calls == [{"page_size": 5, "filter": {"or": [{"property": "Lesson ID", "unique_id": {"equals": 999}}]}}]
    assert result["status"] == "enrich-existing"
    proposal = result["revision_proposal"]
    assert (proposal["lesson_id"], proposal["expected_revision"]) == ("LL-999", REVISION)
    assert RECEIPT_REF in proposal["receipt_refs"]
    draft = proposal["catalog_entry_draft"]
    assert draft["target_lesson_id"] == "LL-999"
    assert "label plan" in draft["properties"]["What To Do Next Time"]
    assert {"Status", "Surface Before Work?"}.isdisjoint(draft["properties"])
    assert result["notion_read_performed"] is True and result["side_effects_performed"] is False


def test_refinement_refuses_stale_revision_and_unusable_lessons(monkeypatch):
    _verified_receipt_route(monkeypatch, [row(revision="2026-10-09T00:00:00.000Z")])
    stale = bridge.execute_envelope(_learning_envelope("lesson-refinement", "refinement", refinement()), retrieval_required=True)
    assert (stale["status"], stale["reason_codes"]) == ("rejected", ["stale-lesson-revision"])
    _verified_receipt_route(monkeypatch, [row(status=None)])
    skip = bridge.execute_envelope(_learning_envelope("lesson-refinement", "refinement", refinement()), retrieval_required=True)
    assert skip["reason_codes"] == ["lesson-not-normalizable:ambiguous-status-vocabulary"]
    _verified_receipt_route(monkeypatch, [])
    missing = bridge.execute_envelope(_learning_envelope("lesson-refinement", "refinement", refinement()), retrieval_required=True)
    assert missing["reason_codes"] == ["lesson-not-found"]


def test_refinement_requires_observed_use_receipts():
    for change in ({"receipt_refs": []}, {"receipt_refs": ["https://github.com/Blummer92/agent-os/issues/3418"]},
                   {"lesson_id": "93"}, {"source_revision": "yesterday"}, {"evidence": []}):
        with pytest.raises(ValueError):
            loop.parse_refinement(refinement(**change))


def test_contradicting_evidence_routes_to_manual_review_without_draft(monkeypatch):
    _route(monkeypatch, [row()])
    detail = refinement()
    detail["evidence"][0]["effect"] = "contradicts"
    result = bridge.execute_envelope(_learning_envelope("lesson-refinement", "refinement", detail), retrieval_required=True)
    assert (result["status"], result["revision_proposal"]) == ("manual-review", None)


# --------------------------------------------------------------- receipts


def receipt(**changes):
    value = {"ckr6_result_comment_id": 501, "lesson_id": "LL-999", "source_revision": REVISION,
             "task_ref": TASK, "disposition": "applied", "reason_code": "guided-decision",
             "decision": "Routed the new creation path through the label plan before success.",
             "outcome_ref": "https://github.com/Blummer92/agent-os/pull/3421"}
    value.update(changes)
    return value


def sufficient_result(lessons=(("LL-999", REVISION),)):
    return {"operation": "issue-start", "repository": "Blummer92/agent-os", "issue_number": 3418,
            "status": "sufficient", "reason_codes": ["knowledge-sufficient"],
            "selected_lesson_ids": [lesson for lesson, _ in lessons],
            "selected_lessons": [{"lesson_id": lesson, "source_revision": rev, "selection_reason_codes": ["x"]}
                                 for lesson, rev in lessons],
            "canonical_github_refs": [], "substantial_hypothesis_admissible": True,
            "execution_authorized": False, "github_writes_authorized": False, "merge_authorized": False,
            "closure_authorized": False, "side_effects_performed": False, "mutation_admissible": False}


def test_receipt_round_trip_and_host_footer_tolerance():
    body = loop.serialize_receipt_comment(receipt())
    assert loop.parse_receipt_comment(body) == receipt()
    footer = body + "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_\n"
    assert loop.parse_receipt_comment(footer) == receipt()
    with pytest.raises(ValueError):
        loop.parse_receipt_comment(body + "\nanything else")


@pytest.mark.parametrize("change", [
    {"disposition": "used"}, {"reason_code": "not-relevant-to-task"},
    {"disposition": "skipped", "reason_code": "guided-decision"}, {"lesson_id": "lesson"},
    {"task_ref": "#3418"}, {"decision": "x" * 257}, {"outcome_ref": "https://example.com"},
    {"ckr6_result_comment_id": 0},
])
def test_receipt_shape_is_finite(change):
    with pytest.raises(ValueError):
        loop.validate_receipt_shape(receipt(**change))


def test_receipt_requires_actual_retrieval_of_that_revision():
    result = sufficient_result()
    assert loop.verify_receipt_against_result(receipt(), result, result_comment_id=501) is None
    assert loop.verify_receipt_against_result(receipt(lesson_id="LL-5"), result, result_comment_id=501) == "receipt-lesson-not-returned-by-ckr6"
    assert loop.verify_receipt_against_result(receipt(source_revision="2026-01-01T00:00:00Z"), result, result_comment_id=501) == "receipt-lesson-not-returned-by-ckr6"
    assert loop.verify_receipt_against_result(receipt(), {**result, "status": "not-needed"}, result_comment_id=501) == "receipt-result-not-sufficient"
    legacy = {k: v for k, v in result.items() if k != "selected_lessons"}
    assert loop.verify_receipt_against_result(receipt(), legacy, result_comment_id=501) == "receipt-result-lacks-revision-provenance"


# ---------------------------------------------------------------- metrics


def test_metrics_empty_input_reports_version_without_snapshot():
    metrics = derive_lesson_metrics({})
    assert metrics["schema_version"] == "2.0"
    assert "accountability" not in metrics




def _comment(comment_id, body):
    # Real GitHub records always carry server-assigned authorship and timestamps; CKR v2 metrics
    # trust only the CKR6 producer for results and the owner for receipts.
    if body.startswith("<!-- agent-os-ckr6-result:v1 -->"):
        user = {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}
    else:
        user = {"login": "Blummer92", "id": 32861845, "type": "User"}
    stamp = "2026-11-25T12:00:00Z"
    return {"id": comment_id, "body": body, "user": user, "created_at": stamp, "updated_at": stamp}


def test_metrics_count_only_valid_deduplicated_receipts_and_expose_signals():
    result_body = bridge.serialize_ckr6_result_comment(sufficient_result(), request_comment_id=500)
    capture = {"operation": "lesson-candidate", "repository": "Blummer92/agent-os", "issue_number": 3418,
               "status": "reusable-new", "reason_codes": [], "selected_lesson_ids": [], "canonical_github_refs": [],
               "lesson_proposal": {"core_identity": "abc"}, "notion_read_performed": False}
    comments = {3418: [
        _comment(501, result_body),
        _comment(502, loop.serialize_receipt_comment(receipt())),
        _comment(503, loop.serialize_receipt_comment(receipt())),  # duplicate
        _comment(504, loop.serialize_receipt_comment(receipt(disposition="skipped", reason_code="guidance-outdated"))),
        _comment(505, loop.serialize_receipt_comment(receipt(lesson_id="LL-7"))),  # not returned
        _comment(506, loop.serialize_receipt_comment(receipt(ckr6_result_comment_id=999))),  # unknown result
        _comment(507, bridge.serialize_ckr6_result_comment(capture, request_comment_id=1)),
        _comment(508, bridge.serialize_ckr6_result_comment(capture, request_comment_id=2)),
        _comment(509, "<!-- agent-os-lesson-receipt:v1 -->\n{broken"),
        _comment(510, "ordinary discussion"),
    ]}
    metrics = derive_lesson_metrics(comments)
    receipts = metrics["receipts"]
    # The applied/skipped pair for one receipt key conflicts, so the key is
    # quarantined: neither side counts, in either arrival order (F-03).
    assert receipts["valid"] == 0
    assert receipts["applied"] == {}
    assert receipts["duplicates_ignored"] == 1
    assert receipts["conflicting"] == 1
    assert receipts["invalid"] == {"receipt-lesson-not-returned-by-ckr6": 1, "receipt-result-not-found": 1}
    assert metrics["lessons_selected"] == 1 and len(metrics["selected_without_receipt"]) == 1
    assert metrics["lesson_candidates"] == {"reusable-new": 2}
    assert metrics["candidate_recurrences"] == 1
    assert metrics["malformed_markers"] == {"receipt": 1}
    assert metrics["causality_inferred"] is False
    assert metrics["schema_version"] == "2.0"
    assert "accountability" not in metrics
    json.dumps(metrics)


def test_metrics_report_selected_lessons_without_receipt_from_durable_results():
    result_body = bridge.serialize_ckr6_result_comment(sufficient_result((("LL-36", REVISION),)), request_comment_id=500)
    metrics = derive_lesson_metrics({1: [_comment(501, result_body)]})
    assert metrics["selected_without_receipt"] == [f"LL-36@{REVISION}"]


# ------------------------------------- live follow-up (#3418, 2026-10-09)

API_RECEIPT_REF = "https://api.github.com/repos/Blummer92/agent-os/issues/comments/6080491160"


def test_anchor_free_api_receipt_reference_is_accepted():
    parsed = loop.parse_refinement(refinement(receipt_refs=[API_RECEIPT_REF]))
    assert parsed["receipt_refs"] == (API_RECEIPT_REF,)
    for bad in ("https://api.github.com/repos/Other/repo/issues/comments/1",
                "https://api.github.com/repos/Blummer92/agent-os/issues/comments/x",
                "`" + RECEIPT_REF):
        with pytest.raises(ValueError):
            loop.parse_refinement(refinement(receipt_refs=[bad]))


def _main_result(monkeypatch, tmp_path, body, retrieval_required):
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({
        "repository": {"full_name": "Blummer92/agent-os"}, "issue": {"number": 3418},
        "comment": {"id": 6080494403, "body": body, "user": {"login": "Blummer92"}},
    }), encoding="utf-8")
    output = tmp_path / "result.json"
    read = reader([row()])

    def never_read(query):
        raise AssertionError("a rejected detail must not read")

    monkeypatch.setattr(bridge, "resolve_lesson_read_route",
                        lambda: type("Route", (), {"execute_read": staticmethod(never_read)})())
    monkeypatch.setattr("sys.argv", [
        "ckr6", "--phase", "execute", "--event", str(event_path), "--repository", "Blummer92/agent-os",
        "--allowed-actor", "Blummer92", "--output", str(output),
        "--retrieval-required", "true" if retrieval_required else "false",
    ])
    assert bridge.main() == 0
    return json.loads(output.read_text(encoding="utf-8")), read


def test_live_host_rewritten_refinement_returns_bounded_rejection(monkeypatch, tmp_path):
    # Exact failure shape of run 37927552170: the host inserted a backtick
    # before the #issuecomment receipt URL and appended its footer.
    detail = refinement()
    detail["receipt_refs"] = ["`" + RECEIPT_REF]
    body = bridge.COMMAND_PREFIX + json.dumps({
        "operation": "lesson-refinement", "repository": "Blummer92/agent-os", "issue_number": 3418,
        "task_reference": "#3418 live acceptance F", "refinement": detail,
    }) + "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_\n"
    result, _ = _main_result(monkeypatch, tmp_path, body, True)
    assert result["status"] == "rejected"
    assert result["reason_codes"] == ["envelope-rejected:refinement-receipt-refs-invalid"]
    assert result["revision_proposal"] is None and result["notion_read_performed"] is False
    assert "`" not in json.dumps(result)
    parsed = bridge.parse_ckr6_result_comment(bridge.serialize_ckr6_result_comment(result, request_comment_id=6080494403))
    assert parsed["operation"] == "lesson-refinement"


@pytest.mark.parametrize(("change", "code"), [
    ({"signal": "anything"}, "candidate-detail-invalid"),
    ({"source_reference": ""}, "field-invalid"),
    ({"reusable_rule_proven": "yes"}, "candidate-detail-invalid"),
])
def test_malformed_candidate_detail_returns_bounded_rejection(monkeypatch, tmp_path, change, code):
    body = bridge.COMMAND_PREFIX + json.dumps({
        "operation": "lesson-candidate", "repository": "Blummer92/agent-os", "issue_number": 3418,
        "task_reference": "#3418", "candidate": candidate(**change),
    })
    result, _ = _main_result(monkeypatch, tmp_path, body, False)
    assert (result["status"], result["reason_codes"]) == ("rejected", ["envelope-rejected:" + code])
    assert result["lesson_proposal"] is None


def test_4334_public_candidate_does_not_call_absent_trusted_reader():
    """Mutmut capture_lesson_candidate #105: host-only reader is optional."""
    result = loop.capture_lesson_candidate(candidate(), read_trusted_existing=None)
    assert result["status"] == "reusable-new"
    assert result["lesson_proposal"] is not None
    assert result["lesson_proposal"]["publication_review"]["verdict"] == "insufficient-evidence"
    assert result["lesson_proposal"]["publication_review"]["publication_authorized"] is False


@pytest.mark.parametrize("not_list", [(), {}, "invalid", None])
def test_4334_existing_row_parser_requires_exact_list_even_if_empty(not_list):
    """Mutmut _parse_existing_rows #1: tuple and mapping cannot claim a catalogue."""
    with pytest.raises(ValueError, match="bounded list"):
        loop._parse_existing_rows(not_list, 25)
    # A truly empty list is valid, but proves nothing about source completeness.
    assert loop._parse_existing_rows([], 25) == ()


def test_4334_existing_row_parser_accepts_exact_row_count_boundary():
    """Keep the list contract distinct from the inclusive count boundary."""
    assert loop._parse_existing_rows([], 0) == ()
    with pytest.raises(ValueError, match="bounded list"):
        loop._parse_existing_rows([{}], 0)


def test_4334_existing_summary_parser_preserves_every_review_field():
    entry = {
        "lesson_id": "LL-987",
        "source_revision": "2026-11-20T10:00:00.000Z",
        "title": "Historical lesson",
        "what_to_do_next_time": "Do the careful thing",
        "guardrail": "Require readback",
        "root_cause": "Forgot the independent comparison",
        "canonical_github_refs": ["https://github.com/Blummer92/agent-os/pull/4323"],
        "archived": True,
    }
    parsed, = loop._parse_existing_rows([entry], 1)
    assert parsed.lesson_id == entry["lesson_id"]
    assert parsed.source_revision == entry["source_revision"]
    assert parsed.title == entry["title"]
    assert parsed.what_to_do_next_time == entry["what_to_do_next_time"]
    assert parsed.guardrail == entry["guardrail"]
    assert parsed.root_cause == entry["root_cause"]
    assert parsed.canonical_github_refs == tuple(entry["canonical_github_refs"])
    assert parsed.archived is True


@pytest.mark.parametrize("invalid", [
    {}, {"unexpected": "value"}, [], "string", 1, None,
])
def test_4334_existing_summary_parser_refuses_malformed_entries(invalid):
    with pytest.raises((TypeError, ValueError), match="supported fields|existing lesson_id"):
        loop._parse_existing_rows([invalid], 1)


@pytest.mark.parametrize("value", [None, 0, 1, "false", [], {}])
def test_4334_existing_summary_parser_rejects_nonstrict_archived_flag(value):
    entry = {
        "lesson_id": "LL-987",
        "source_revision": "2026-11-20T10:00:00.000Z",
        "title": "Historical lesson",
        "what_to_do_next_time": "Do the careful thing",
        "guardrail": "Require readback",
        "archived": value,
    }
    with pytest.raises(ValueError, match="archived must be bool"):
        loop._parse_existing_rows([entry], 1)


@pytest.mark.parametrize("field,limit", [
    ("lesson_id", 16),
    ("source_revision", 40),
    ("title", 512),
    ("what_to_do_next_time", 512),
    ("guardrail", 512),
])
def test_4334_public_summary_fields_reject_over_limit_values(field, limit):
    entry = {
        "lesson_id": "LL-987",
        "source_revision": "2026-11-20T10:00:00.000Z",
        "title": "Historical lesson",
        "what_to_do_next_time": "Do the careful thing",
        "guardrail": "Require readback",
    }
    entry[field] = "X" * (limit + 1)
    with pytest.raises(ValueError, match="bounded non-empty text"):
        loop._parse_existing_rows([entry], 1)


def test_4334_trusted_only_1024_boundary_and_root_cause_are_preserved():
    entry = {
        "lesson_id": "LL-987",
        "source_revision": "2026-11-20T10:00:00.000Z",
        "title": "T" * 1024,
        "what_to_do_next_time": "N" * 1024,
        "guardrail": "G" * 1024,
        "root_cause": "R" * 1024,
    }
    parsed, = loop._parse_existing_rows([entry], 1, field_limit=1024)
    assert (parsed.title,parsed.what_to_do_next_time,parsed.guardrail,parsed.root_cause) == (
        "T" * 1024,"N" * 1024,"G" * 1024,"R" * 1024,
    )
    with pytest.raises(ValueError, match="bounded non-empty text"):
        loop._parse_existing_rows([entry], 1)


def test_4334_capture_preserves_reviewer_required_fields_and_never_grants_publication():
    proposal = loop.capture_lesson_candidate(candidate())["lesson_proposal"]
    assert isinstance(proposal["operation"], str) and proposal["operation"]
    assert proposal["canonical_github_refs"] == candidate()["canonical_github_refs"]
    assert proposal["evidence_refs"] == candidate()["evidence_refs"]
    assert proposal["owner_activation_required"] == ["Status", "Surface Before Work?"]
    assert proposal["activation_gaps"] == ["Area"]
    assert proposal["catalog_fields_over_limit"] == []
    assert proposal["publication_review"]["publication_authorized"] is False
    assert proposal["authority_created"] is False
    assert proposal["notion_write_performed"] is False


def test_4334_capture_has_complete_non_authorizing_review_contract():
    result = loop.capture_lesson_candidate(candidate())
    assert set(result) == {"status", "reason_codes", "lesson_proposal"}
    assert result["status"] == "reusable-new"
    proposal = result["lesson_proposal"]
    assert set(proposal) == {
        "operation", "lesson_identity", "core_identity", "proposed_recurrence_count",
        "severity", "canonical_github_refs", "evidence_refs",
        "surface_before_work_recommendation", "proposed_applicability_hints",
        "catalog_entry_draft", "catalog_ready", "activation_gaps",
        "owner_activation_required", "catalog_fields_over_limit",
        "publication_review", "authority_created", "notion_write_performed",
        "publication_authorized",
    }
    assert proposal["catalog_entry_draft"]["target_lesson_id"] is None
    draft = proposal["catalog_entry_draft"]["properties"]
    assert set(draft) == {"Lesson Learned", "What Happened", "What To Do Next Time",
                          "Guardrail", "Learning Type", "Source Link"}
    assert draft["What Happened"] == candidate()["what_happened"]
    assert proposal["owner_activation_required"] == ["Status", "Surface Before Work?"]
    assert proposal["activation_gaps"] == ["Area"]
    assert proposal["catalog_fields_over_limit"] == []
    assert proposal["catalog_ready"] is True
    assert proposal["publication_authorized"] is False
    assert proposal["authority_created"] is False
    assert proposal["notion_write_performed"] is False
    assert proposal["publication_review"]["publication_authorized"] is False


def test_4334_capture_uses_diagnosis_in_reviewable_what_happened():
    detail = candidate(root_cause_or_diagnosis="Missing independent readback")
    result = loop.capture_lesson_candidate(detail)
    draft = result["lesson_proposal"]["catalog_entry_draft"]["properties"]
    assert draft["What Happened"] == (
        detail["what_happened"] + " Diagnosis: Missing independent readback"
    )
    assert result["lesson_proposal"]["publication_authorized"] is False


def test_4334_unspecified_existing_archived_defaults_to_false():
    entry = {"lesson_id": "LL-987", "source_revision": REVISION,
             "title": "Unarchived lesson", "what_to_do_next_time": "Review evidence",
             "guardrail": "No implicit archive status"}
    parsed, = loop._parse_existing_rows([entry], 1)
    assert parsed.archived is False


@pytest.mark.parametrize("field,name", [
    ("lesson_id", "existing lesson_id"),
    ("source_revision", "existing source_revision"),
    ("title", "existing title"),
    ("what_to_do_next_time", "existing what_to_do_next_time"),
    ("guardrail", "existing guardrail"),
    ("root_cause", "existing root_cause"),
])
def test_4334_existing_parser_field_diagnostics_remain_specific(field, name):
    entry = {"lesson_id": "LL-987", "source_revision": REVISION,
             "title": "Known lesson", "what_to_do_next_time": "Review evidence",
             "guardrail": "No unchecked source"}
    entry[field] = 1
    with pytest.raises(ValueError) as exc:
        loop._parse_existing_rows([entry], 1)
    assert str(exc.value) == name + " must be bounded non-empty text"


def test_4334_existing_parser_refusal_diagnostics_remain_content_free():
    with pytest.raises(ValueError) as exc:
        loop._parse_existing_rows((), 25)
    assert str(exc.value) == "candidate existing_lessons must be a bounded list"
    with pytest.raises(ValueError) as exc:
        loop._parse_existing_rows([{"private": "sensitive"}], 25)
    assert str(exc.value) == "candidate existing_lessons entries must use supported fields"
    entry = {"lesson_id": "LL-987", "source_revision": REVISION,
             "title": "Known lesson", "what_to_do_next_time": "Review evidence",
             "guardrail": "No unchecked source", "archived": "false"}
    with pytest.raises(ValueError) as exc:
        loop._parse_existing_rows([entry], 1)
    assert str(exc.value) == "candidate existing_lessons archived must be bool"


def test_4334_existing_refs_have_distinct_bounded_list_failure():
    entry = {"lesson_id": "LL-987", "source_revision": REVISION,
             "title": "Known lesson", "what_to_do_next_time": "Review evidence",
             "guardrail": "No unchecked source", "canonical_github_refs": ("bad",)}
    with pytest.raises(ValueError) as exc:
        loop._parse_existing_rows([entry], 1)
    assert str(exc.value) == "existing canonical_github_refs must be a bounded list"


def test_4334_invalid_optional_diagnosis_has_finite_field_diagnostic():
    with pytest.raises(ValueError) as exc:
        loop.capture_lesson_candidate(candidate(root_cause_or_diagnosis=1))
    assert str(exc.value) == "root_cause_or_diagnosis must be bounded non-empty text"


def test_4334_caller_existing_evidence_remains_advisory_but_is_not_dropped():
    detail = candidate(root_cause_or_diagnosis="Missing independent readback")
    initial = loop.capture_lesson_candidate(detail)
    draft = initial["lesson_proposal"]["catalog_entry_draft"]["properties"]
    known = {
        "lesson_id": "LL-987", "source_revision": REVISION,
        "title": draft["Lesson Learned"],
        "what_to_do_next_time": draft["What To Do Next Time"],
        "guardrail": draft["Guardrail"],
        "root_cause": "Missing independent readback",
        "canonical_github_refs": [draft["Source Link"]],
    }
    baseline = loop.capture_lesson_candidate(detail)["lesson_proposal"]["publication_review"]
    assert baseline["verdict"] == "human-review"
    with_known = loop.capture_lesson_candidate({
        **detail, "existing_lessons": [known], "existing_set_complete": True,
    })["lesson_proposal"]
    review = with_known["publication_review"]
    assert review["matched_lesson_id"] == "LL-987"
    assert review["verdict"] in ("duplicate", "update-existing", "human-review")
    assert review["reason_codes"] != ["existing-set-incomplete"]
    assert with_known["publication_authorized"] is False


def test_4334_non_candidate_producer_result_never_flows_to_projection(monkeypatch):
    """A noncandidate disposition dominates even a synthetic retained observation."""
    from dataclasses import replace
    original = loop.normalize_learning_outcome
    def noncandidate_with_observation(outcome):
        result = original(outcome)
        assert result.observation is not None
        return replace(result, disposition=loop.ProducerDisposition.NOT_REUSABLE,
                       reason_codes=("producer-rejected",))
    monkeypatch.setattr(loop, "normalize_learning_outcome", noncandidate_with_observation)
    result = loop.capture_lesson_candidate(candidate())
    assert result == {"status": "non-reusable", "reason_codes": ["producer-rejected"],
                      "lesson_proposal": None}


def test_4334_skipped_projection_never_emits_catalogue_proposal(monkeypatch):
    """Reject an explicitly SKIP projection even if a record is accidentally present."""
    from dataclasses import replace
    original = loop.project_lesson_to_notion
    def skipped_with_record(learned, *, root_cause_or_diagnosis=None):
        real = original(learned, root_cause_or_diagnosis=root_cause_or_diagnosis)
        assert real.record is not None
        return replace(real, disposition=loop.ProjectionDisposition.SKIP,
                       reason_codes=("projection-rejected",))
    monkeypatch.setattr(loop, "project_lesson_to_notion", skipped_with_record)
    result = loop.capture_lesson_candidate(candidate())
    assert result["status"] == "reusable-new"
    assert result["reason_codes"][-1] == "projection-rejected"
    assert result["lesson_proposal"] is None
    assert set(result) == {"status", "reason_codes", "lesson_proposal"}


def test_4334_exact_512_char_draft_is_not_reported_over_budget():
    detail = candidate(what_happened="X" * 512)
    proposal = loop.capture_lesson_candidate(detail)["lesson_proposal"]
    assert proposal["catalog_entry_draft"]["properties"]["What Happened"] == "X" * 512
    assert proposal["catalog_fields_over_limit"] == []
    assert proposal["catalog_ready"] is True


def test_4334_reference_union_over_budget_remains_manual_review():
    """Do not silently normalize a bounded but collectively excessive hint set."""
    detail = candidate(
        future_use_hints=[f"future-use-{n}" for n in range(20)],
        affected_paths=[f"src/module-{n}.py" for n in range(20)],
    )
    result = loop.capture_lesson_candidate(detail)
    assert result == {
        "status": "manual-review",
        "reason_codes": ["ckr5-reference-budget-exceeded"],
        "lesson_proposal": None,
    }


def test_4334_supplied_diagnosis_must_reach_projection_reason_contract():
    detail = candidate(root_cause_or_diagnosis="Independent source readback was missing")
    with_cause = loop.capture_lesson_candidate(detail)
    without_cause = loop.capture_lesson_candidate(candidate())
    assert with_cause["lesson_proposal"] is not None
    assert without_cause["lesson_proposal"] is not None
    assert "root-cause-or-diagnosis-not-supplied" not in with_cause["reason_codes"]
    assert "root-cause-or-diagnosis-not-supplied" in without_cause["reason_codes"]
    assert with_cause["lesson_proposal"]["publication_authorized"] is False


def test_negative_stale_refinement_read_must_not_be_reported_as_no_notion_read(monkeypatch):
    """The receipt gate passes, then the known-ID lesson read discovers a stale revision."""
    _verified_receipt_route(monkeypatch, [row(revision="2026-10-09T00:00:00.000Z")])
    result = bridge.execute_envelope(
        _learning_envelope("lesson-refinement", "refinement", refinement()),
        retrieval_required=True,
    )
    assert result["status"] == "rejected"
    assert result["reason_codes"] == ["stale-lesson-revision"]
    assert result["revision_proposal"] is None
    assert result["notion_read_performed"] is True
    assert result["substantial_hypothesis_admissible"] is False
    assert result["mutation_admissible"] is False


def test_negative_optional_archive_default_cannot_mark_unarchived_history_archived():
    entry = {
        "lesson_id": "LL-987",
        "source_revision": REVISION,
        "title": "Review historical lesson",
        "what_to_do_next_time": "Verify provider evidence",
        "guardrail": "Preserve exact provenance",
    }
    parsed, = loop._parse_existing_rows([entry], 1)
    assert parsed.archived is False


def test_negative_diagnosis_loss_must_be_observable_in_review_reason_and_draft():
    detail = candidate(root_cause_or_diagnosis="An unchecked Notion response caused confusion")
    result = loop.capture_lesson_candidate(detail)
    assert result["status"] == "reusable-new"
    assert "root-cause-or-diagnosis-not-supplied" not in result["reason_codes"]
    assert result["lesson_proposal"]["catalog_entry_draft"]["properties"]["What Happened"].endswith(
        "Diagnosis: An unchecked Notion response caused confusion"
    )
    assert result["lesson_proposal"]["publication_authorized"] is False


def test_negative_review_only_candidate_must_not_lose_canonical_proposal_fields():
    result = loop.capture_lesson_candidate(candidate())
    assert result["status"] == "reusable-new"
    proposal = result["lesson_proposal"]
    assert proposal is not None
    assert set(proposal) == {
        "operation", "lesson_identity", "core_identity", "proposed_recurrence_count",
        "severity", "canonical_github_refs", "evidence_refs",
        "surface_before_work_recommendation", "proposed_applicability_hints",
        "catalog_entry_draft", "catalog_ready", "activation_gaps",
        "owner_activation_required", "catalog_fields_over_limit",
        "publication_review", "authority_created", "notion_write_performed",
        "publication_authorized",
    }
    assert proposal["authority_created"] is False
    assert proposal["notion_write_performed"] is False
    assert proposal["publication_authorized"] is False
    assert proposal["owner_activation_required"] == ["Status", "Surface Before Work?"]


# Negative-only mutation selection: ensure a rejection-focused suite cannot
# silently accept corrupted historical comparison fields or proposed metadata.
def _negative_known_lesson(**changes):
    entry = {
        "lesson_id": "LL-987", "source_revision": REVISION,
        "title": "Previously reviewed lesson",
        "what_to_do_next_time": "Verify the existing evidence",
        "guardrail": "Fail closed until the readback matches",
        "root_cause": "The original call lacked a verified readback",
        "canonical_github_refs": ["https://github.com/Blummer92/agent-os/issues/3092"],
        "archived": False,
    }
    entry.update(changes)
    return entry


@pytest.mark.parametrize(("field", "expected"), [
    ("lesson_id", "existing lesson_id"),
    ("source_revision", "existing source_revision"),
    ("title", "existing title"),
    ("what_to_do_next_time", "existing what_to_do_next_time"),
    ("guardrail", "existing guardrail"),
    ("root_cause", "existing root_cause"),
])
def test_negative_corrupt_existing_lesson_field_fails_with_exact_safe_reason(field, expected):
    entry = _negative_known_lesson(**{field: 33})
    with pytest.raises(ValueError) as caught:
        loop._parse_existing_rows([entry], 1)
    assert str(caught.value) == f"{expected} must be bounded non-empty text"


@pytest.mark.parametrize("field", ["title", "what_to_do_next_time", "guardrail"])
def test_negative_public_summary_cannot_elevate_513_char_guidance_to_trusted(field):
    entry = _negative_known_lesson(**{field: "X" * 513})
    with pytest.raises(ValueError, match=f"^existing {field} must be bounded non-empty text$"):
        loop._parse_existing_rows([entry], 1)
    trusted, = loop._parse_existing_rows([entry], 1, field_limit=1024)
    assert getattr(trusted, field) == "X" * 513


@pytest.mark.parametrize("invalid", [7, [], {"private": "opaque"}])
def test_negative_corrupt_existing_root_cause_fails_without_returning_private_value(invalid):
    with pytest.raises(ValueError) as caught:
        loop._parse_existing_rows([_negative_known_lesson(root_cause=invalid)], 1)
    assert str(caught.value) == "existing root_cause must be bounded non-empty text"


def test_negative_existing_diagnosis_evidence_is_not_dropped_from_duplicate_review():
    entry = _negative_known_lesson()
    parsed, = loop._parse_existing_rows([entry], 1)
    assert parsed.root_cause == entry["root_cause"]
    assert parsed.canonical_github_refs == tuple(entry["canonical_github_refs"])
    assert parsed.archived is False


@pytest.mark.parametrize("value", ["X" * 1024, "X" * 1025])
def test_negative_existing_diagnosis_limit_is_exact_and_bounded(value):
    entry = _negative_known_lesson(root_cause=value)
    if len(value) == 1024:
        parsed, = loop._parse_existing_rows([entry], 1)
        assert parsed.root_cause == value
    else:
        with pytest.raises(ValueError, match="^existing root_cause must be bounded non-empty text$"):
            loop._parse_existing_rows([entry], 1)


def test_negative_public_candidate_schema_and_values_remain_review_only():
    result = loop.capture_lesson_candidate(candidate())
    proposal = result["lesson_proposal"]
    draft = proposal["catalog_entry_draft"]
    assert set(draft) == {"target_lesson_id", "properties"}
    assert draft["target_lesson_id"] is None
    properties = draft["properties"]
    assert set(properties) == {
        "Lesson Learned", "What Happened", "What To Do Next Time",
        "Guardrail", "Learning Type", "Source Link",
    }
    assert properties["Lesson Learned"]
    assert properties["What To Do Next Time"] == candidate()["what_to_do_next_time"]
    assert properties["Guardrail"] == candidate()["guardrail"]
    assert properties["Learning Type"] == "Mistake"
    assert properties["Source Link"] == "https://github.com/Blummer92/agent-os/issues/3092"
    assert proposal["catalog_ready"] is True
    assert proposal["publication_authorized"] is False
    assert proposal["notion_write_performed"] is False
    assert proposal["authority_created"] is False


@pytest.mark.parametrize("missing", [
    {"guardrail": None}, {"what_to_do_next_time": None}, {"evidence_refs": []},
])
def test_negative_insufficient_candidate_does_not_become_reusable(missing):
    result = loop.capture_lesson_candidate(candidate(**missing))
    assert result["status"] == "insufficient-evidence"
    assert result["lesson_proposal"] is None


def test_negative_complete_trusted_snapshot_uses_1024_char_review_not_public_limit():
    existing = _negative_known_lesson(
        title="T" * 700,
        what_to_do_next_time="N" * 700,
        guardrail="G" * 700,
    )
    read_calls = []
    def protected_read():
        read_calls.append(True)
        return [existing], True
    result = loop.capture_lesson_candidate(candidate(), read_trusted_existing=protected_read)
    assert read_calls == [True]
    review = result["lesson_proposal"]["publication_review"]
    assert "existing-set-incomplete" not in review["reason_codes"]
    assert result["lesson_proposal"]["publication_authorized"] is False


def test_negative_caller_catalogue_without_trusted_reader_remains_advisory():
    known = _negative_known_lesson()
    result = loop.capture_lesson_candidate(candidate(
        existing_lessons=[known], existing_set_complete=True,
    ))
    proposal = result["lesson_proposal"]
    assert proposal is not None
    assert proposal["publication_review"]["publication_authorized"] is False
    assert proposal["authority_created"] is False


def test_negative_trusted_reader_cannot_invert_review_trust_argument():
    detail = candidate(root_cause_or_diagnosis="Missing independent readback")
    no_trusted = loop.capture_lesson_candidate(detail)
    trusted = loop.capture_lesson_candidate(
        detail, read_trusted_existing=lambda: ([], True),
    )
    assert no_trusted["lesson_proposal"]["publication_review"]["verdict"] == "human-review"
    assert "existing-set-incomplete" in no_trusted["lesson_proposal"]["publication_review"]["reason_codes"]
    assert trusted["lesson_proposal"]["publication_review"]["verdict"] == "no-lexical-match"
    assert "existing-set-incomplete" not in trusted["lesson_proposal"]["publication_review"]["reason_codes"]
    assert trusted["lesson_proposal"]["publication_authorized"] is False


def test_negative_archived_historical_evidence_cannot_be_downgraded_to_active():
    entry = _negative_known_lesson(archived=True)
    parsed, = loop._parse_existing_rows([entry], 1)
    assert parsed.archived is True
    assert parsed.lesson_id == "LL-987"


def _negative_exact_caller_duplicate(detail):
    draft = loop.capture_lesson_candidate(detail)["lesson_proposal"]["catalog_entry_draft"]["properties"]
    return _negative_known_lesson(
        title=draft["Lesson Learned"],
        what_to_do_next_time=draft["What To Do Next Time"],
        guardrail=draft["Guardrail"],
        root_cause=detail["root_cause_or_diagnosis"],
        canonical_github_refs=[draft["Source Link"]],
    )


def test_negative_no_trusted_reader_keeps_bounded_caller_duplicate_evidence():
    """An absent trusted reader must not silently discard the caller's prior match."""
    detail = candidate(root_cause_or_diagnosis="Missing independent readback")
    existing = _negative_exact_caller_duplicate(detail)
    result = loop.capture_lesson_candidate({
        **detail, "existing_lessons": [existing], "existing_set_complete": True,
    })
    review = result["lesson_proposal"]["publication_review"]
    assert review["matched_lesson_id"] == "LL-987"
    assert review["verdict"] in ("duplicate", "update-existing", "human-review")
    assert "existing-set-incomplete" not in review["reason_codes"]
    assert result["lesson_proposal"]["publication_authorized"] is False


def test_negative_trusted_reader_ignores_caller_supplied_duplicate_even_if_complete():
    """Caller completeness cannot replace the host's canonical empty snapshot."""
    detail = candidate(root_cause_or_diagnosis="Missing independent readback")
    existing = _negative_exact_caller_duplicate(detail)
    called = []
    def host_read():
        called.append(True)
        return [], True
    result = loop.capture_lesson_candidate({
        **detail, "existing_lessons": [existing], "existing_set_complete": True,
    }, read_trusted_existing=host_read)
    review = result["lesson_proposal"]["publication_review"]
    assert called == [True]
    assert review["matched_lesson_id"] is None
    assert review["verdict"] == "no-lexical-match"
    assert "existing-set-incomplete" not in review["reason_codes"]
    assert result["lesson_proposal"]["publication_authorized"] is False


def test_negative_trusted_catalogue_budget_cannot_fall_back_to_public_25_row_cap():
    """The host's 2,000-row comparison scope is not the caller's 25-row scope."""
    detail = candidate(root_cause_or_diagnosis="Missing independent readback")
    historical = [
        _negative_known_lesson(
            lesson_id=f"LL-{3000 + i}",
            title=f"Unrelated historical lesson {i}",
            what_to_do_next_time="Keep unrelated systems isolated from the review route.",
            guardrail="Never bypass separate traffic admission and provenance checks.",
            canonical_github_refs=[],
        )
        for i in range(26)
    ]
    called = []
    def host_read():
        called.append(True)
        return historical, True
    result = loop.capture_lesson_candidate(detail, read_trusted_existing=host_read)
    review = result["lesson_proposal"]["publication_review"]
    assert called == [True]
    assert "existing-lesson-budget-exceeded" not in review["reason_codes"]
    assert "existing-set-incomplete" not in review["reason_codes"]
    assert review["verdict"] == "no-lexical-match"
    assert result["lesson_proposal"]["publication_authorized"] is False


def test_negative_incomplete_trusted_catalogue_overrides_caller_asserted_complete_match():
    """Mutmut capture_lesson_candidate #7: untrusted evidence cannot certify
    novelty or duplicate status after an incomplete protected read.
    """
    detail = candidate(root_cause_or_diagnosis="Missing independent readback")
    caller_match = _negative_exact_caller_duplicate(detail)
    calls = []
    def incomplete_host_read():
        calls.append(True)
        return [], False
    result = loop.capture_lesson_candidate({
        **detail,
        "existing_lessons": [caller_match],
        "existing_set_complete": True,
    }, read_trusted_existing=incomplete_host_read)
    review = result["lesson_proposal"]["publication_review"]
    assert calls == [True]
    assert review["verdict"] == "human-review"
    assert review["reason_codes"] == ["existing-set-incomplete"]
    assert review["matched_lesson_id"] is None
    assert review["publication_authorized"] is False
    assert result["lesson_proposal"]["publication_authorized"] is False


@pytest.mark.parametrize("result_shape", [
    {"has_more": True, "next_cursor": "continuation"},
    {"has_more": True, "next_cursor": None},
    {"has_more": False, "next_cursor": "unexpected-continuation"},
    {"has_more": "false", "next_cursor": None},
])
def test_refinement_refuses_partial_lesson_reads_before_enrichment(monkeypatch, result_shape):
    def no_enrichment(*_args, **_kwargs):
        raise AssertionError("partial lesson read must never reach CKR7")

    monkeypatch.setattr(loop, "evaluate_lesson_enrichment", no_enrichment)
    fetch = rf.fetch_from(rf.verified_chain())
    read = lambda _query: {"results": [row()], **result_shape}
    result = loop.propose_lesson_refinement(refinement(), read, fetch_comment=fetch)
    assert (result["status"], result["reason_codes"], result["revision_proposal"]) == (
        "manual-review", ["lesson-read-incomplete"], None,
    )
    assert result["notion_read_performed"] is True


def test_refinement_refuses_six_rows_in_single_canonical_five_row_page(monkeypatch):
    monkeypatch.setattr(
        loop, "evaluate_lesson_enrichment",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("over-budget read must not reach CKR7")
        ),
    )
    fetch = rf.fetch_from(rf.verified_chain())
    read = lambda _query: {"results": [row()] + [row(number=n) for n in range(1, 6)],
                           "has_more": False, "next_cursor": None}
    result = loop.propose_lesson_refinement(refinement(), read, fetch_comment=fetch)
    assert result["reason_codes"] == ["lesson-read-incomplete"]
    assert result["revision_proposal"] is None


@pytest.mark.parametrize("source", [
    "A" * 513,
    "A" * 512 + "B",
])
def test_refinement_what_happened_never_truncates_private_source(source):
    lesson = row()
    lesson["properties"]["What Happened"] = _rt(source)
    assert loop._what_happened(lesson) is None


def test_refinement_what_happened_refuses_malformed_segments_instead_of_omitting():
    lesson = row()
    lesson["properties"]["What Happened"] = {
        "type": "rich_text", "rich_text": [{"plain_text": "Valid "}, {"bad": True}],
    }
    assert loop._what_happened(lesson) is None


def test_refinement_what_happened_retains_exact_512_byte_legacy_bound():
    lesson = row()
    lesson["properties"]["What Happened"] = _rt("A" * 512)
    assert loop._what_happened(lesson) == "A" * 512
