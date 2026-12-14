"""CKR6 P2 source and review-context regression: no authority or external writes."""
from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate, CodingKnowledgeRequest, KnowledgeCurrentness,
)
from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge
from scripts.agent_os_issue_acceptance.parse_pr import parse_linked_issue_result


PAGE_ID = "0123456789abcdef0123456789abcdef"
HEAD = "a" * 40
BASE = "b" * 40


def projection(**changes):
    result = {
        "pr": 4286, "issue": 4309, "head": HEAD, "base": BASE, "request": 77,
        "anchors": [], "sources": {},
    }
    result.update(changes)
    return result


def payload():
    return {
        "operation": "issue-start", "repository": "Blummer92/agent-os",
        "status": "sufficient", "issue_number": 4286,
        "selected_lesson_ids": ["LL-15"],
        "selected_lessons": [{
            "lesson_id": "LL-15",
            "selection_reason_codes": ["applicability-evidence-text-match"],
        }],
        "request_comment_id": 77,
    }


@pytest.mark.parametrize(("url", "expected"), [
    (f"https://www.notion.so/Parser-guide-{PAGE_ID}", "verified"),
    (f"https://notion.so/Parser-guide-{PAGE_ID}?pvs=4", "verified"),
    (f"https://www.notion.so/{PAGE_ID}", "verified"),
    (f"https://www.notion.com/team/Parser-guide-{PAGE_ID}?pvs=2", "verified"),
    (f"https://www.notion.so/Parser-guide-{'f'*32}", "url-id-mismatch"),
    ("https://example.org/" + PAGE_ID, "url-shape-unsupported"),
    ("https://www.notion.so/" + PAGE_ID + "?callback=https://evil.example", "url-shape-unsupported"),
    (None, "url-unavailable"),
])
def test_notion_page_requires_matching_page_id_and_finite_diagnostic(url, expected):
    row = {"object": "page", "id": PAGE_ID, "url": url}
    link, status = evidence._original_notion_link_status([row])
    assert status == expected
    assert link == (f"https://www.notion.so/{PAGE_ID}" if status == "verified" else None)
    assert "example.org" not in status
    assert PAGE_ID not in status


@pytest.mark.parametrize(("rows", "reason"), [
    ([], "row-unavailable"),
    ([{"object": "page", "url": f"https://www.notion.so/{PAGE_ID}"}], "page-id-unavailable"),
    ([{"object": "page"}, {"object": "page"}], "row-nonunique"),
])
def test_notion_missing_identity_never_constructs_unverified_url(rows, reason):
    assert evidence._original_notion_link_status(rows) == (None, reason)


@pytest.mark.parametrize("state", [
    {"archived": True},
    {"in_trash": True},
    {"archived": "false"},
    {"in_trash": None},
])
def test_inactive_or_malformed_notion_page_never_claims_verified_source(state):
    row = {"object": "page", "id": PAGE_ID, "url": f"https://www.notion.so/{PAGE_ID}", **state}
    assert evidence._original_notion_link_status([row]) == (None, "selection-row-unverified")
    assert evidence._original_notion_link([row]) is None


def test_non_closing_part_of_context_is_display_only_without_resolving_closure():
    parsed = parse_linked_issue_result("Part of #4309")
    assert evidence._report_only_parent_context(parsed, 4309) == 4309
    assert evidence._report_only_parent_context(parsed, 4310) is None
    assert parsed.issue_number is None


@pytest.mark.parametrize("body", [
    "Part of #4309\nPart of #4310",
    "Part of #4309\nFixes #4310",
    "Part of #4309\nNon-closing: #4309, #4310",
    "Part of Blummer92/other#4309",
    "Fixes #4309\nNon-closing: #4309",
])
def test_non_closing_context_fails_closed_for_ambiguous_or_authorizing_claims(body):
    assert evidence._report_only_parent_context(parse_linked_issue_result(body), 4309) is None


