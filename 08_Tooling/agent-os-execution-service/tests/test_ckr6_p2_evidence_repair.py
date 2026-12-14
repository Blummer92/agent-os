"""Focused CKR6 P2 integration regressions on the current signed v6 architecture."""

from __future__ import annotations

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


def payload():
    return {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "status": "sufficient",
        "issue_number": 4286,
        "selected_lesson_ids": ["LL-15"],
        "selected_lessons": [{
            "lesson_id": "LL-15",
            "selection_reason_codes": ["applicability-evidence-text-match"],
        }],
        "request_comment_id": 77,
    }


def projected(**overrides):
    value = {
        "pr": 4286,
        "issue": 4309,
        "head": HEAD,
        "base": BASE,
        "request": 77,
        "anchors": [],
        "sources": {},
        "readback": {"LL-15": "url-unavailable"},
        "match_basis": {"LL-15": {"case": 1, "tokens": ["existing", "validator"]}},
        "review_targets": ["pkg/parser.py"],
    }
    value.update(overrides)
    return value


def signed(**overrides):
    return evidence.seal_source_projection(projected(**overrides), payload(), "inert-test-token")


class Comparison:
    def __init__(self, files=None, *, truncated=False):
        self.files = files if files is not None else [{"filename": "pkg/parser.py", "status": "modified"}]
        self.truncated = truncated

    def read_base_comparison(self, base, head):
        assert (base, head) == (BASE, HEAD)
        return {"files": self.files, "truncated": self.truncated}


@pytest.mark.parametrize("state", [
    {"archived": True}, {"in_trash": True},
    {"archived": "false"}, {"in_trash": None},
])
def test_inactive_page_never_becomes_verified_source(state):
    page = {"object": "page", "id": PAGE_ID, "url": f"https://www.notion.so/{PAGE_ID}", **state}
    assert evidence._original_notion_link([page]) is None


@pytest.mark.parametrize(("url", "verified"), [
    (f"https://www.notion.so/{PAGE_ID}", True),
    (f"https://app.notion.com/p/{PAGE_ID}", True),
    (f"https://www.notion.so/{'f'*32}", False),
    ("https://evil.example/" + PAGE_ID, False),
    (f"https://www.notion.so/{PAGE_ID}?callback=evil", False),
])
def test_original_notion_url_requires_identity_and_allowlisted_shape(url, verified):
    page = {"object": "page", "id": PAGE_ID, "url": url}
    expected = f"https://www.notion.so/{PAGE_ID}" if verified else None
    assert evidence._original_notion_link([page]) == expected


def test_part_of_is_readonly_scope_not_closure():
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
def test_conflicting_or_cross_repo_issue_context_stays_denied(body):
    assert evidence._report_only_parent_context(parse_linked_issue_result(body), 4309) is None


def test_review_target_exact_head_compares_without_claiming_code_match():
    targets = evidence._changed_review_targets(
        Comparison([
            {"filename": "pkg/parser.py", "status": "modified"},
            {"filename": "pkg/validator.py", "status": "added"},
            {"filename": "pkg/other.py", "status": "modified"},
        ]),
        BASE, HEAD, ("pkg/parser.py", "pkg/validator.py", "pkg/absent.py"),
    )
    assert targets == ["pkg/parser.py", "pkg/validator.py"]
    assert evidence._changed_review_targets(
        Comparison(truncated=True), BASE, HEAD, ("pkg/parser.py",),
    ) == []
    assert evidence._changed_review_targets(
        Comparison([{"filename": "pkg/parser.py", "status": "modified"}] * 2),
        BASE, HEAD, ("pkg/parser.py",),
    ) == []


def test_public_match_basis_comes_from_task_hints_not_private_lesson_text():
    request = CodingKnowledgeRequest(
        task_reference="Review PR #4286",
        capability_keywords=("reuse existing validator PRIVATE_SENTINEL",),
    )
    candidate = CodingKnowledgeCandidate(
        knowledge_id="LL-15", source_system="notion",
        source_revision="2026-12-10T14:04:00.000Z",
        currentness=KnowledgeCurrentness.CURRENT, name="Private source lesson",
        ecosystem="python", library_name=None, capability_kind="validation",
        applicability_cases=("Apply when new work could duplicate an existing parser or validator",),
    )
    assert evidence._public_match_basis(request, candidate) == {
        "case": 1, "tokens": ["existing", "validator"],
    }


def test_v6_signed_context_preserves_receipt_and_renders_bounded_evidence():
    value = signed()
    assert evidence.verify_source_projection(value, payload(), "inert-test-token")
    result = payload()
    result.pop("request_comment_id")
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=77, presentation_card=True, card_projection=value,
    )
    assert "card-data:v6 " in card
    assert bridge.parse_ckr6_result_comment(card) == payload()
    assert "existing, validator" in card
    assert "case 1" in card
    assert "Exact-head changed-file review targets" in card
    assert f"/blob/{HEAD}/pkg/parser.py" in card
    assert "not proven lesson matches" in card
    assert "PRIVATE_SENTINEL" not in card


@pytest.mark.parametrize("invalid", [
    {"match_basis": {"LL-15": {"case": 0, "tokens": ["existing", "validator"]}}},
    {"match_basis": {"LL-15": {"case": 1, "tokens": ["<script>", "validator"]}}},
    {"match_basis": {"LL-15": {"case": 1, "tokens": ["existing", "existing"]}}},
    {"review_targets": ["pkg/../secret.py"]},
    {"review_targets": ["pkg/parser.py", "pkg/parser.py"]},
])
def test_v6_untrustworthy_context_is_rejected(invalid):
    with pytest.raises(ValueError):
        signed(**invalid)


def test_signed_presentation_tampering_is_refused():
    value = signed()
    value["review_targets"] = ["pkg/different.py"]
    assert not evidence.verify_source_projection(value, payload(), "inert-test-token")
    value = signed()
    value["match_basis"]["LL-15"]["tokens"] = ["different", "validator"]
    assert not evidence.verify_source_projection(value, payload(), "inert-test-token")


def test_currentness_rechecks_task_hints_and_diff(monkeypatch):
    subject = {key: projected()[key] for key in ("pr", "issue", "head", "base", "request", "anchors", "sources")}
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: subject)
    envelope = SimpleNamespace(
        target_path_hints=("pkg/parser.py",),
        capability_keywords=("reuse existing validator",),
    )
    assert evidence.projection_is_current({}, envelope, signed(), Comparison())
    assert not evidence.projection_is_current(
        {}, SimpleNamespace(target_path_hints=(), capability_keywords=envelope.capability_keywords),
        signed(), Comparison(),
    )
    assert not evidence.projection_is_current(
        {}, SimpleNamespace(target_path_hints=envelope.target_path_hints, capability_keywords=("irrelevant",)),
        signed(), Comparison(),
    )
    assert not evidence.projection_is_current({}, envelope, signed(), Comparison(truncated=True))
