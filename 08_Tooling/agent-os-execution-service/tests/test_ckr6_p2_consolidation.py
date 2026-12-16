"""Consolidated #4318 read-only safeguards in #4347's canonical v8 path."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge
from scripts.agent_os_issue_acceptance.parse_pr import parse_linked_issue_result


HEAD = "a" * 40
BASE = "b" * 40


def payload():
    return {
        "operation": "issue-start", "repository": "Blummer92/agent-os",
        "status": "sufficient", "issue_number": 4286,
        "selected_lesson_ids": ["LL-15"],
        "selected_lessons": [{"lesson_id": "LL-15", "selection_reason_codes": [
            "applicability-evidence-text-match",
        ]}],
        "request_comment_id": 77,
    }


def projection(**overrides):
    result = {
        "pr": 4286, "issue": 4309, "head": HEAD, "base": BASE,
        "request": 77, "anchors": [], "sources": {},
        "readback": {"LL-15": "url-unavailable"},
        "review_targets": ["pkg/parser.py"],
    }
    return {**result, **overrides}


class Comparison:
    def __init__(self, files=None, *, truncated=False):
        self.files = files if files is not None else [
            {"filename": "pkg/parser.py", "status": "modified"},
        ]
        self.truncated = truncated

    def read_base_comparison(self, base, head):
        assert (base, head) == (BASE, HEAD)
        return {"files": self.files, "truncated": self.truncated}


def test_signed_v8_review_targets_are_not_lesson_code_matches():
    value = evidence.seal_source_projection(projection(), payload(), "test-mac")
    assert evidence.verify_source_projection(value, payload(), "test-mac")
    result = payload()
    result.pop("request_comment_id")
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=77, presentation_card=True, card_projection=value,
    )
    assert bridge.parse_ckr6_result_comment(card) == payload()
    assert "Exact-head changed-file review targets (not proven lesson matches)" in card
    assert f"/blob/{HEAD}/pkg/parser.py" in card
    assert "No changed code line has been verified" in card
    assert "PRIVATE_SENTINEL" not in card


@pytest.mark.parametrize("bad", [
    ["pkg/../secret.py"], ["pkg/parser.py", "pkg/parser.py"],
    ["pkg/parser.py", "pkg/./target.py"], ["invalid space.py"], [],
    ["pkg/parser.py"] * 7, [123],
])
def test_invalid_review_targets_rejected_before_signing(bad):
    with pytest.raises(ValueError, match="review targets"):
        evidence.seal_source_projection(projection(review_targets=bad), payload(), "test-mac")


def test_tampered_signed_review_targets_rejected():
    signed = evidence.seal_source_projection(projection(), payload(), "test-mac")
    signed["review_targets"] = ["pkg/different.py"]
    assert not evidence.verify_source_projection(signed, payload(), "test-mac")


def test_exact_head_review_targets_have_complete_unique_paths_only():
    paths = evidence._changed_review_targets(
        Comparison([
            {"filename": "pkg/parser.py", "status": "modified"},
            {"filename": "pkg/other.py", "status": "added"},
            {"filename": "pkg/unrelated.py", "status": "modified"},
        ]), BASE, HEAD, ("pkg/parser.py", "pkg/other.py", "pkg/not-changed.py"),
    )
    assert paths == ["pkg/other.py", "pkg/parser.py"]


@pytest.mark.parametrize("files,truncated", [
    ([{"filename": "pkg/parser.py", "status": "modified"}], True),
    ([{"filename": "pkg/parser.py", "status": "modified"}] * 2, False),
    ([{"filename": "pkg/parser.py"}], False),
    ([{"filename": "pkg/parser.py", "status": None}], False),
    ([{"filename": "pkg/parser.py", "status": "removed"}], False),
    (["malformed"], False),
    ([{"filename": "pkg/parser.py", "status": "modified"}] * 300, False),
])
def test_incomplete_or_invalid_diff_abstains(files, truncated):
    assert evidence._changed_review_targets(
        Comparison(files, truncated=truncated), BASE, HEAD, ("pkg/parser.py",),
    ) == []


def test_currentness_rechecks_hint_and_exact_head_diff(monkeypatch):
    subject = {k: projection()[k] for k in (
        "pr", "issue", "head", "base", "request", "anchors", "sources",
    )}
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: subject)
    envelope = SimpleNamespace(
        target_path_hints=("pkg/parser.py",),
        capability_keywords=(),
    )
    assert evidence.projection_is_current({}, envelope, projection(), Comparison())
    assert not evidence.projection_is_current(
        {}, SimpleNamespace(target_path_hints=(), capability_keywords=()),
        projection(), Comparison(),
    )
    assert not evidence.projection_is_current(
        {}, envelope, projection(), Comparison(truncated=True),
    )
    # The claim cannot silently turn into an absent optional hint.
    assert not evidence.projection_is_current(
        {}, SimpleNamespace(capability_keywords=()), projection(), Comparison(),
    )
    assert not evidence.projection_is_current(
        {}, SimpleNamespace(target_path_hints=None, capability_keywords=()),
        projection(), Comparison(),
    )
    assert not evidence.projection_is_current(
        {}, envelope, projection(review_targets=[]), Comparison(),
    )
    assert not evidence.projection_is_current(
        {}, envelope, projection(review_targets=["pkg/../secret.py"]), Comparison(),
    )


def test_part_of_is_display_scope_never_closure():
    parsed = parse_linked_issue_result("Part of #4309")
    assert evidence._report_only_parent_context(parsed, 4309, "Part of #4309") == 4309
    assert evidence._report_only_parent_context(parsed, 4310, "Part of #4309") is None
    assert parsed.issue_number is None


@pytest.mark.parametrize("body", [
    "Part of #4309\nPart of #4310",
    "Part of #4309\nFixes #4310",
    "Part of #4309\nNon-closing: #4309, #4310",
    "Part of Blummer92/other#4309",
    "Fixes #4309\nNon-closing: #4309",
])
def test_conflicting_issue_context_stays_denied(body):
    assert evidence._report_only_parent_context(
        parse_linked_issue_result(body), 4309, body,
    ) is None


def test_build_projection_retains_verified_changed_file_target_without_reader(monkeypatch):
    """The actual PR projection binds targets before a source reader is available."""
    subject = {key: projection()[key] for key in (
        "pr", "issue", "head", "base", "request", "anchors", "sources",
    )}
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: dict(subject))
    monkeypatch.setattr(
        evidence, "selection_from_verified_result",
        lambda _: (SimpleNamespace(lesson_id="LL-15"),),
    )
    request = SimpleNamespace(target_path_hints=("pkg/parser.py",), capability_keywords=())
    observed = evidence.build_projection(
        {}, SimpleNamespace(issue_number=4309), request,
        payload(), Comparison(), None, combined_sources=True,
    )
    assert observed["review_targets"] == ["pkg/parser.py"]
    assert observed["readback"] == {"LL-15": "reader-unavailable"}
    assert observed["anchors"] == []
    assert evidence.build_projection(
        {}, SimpleNamespace(issue_number=4309), request, payload(),
        Comparison(truncated=True), None, combined_sources=True,
    ).get("review_targets") is None
    assert evidence.build_projection(
        {}, SimpleNamespace(issue_number=4309),
        SimpleNamespace(target_path_hints=("pkg/unrelated.py",), capability_keywords=()),
        payload(), Comparison(), None, combined_sources=True,
    ).get("review_targets") is None