def test_match_basis_reports_only_bounded_task_signal_not_private_case():
    request = CodingKnowledgeRequest(
        task_reference="Inspect PR #4286", capability_keywords=("reuse existing validator PRIVATE_SENTINEL",),
    )
    candidate = CodingKnowledgeCandidate(
        knowledge_id="LL-15", source_system="notion", source_revision="2026-12-10T14:04:00.000Z",
        currentness=KnowledgeCurrentness.CURRENT, name="Private source lesson",
        ecosystem="python", library_name=None, capability_kind="validation",
        applicability_cases=("Apply when new work could duplicate an existing parser or validator",),
    )
    basis = evidence._public_match_basis(request, candidate)
    assert basis is not None and basis["case"] == 1
    assert "PRIVATE_SENTINEL" not in str(basis)
    assert set(basis) == {"case", "tokens"}
    assert basis["tokens"] == ["existing", "validator"]
    assert "duplicate" not in str(basis)
    assert evidence._public_match_basis(
        CodingKnowledgeRequest(task_reference="Unrelated", capability_keywords=("foo bar",)),
        candidate,
    ) is None


class Comparison:
    def __init__(self, rows, *, truncated=False):
        self.rows = rows
        self.truncated = truncated
        self.calls = 0

    def read_base_comparison(self, base, head):
        self.calls += 1
        assert (base, head) == (BASE, HEAD)
        return {"files": self.rows, "truncated": self.truncated}


def test_changed_review_targets_are_exact_bound_and_not_code_matches():
    rows = [
        {"filename": "pkg/parser.py", "status": "modified"},
        {"filename": "pkg/unrelated.py", "status": "modified"},
        {"filename": "pkg/validator.py", "status": "added"},
    ]
    github = Comparison(rows)
    assert evidence._changed_review_targets(
        github, BASE, HEAD, ("pkg/validator.py", "pkg/parser.py", "pkg/absent.py")
    ) == ["pkg/parser.py", "pkg/validator.py"]
    assert evidence._changed_review_targets(
        github, BASE, HEAD, ("pkg/parser.py",)
    ) == ["pkg/parser.py"]
    incomplete = Comparison(rows, truncated=True)
    assert evidence._changed_review_targets(incomplete, BASE, HEAD, ("pkg/parser.py",)) == []
    assert evidence._changed_review_targets(github, BASE, HEAD, ()) == []


def test_card_displays_bounded_relevance_and_targets_without_false_line_match():
    proj = projection(
        source_status={"LL-15": "url-shape-unsupported"},
        match_basis={"LL-15": {"case": 1, "tokens": ["existing", "validator"]}},
        review_targets=["pkg/parser.py"],
    )
    evidence.validate_projection(proj, payload())
    card = bridge._result_card(payload(), projection=proj, extended=True)
    assert "Task capability" in card and "existing, validator" in card
    assert "case 1" in card
    assert "lexical relevance hypothesis" in card
    assert "Original lesson link was not verified (url-shape-unsupported)" in card
    assert "Exact-head changed-file review targets" in card
    assert f"/blob/{HEAD}/pkg/parser.py" in card
    assert "No changed code line has been verified" in card
    assert "Private guidance delivery:" in card
    assert "Lesson application:" in card
    assert "private source lesson" not in card.lower()
    assert "APPROVED" not in card


@pytest.mark.parametrize("unsafe", [
    {"case": 0, "tokens": ["existing", "validator"]},
    {"case": 1, "hint": "PRIVATE_SENTINEL", "tokens": ["existing", "validator"]},
    {"case": 1, "tokens": ["<script>", "validator"]},
    {"case": 1, "tokens": ["existing", "existing"]},
    {"case": 1, "tokens": [["existing"], "validator"]},
])
def test_public_match_basis_rejects_unverified_or_private_data(unsafe):
    proj = projection(match_basis={"LL-15": unsafe})
    with pytest.raises(ValueError, match="match context"):
        evidence.validate_projection(proj, payload())


