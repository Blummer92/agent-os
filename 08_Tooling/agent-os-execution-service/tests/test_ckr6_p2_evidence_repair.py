"""CKR6 P2 source and review-context regression: no authority or external writes."""
from __future__ import annotations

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
        task_reference="Inspect PR #4286", capability_keywords=("reuse existing validator",),
    )
    candidate = CodingKnowledgeCandidate(
        knowledge_id="LL-15", source_system="notion", source_revision="2026-12-10T14:04:00.000Z",
        currentness=KnowledgeCurrentness.CURRENT, name="Private source lesson",
        ecosystem="python", library_name=None, capability_kind="validation",
        applicability_cases=("Apply when new work could duplicate an existing parser or validator",),
    )
    basis = evidence._public_match_basis(request, candidate)
    assert basis is not None and basis["case"] == 1
    assert basis["hint"] == "reuse existing validator"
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
        match_basis={"LL-15": {"case": 1, "hint": "reuse existing validator",
                               "tokens": ["existing", "validator"]}},
        review_targets=["pkg/parser.py"],
    )
    evidence.validate_projection(proj, payload())
    card = bridge._result_card(payload(), projection=proj)
    assert "Task capability" in card and "reuse existing validator" in card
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
    {"case": 0, "hint": "reuse existing validator", "tokens": ["existing", "validator"]},
    {"case": 1, "hint": "reuse existing validator", "tokens": ["private", "validator"]},
    {"case": 1, "hint": "<script>alert(1)</script>", "tokens": ["existing", "validator"]},
    {"case": 1, "hint": "reuse existing validator", "tokens": ["existing", "existing"]},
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
    card = bridge._result_card(payload())
    assert "No changed code line has been verified" in card
    assert "Private guidance delivery:" in card
    assert "Not verified" in card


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
