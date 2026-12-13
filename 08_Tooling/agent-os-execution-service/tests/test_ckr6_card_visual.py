"""Display-only CKR6 result card contracts (Draft P2, no admission authority).

Tests use deterministic reviewed selection reason codes and vetted public links.
These do not qualify protected main reader compatibility or live rollout.
"""
from __future__ import annotations

import re

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge


def _result(codes=(), *, status="sufficient", lessons=("LL-53",), **updates):
    value = {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 4308,
        "status": status,
        "reason_codes": ["knowledge-sufficient"],
        "selected_lesson_ids": list(lessons),
        "selected_lessons": [
            {"lesson_id": lesson, "selection_reason_codes": list(codes)}
            for lesson in lessons
        ],
        "canonical_github_refs": [
            "https://github.com/Blummer92/agent-os/issues/4190",
            "https://github.com/Blummer92/agent-os/pull/4308",
        ],
        "request_comment_id": 777,
        **updates,
    }
    return value


def _projection(*, lesson="LL-53", with_anchor=True, with_sources=True):
    return {
        "pr": 4308,
        "issue": 4190,
        "head": "a" * 40,
        "base": "b" * 40,
        "request": 777,
        "anchors": [{
            "lesson": lesson, "path": "pkg/bridge.py",
            "kind": "function_definition", "name": "refresh",
            "start": 40, "end": 61, "changed_line": 44,
            "blob": "d" * 40,
        }] if with_anchor else [],
        "sources": {
            lesson: [
                "https://www.notion.so/" + "c" * 32,
                "https://github.com/Blummer92/agent-os/issues/4190",
                "https://github.com/Blummer92/agent-os/pull/4308",
            ]
        } if with_sources else {},
    }


def _card(codes=(), *, projection=None, **changes):
    return bridge._result_card(
        _result(codes, **changes), projection=projection,
    )


@pytest.mark.parametrize(("status", "lessons", "icon", "alert"), [
    ("sufficient", ("LL-53",), "🟢", "TIP"),
    ("sufficient", (), "🟡", "WARNING"),
    ("not-needed", (), "🔵", "NOTE"),
    ("insufficient", (), "🟡", "WARNING"),
    ("manual-review", (), "🟡", "WARNING"),
    ("unavailable-safe-fallback", (), "🟠", "WARNING"),
    ("rejected", (), "🔴", "CAUTION"),
])
def test_visual_status_uses_accessible_github_alert(status, lessons, icon, alert):
    card = _card(("target-path-match",), status=status, lessons=lessons)
    assert card.startswith(f"### {icon} CKR6 · ")
    assert f"> [!{alert}]" in card
    assert card.count("> [!") == 1
    assert "mutation gate passed" not in card.lower()
    assert "approved for merge" not in card.lower()


@pytest.mark.parametrize(("reason", "category", "next_step"), [
    ("definition-case-matched", "🧩 Lesson LL-53 · Code pattern", "reviewed code conditions"),
    ("exact-library-match", "📦 Lesson LL-53 · Library or dependency", "library usage"),
    ("ecosystem-capability-match", "📦 Lesson LL-53 · Library or dependency", "library usage"),
    ("pr-refresh-reconciliation-text-match", "🔁 Lesson LL-53 · Workflow or automation", "reconciliation"),
    ("notion-writer-readback-text-match", "🔁 Lesson LL-53 · Workflow or automation", "reconciliation"),
    ("github-rest-evidence-text-match", "🧾 Lesson LL-53 · Evidence and verification", "trusted source"),
    ("executed-revision-evidence-text-match", "🧾 Lesson LL-53 · Evidence and verification", "trusted source"),
    ("target-path-match", "🗂️ Lesson LL-53 · Affected code area", "affected files"),
    ("applicability-evidence-text-match", "🗂️ Lesson LL-53 · Affected code area", "affected files"),
    ("keyword-overlap", "🔎 Lesson LL-53 · Task similarity", "broad match"),
    ("unknown-provider-reason", "📘 Lesson LL-53 · Other selected guidance", "Read the selected lesson"),
])
def test_visual_reason_category_and_review_instruction(reason, category, next_step):
    card = _card((reason,))
    assert f"#### {category}" in card
    assert "**Why selected:**" in card
    assert "**Review focus:**" in card
    assert next_step in card
    assert reason not in card
    assert card.count("#### ") == 1


def test_visual_structural_match_has_code_category_and_explicit_limit():
    card = _card(("keyword-overlap",), projection=_projection())
    assert "🧩 Lesson LL-53 · Code pattern" in card
    assert "Task similarity" not in card
    assert "[Code line 44]" in card
    assert "A code match does not prove the lesson was followed." in card


def test_visual_three_sections_and_text_hierarchy_are_stable():
    card = _card(("target-path-match",), projection=_projection())
    assert re.findall(r"<summary>([^<]*)</summary>", card) == [
        "📚 Lessons and match reasons",
        "🔗 Evidence and source links",
        "🧪 QA and next steps",
    ]
    assert card.count("<details>") == card.count("</details>") == 3
    assert card.index("### ") < card.index("> [!") < card.index("<details>")
    assert card.count("**Why selected:**") == 1
    assert card.count("**Review focus:**") == 1
    assert card.count("**Independent QA:**") == 1
    assert card.count("**Next step:**") == 1
    assert "<style>" not in card and "<img" not in card
    assert "shields.io" not in card