@pytest.mark.parametrize("unsafe", [
    ["pkg/../secret.py"],
    ["pkg/parser.py", "pkg/parser.py"],
    ["pkg/z.py", "pkg/a.py"],
    ["pkg/z.py"] * 7,
])
def test_untrustworthy_review_targets_are_not_rendered(unsafe):
    proj = projection(review_targets=unsafe)
    with pytest.raises(ValueError, match="review targets"):
        evidence.validate_projection(proj, payload())


def test_card_source_diagnostics_are_finite_and_bound_to_selected_lesson():
    with pytest.raises(ValueError, match="source diagnostics"):
        evidence.validate_projection(projection(source_status={"LL-999": "verified"}), payload())
    with pytest.raises(ValueError, match="source diagnostics"):
        evidence.validate_projection(projection(source_status={"LL-15": "https://notion.so/private"}), payload())


def test_missing_projection_is_explicitly_not_delivery_or_application_proof():
    card = bridge._result_card(payload(), extended=True)
    assert "No changed code line has been verified" in card
    assert "Private guidance delivery:" in card
    assert "Not verified" in card


def test_extended_card_stays_explicit_and_preserves_the_receipt():
    result = payload()
    result.pop("request_comment_id")
    proj = projection(
        source_status={"LL-15": "url-unavailable"},
        match_basis={"LL-15": {"case": 1, "tokens": ["existing", "validator"]}},
        review_targets=[".github/workflows/example.yml"],
    )
    bare = bridge.serialize_ckr6_result_comment(result, request_comment_id=77)
    historical = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=77, presentation_card=True, card_projection=proj,
    )
    extended = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=77, presentation_card=True, card_projection=proj, extended_card=True,
    )
    assert "card-data:v4 " in historical
    historical_evidence = json.loads(base64.b64decode(historical.splitlines()[2].split()[-2]))
    assert not evidence.EXTENDED_PROJECTION_FIELDS.intersection(historical_evidence)
    assert "card-data:v5 " in extended and "Exact-head changed-file review targets" in extended
    assert bridge.parse_ckr6_result_comment(bare) == bridge.parse_ckr6_result_comment(historical)
    assert bridge.parse_ckr6_result_comment(extended) == bridge.parse_ckr6_result_comment(bare)
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(extended.replace("v5 ", "v4 ", 1))
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(extended.replace("case 1.", "case 2.", 1))


def test_review_targets_support_changed_workflow_files_but_not_duplicate_records():
    path = ".github/workflows/example.yml"
    row = {"filename": path, "status": "modified"}
    assert evidence._changed_review_targets(Comparison([row]), BASE, HEAD, (path,)) == [path]
    assert evidence._changed_review_targets(Comparison([row, row]), BASE, HEAD, (path,)) == []
    assert evidence._changed_review_targets(Comparison([{"filename": [], "status": "modified"}]), BASE, HEAD, (path,)) == []


def test_public_basis_requires_the_selected_text_reason():
    result = payload()
    result["selected_lessons"][0]["selection_reason_codes"] = ["target-path-match"]
    with pytest.raises(ValueError, match="match context"):
        evidence.validate_projection(
            projection(match_basis={"LL-15": {"case": 1, "tokens": ["existing", "validator"]}}),
            result,
        )


def test_currency_requires_original_request_hints(monkeypatch):
    path = ".github/workflows/example.yml"
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: projection())
    github = Comparison([{"filename": path, "status": "modified"}])
    proj = projection(
        review_targets=[path],
        match_basis={"LL-15": {"case": 1, "tokens": ["existing", "validator"]}},
    )
    make = lambda hints, keywords: SimpleNamespace(target_path_hints=hints, capability_keywords=keywords)
    assert evidence.projection_is_current({}, make((path,), ("existing validator",)), proj, github)
    assert not evidence.projection_is_current({}, make((), ("existing validator",)), proj, github)
    assert not evidence.projection_is_current({}, make((path,), ("existing", "validator")), proj, github)
    github.truncated = True
    assert not evidence.projection_is_current({}, make((path,), ("existing validator",)), proj, github)


def test_v4_card_is_byte_compatible_with_pre_extension_writer():
    from hashlib import sha256

    # Captured from the pre-extension writer at c6eb625 for this synthetic,
    # single-selection input. Compare whole bytes, not a same-code round trip.
    result = payload()
    result.pop("request_comment_id")
    for evidence_value, digest in (
        (None, "4cda9bd499c40a3ba1be4c53edb8b52c8b40f8edb51eac2d15881b73b1fb490f"),
        (projection(), "e7ab50f0ddde07ce608025a0ba61afa3b481733f43cd0482f1b6fc2437fe1d2b"),
    ):
        body = bridge.serialize_ckr6_result_comment(
            result, request_comment_id=77, presentation_card=True, card_projection=evidence_value,
        )
        assert sha256(body.encode()).hexdigest() == digest
        assert bridge.parse_ckr6_result_comment(body) == payload()


def test_execute_projection_reaches_posted_receipt_without_changing_selection(tmp_path, monkeypatch):
    import io
    import sys
    import urllib.request

    path = ".github/workflows/example.yml"
    hint = "reuse existing validator PRIVATE_SENTINEL"
    request_event = {
        "repository": {"full_name": "Blummer92/agent-os"},
        "issue": {"number": 4286, "pull_request": {}},
        "comment": {
            "id": 77, "user": {"login": "Blummer92"},
            "body": bridge.COMMAND_PREFIX + json.dumps({
                "operation": "issue-start", "repository": "Blummer92/agent-os",
                "issue_number": 4286, "task_reference": "Review PR #4286",
                "capability_keywords": [hint], "target_path_hints": [path],
            }),
        },
    }
    candidate = CodingKnowledgeCandidate(
        knowledge_id="LL-15", source_system="notion", source_revision="2026-12-10T14:04:00.000Z",
        currentness=KnowledgeCurrentness.CURRENT, name="Private source lesson",
        ecosystem="python", library_name=None, capability_kind="validation",
        applicability_cases=("Apply when new work could duplicate an existing parser or validator",),
    )
    result_data = payload()
    result_data.pop("request_comment_id")
    rows = [{"object": "page", "id": PAGE_ID, "url": f"https://notion.so/Private-title-{PAGE_ID}?pvs=4"}]
    github = Comparison([{"filename": path, "status": "modified"}])
    monkeypatch.setattr(evidence, "github_reader", lambda *_: github)
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: projection())
    # Only the lesson source/verification ports are mocked; the exact CLI,
    # projector, evaluator, currency check, serializer and decoder run.
    monkeypatch.setattr(bridge, "execute_envelope", lambda *_a, **_k: result_data)
    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=object()))
    monkeypatch.setattr(evidence, "selection_from_verified_result", lambda _: [SimpleNamespace(lesson_id="LL-15")])
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda _: lambda _id: rows)
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *_: None)
    monkeypatch.setattr(evidence, "validate_selected_lesson_rows", lambda *_: SimpleNamespace(canonical_github_refs=()))
    monkeypatch.setattr(evidence, "_as_selection_candidate", lambda _: candidate)
    monkeypatch.setattr(bridge, "_existing_result_comment", lambda *_: None)
    monkeypatch.setenv("GITHUB_TOKEN", "fake-inert-test-token")
    posted = []

    def capture(request, **_kwargs):
        assert request.method == "POST"
        posted.append(json.loads(request.data)["body"])
        return io.BytesIO(b'{"id": 99}')

    monkeypatch.setattr(urllib.request, "urlopen", capture)
    event, result_file, projection_file = [tmp_path / name for name in ("event", "result", "projection")]
    event.write_text(json.dumps(request_event))
    args = ["bridge", "--event", str(event), "--repository", "Blummer92/agent-os"]
    monkeypatch.setattr(sys, "argv", args + [
        "--phase", "execute", "--retrieval-required", "true", "--output", str(result_file),
        "--card-evidence", str(projection_file),
    ])
    assert bridge.main() == 0
    assert json.loads(result_file.read_text()) == result_data
    captured_projection = json.loads(projection_file.read_text())
    assert captured_projection["source_status"] == {"LL-15": "verified"}
    assert captured_projection["review_targets"] == [path]
    assert "PRIVATE_SENTINEL" not in projection_file.read_text()
    postback = args + ["--phase", "postback", "--result", str(result_file), "--card-evidence", str(projection_file)]
    monkeypatch.setattr(sys, "argv", postback + ["--result-card", "--extended-result-card"])
    assert bridge.main() == 0
    assert len(posted) == 1
    card = posted[0]
    assert bridge.parse_ckr6_result_comment(card) == payload()
    assert f"https://www.notion.so/{PAGE_ID}" in card
    assert "existing, validator" in card and path in card
    assert "No changed code line has been verified" in card
    assert "Private-title" not in card and "PRIVATE_SENTINEL" not in card
    monkeypatch.setattr(sys, "argv", postback)
    assert bridge.main() == 0
    assert "card-data:" not in posted[1]
    assert bridge.parse_ckr6_result_comment(posted[1]) == payload()