def test_visual_links_have_explicit_target_consistent_labels():
    card = _card(("definition-case-matched",), projection=_projection())
    repo = "https://github.com/Blummer92/agent-os"
    assert f"**Current change:** [PR #4308]({repo}/pull/4308)" in card
    assert f"[Commit " + chr(96) + "aaaaaaaaaaaa" + chr(96) + f"]({repo}/commit/" + "a" * 40 + ")" in card
    assert f"[Issue #4190]({repo}/issues/4190)" in card
    assert "[Lesson LL-53 · Notion](https://www.notion.so/" + "c" * 32 + ")" in card
    assert "[Code line 44](" + repo + "/blob/" + "a" * 40 + "/pkg/bridge.py#L44)" in card
    assert "[Code definition · 40–61]" in card
    assert "[Request #777](" + repo + "/pull/4308#issuecomment-777)" in card
    assert "(access required)" in card
    assert "[1](" not in card


def test_visual_absent_source_does_not_create_a_fake_link():
    card = _card(("target-path-match",), projection=_projection(with_sources=False))
    assert "Original lesson link was not verified" in card
    assert "[Lesson LL-53 · Notion]" not in card


def test_visual_multiple_lesson_categories_stay_separate():
    value = _result(lessons=("LL-53", "LL-95"), selected_lessons=[
        {"lesson_id": "LL-53", "selection_reason_codes": ["exact-library-match"]},
        {"lesson_id": "LL-95", "selection_reason_codes": ["pr-refresh-reconciliation-text-match"]},
    ])
    card = bridge._result_card(value)
    assert card.count("#### ") == 2
    assert "📦 Lesson LL-53 · Library or dependency" in card
    assert "🔁 Lesson LL-95 · Workflow or automation" in card


def test_visual_unknown_provider_markup_cannot_be_displayed():
    card = _card(("<img src=x onerror=alert(1)>", "<details open>"))
    assert "<img" not in card
    assert "onerror" not in card
    assert "<details open>" not in card
    assert "did not include a displayable reason" in card


@pytest.mark.parametrize(("status", "reason", "alert", "label"), [
    ("not-needed", "no-applicable-lesson-after-complete-snapshot", "NOTE", "No applicable lesson found"),
    ("insufficient", "lesson-read-incomplete", "WARNING", "Lesson lookup incomplete"),
    ("unavailable-safe-fallback", "lesson-read-timeout", "WARNING", "Lesson lookup unavailable"),
    ("manual-review", "no-relevant-candidate", "WARNING", "Manual review needed"),
])
def test_visual_no_lesson_states_are_distinct(status, reason, alert, label):
    card = _card(status=status, lessons=(), reason_codes=[reason],
                 retrieval_required=True, notion_read_performed=True)
    assert f"> [!{alert}]" in card
    assert f"CKR6 · {label}" in card
    assert "Lessons selected for review" not in card
    assert "#### 🧩 Lesson" not in card


def test_visual_no_selection_cannot_get_green_check():
    card = _card(status="sufficient", lessons=())
    assert "### 🟡 CKR6 · Lesson selection needs review" in card
    assert "> [!WARNING]" in card


def test_visual_no_duplicate_no_anchor_note_without_projection():
    card = _card(("target-path-match",))
    assert card.count("No changed code line has been verified") == 1


def test_visual_evidence_category_requires_positive_verification_language():
    card = _card(("github-rest-evidence-text-match",))
    assert "Verify the trusted source, exact revision and supporting receipts" in card
    assert "Ignore the trusted source" not in card


def test_visual_keyword_category_cannot_assume_compliance():
    card = _card(("keyword-overlap",))
    assert "Check that this broad match is genuinely relevant" in card
    assert "Assume this broad match" not in card


def test_visual_card_and_machine_receipt_roundtrip_with_tamper_rejection():
    source = _result(("target-path-match",))
    source.pop("request_comment_id")
    old = bridge.serialize_ckr6_result_comment(
        source, request_comment_id=777,
    )
    card = bridge.serialize_ckr6_result_comment(
        source, request_comment_id=777, presentation_card=True,
        card_projection=_projection(),
    )
    assert card.startswith(bridge.CKR6_RESULT_MARKER + "\n<!-- agent-os-ckr6-card-data:v4 ")
    assert bridge.parse_ckr6_result_comment(old) == bridge.parse_ckr6_result_comment(card)
    for excerpt in ("QA and next steps", "Lesson LL-53", "Code line 44", "[!TIP]"):
        bad = card.replace(excerpt, excerpt + " APPROVED")
        assert bad != card
        with pytest.raises(ValueError):
            bridge.parse_ckr6_result_comment(bad)


def test_visual_rendering_failure_preserves_two_line_machine_receipt(monkeypatch):
    source = _result(("exact-library-match",))
    source.pop("request_comment_id")
    old = bridge.serialize_ckr6_result_comment(source, request_comment_id=777)
    monkeypatch.setattr(bridge, "_card_visual_style", lambda *args: 1 / 0)
    actual = bridge.serialize_ckr6_result_comment(
        source, request_comment_id=777, presentation_card=True,
    )
    assert actual == old


def test_selected_lesson_without_verified_notion_source_explains_readback_requirement():
    card = _card(("target-path-match",), projection=_projection(with_sources=False))
    assert "Original lesson link was not verified" in card
    assert "**Lesson source:** Original Notion link was not verified in this result." in card
    assert "trusted selected-row readback is required" in card
    assert "[Lesson LL-53 · Notion]" not in card


def test_verified_notion_source_does_not_show_missing_source_warning():
    card = _card(("target-path-match",), projection=_projection())
    assert "[Lesson LL-53 · Notion]" in card
    assert "**Lesson source:** Original Notion link was not verified" not in card


def test_selected_lesson_without_card_projection_does_not_imply_link_is_verified():
    card = _card(("target-path-match",))
    assert "**Lesson source:** Original Notion link was not verified in this result." in card
    assert "[Lesson LL-53 · Notion]" not in card