@pytest.mark.parametrize(("status", "sources"), [
    ("verified", {}),
    ("url-id-mismatch", {"LL-15": [f"https://www.notion.so/{PAGE_ID}"]}),
])
def test_source_diagnostic_cannot_disagree_with_public_verified_link(status, sources):
    with pytest.raises(ValueError, match="source diagnostics"):
        evidence.validate_projection(
            projection(source_status={"LL-15": status}, sources=sources), payload(),
        )


def test_verified_original_link_and_diagnostic_agree_without_private_text():
    value = projection(
        source_status={"LL-15": "verified"},
        sources={"LL-15": [f"https://www.notion.so/{PAGE_ID}"]},
    )
    assert evidence.validate_projection(value, payload()) is value
    lines = evidence.render_locations("Blummer92/agent-os", value, ["LL-15"])
    assert f"https://www.notion.so/{PAGE_ID}" in "\n".join(lines)


def test_no_selection_cannot_claim_source_or_review_context():
    no_match = {**payload(), "status": "not-needed", "selected_lesson_ids": []}
    with pytest.raises(ValueError, match="requires a selection"):
        evidence.validate_projection(
            projection(review_targets=["pkg/parser.py"]), no_match,
        )


def test_unavailable_optional_compare_does_not_invalidate_source_evidence(monkeypatch):
    class Unavailable:
        def read_base_comparison(self, *_):
            raise RuntimeError("PRIVATE_COMPARE_DETAIL")

    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: projection())
    monkeypatch.setattr(evidence, "selection_from_verified_result", lambda _: [SimpleNamespace(lesson_id="LL-15")])
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda _: lambda _id: [
        {"object": "page", "id": PAGE_ID, "url": f"https://www.notion.so/{PAGE_ID}"},
    ])
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *_: None)
    monkeypatch.setattr(evidence, "validate_selected_lesson_rows", lambda *_: SimpleNamespace(canonical_github_refs=()))
    candidate = SimpleNamespace(applicability_cases=())
    monkeypatch.setattr(evidence, "_as_selection_candidate", lambda _: candidate)
    result = payload()
    result["selected_lessons"][0]["selection_reason_codes"] = ["target-path-match"]
    request = SimpleNamespace(target_path_hints=("pkg/parser.py",))
    projected = evidence.build_projection({}, None, request, result, Unavailable(), object())
    assert projected["review_targets"] == []
    assert projected["sources"] == {"LL-15": [f"https://www.notion.so/{PAGE_ID}"]}
    def refuse(*_args):
        raise evidence.DeliveryRefused("PRIVATE_SOURCE_DETAIL")
    monkeypatch.setattr(evidence, "resolve_guidance", refuse)
    with pytest.raises(evidence.DeliveryRefused, match="PRIVATE_SOURCE_DETAIL"):
        evidence.build_projection({}, None, request, result, Unavailable(), object())
    projected = evidence.build_projection(
        {}, None, request, result, Unavailable(), object(),
        allow_unverified_rows=True,
    )
    assert projected["sources"] == {}
    assert projected["source_status"] == {"LL-15": "selection-row-unverified"}
    assert "PRIVATE_" not in str(projected)
