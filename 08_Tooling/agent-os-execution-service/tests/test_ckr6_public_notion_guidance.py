"""Public Notion guidance uses the same selected-row read and receipt."""
from __future__ import annotations

import base64
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from ckr_v2_fixtures import PagedNotion, lesson, read_route
from test_ckr6_v6_field_provenance import _payload, _projection

REV = "2026-11-20T10:00:00Z"
ADVICE = "Check the terminal cursor. <b>@everyone</b>"
GUARDRAIL = "A terminal cursor alone does not prove completeness."
UNAPPROVED = "UNAPPROVED-GUIDANCE-SENTINEL"


@pytest.mark.parametrize("pr_scope", [False, True])
def test_public_card_renders_only_approved_verified_notion_fields(monkeypatch, pr_scope):
    payload = _payload()
    if not pr_scope:
        payload["issue_number"] = 4190
    approved = guidance_digest("LL-53", REV, ADVICE, GUARDRAIL)
    for identity, text, digest in (
        ("LL-53", ADVICE, approved),
        ("LL-54", UNAPPROVED, guidance_digest("LL-54", REV, UNAPPROVED, GUARDRAIL)),
    ):
        item = next(x for x in payload["selected_lessons"] if x["lesson_id"] == identity)
        item.update(source_revision=REV, guidance_sha256=digest)

    def row(number, advice):
        page = lesson(number, revision=REV, next_time=advice, guardrail=GUARDRAIL)
        page["url"] = "https://www.notion.so/" + page["id"].replace("-", "")
        return page

    notion = PagedNotion([row(54, UNAPPROVED), row(53, ADVICE)])
    reader = read_route(notion).execute_read
    def subject(*_):
        if not pr_scope:
            return None
        return {k: v for k, v in _projection("read-failed", "read-failed", True).items() if k != "readback"}
    monkeypatch.setattr(evidence, "build_issue_scope_projection", subject)
    event = {"issue": {"number": payload["issue_number"]}, "comment": {"id": 777}}
    envelope = SimpleNamespace(issue_number=payload["issue_number"], target_kind="issue",
                               task_reference="Check pagination", repository=payload["repository"])
    args = (event, envelope, None, payload, None, reader)
    ordinary = evidence.build_projection(*args, combined_sources=pr_scope)
    projection = evidence.build_projection(
        *args, combined_sources=pr_scope, approved_public_guidance=frozenset((approved,)),
    )
    assert "public_guidance" not in ordinary
    assert projection["readback"] == {"LL-53": "verified", "LL-54": "verified"}
    assert projection["public_guidance"] == {
        "LL-53": {"what_to_do_next_time": ADVICE, "guardrail": GUARDRAIL},
    }
    assert len(notion.queries) == 4  # Same two selected-row reads per result, no extra Notion read.
    signed = evidence.seal_source_projection(projection, payload, "card-test-token")
    assert evidence.verify_source_projection(signed, payload, "card-test-token")
    assert evidence.public_guidance_is_approved(signed, payload, frozenset((approved,)))
    assert not evidence.public_guidance_is_approved(signed, payload, frozenset())

    result = {k: v for k, v in payload.items() if k != "request_comment_id"}
    body = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True, card_projection=signed,
    )
    assert "agent-os-ckr6-card-data:v9" in body
    assert "**Coder handoff:** Read the approved next-time instructions" in body
    assert "**Implementation evidence:** Explain how each selected lesson changed" in body
    assert "agent-os-lesson-receipt:v1" in body
    assert "**Guardrail QA:** Independent QA must evaluate the guardrail" in body
    assert "**Application status:** Not verified by this selection card." in body
    assert "> [!TIP]" not in body and "**Before coding:**" not in body
    assert body.count("<details>") == 3
    legacy = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
        card_projection=evidence.seal_source_projection(ordinary, payload, "card-test-token"),
    )
    # Exact-head cards without approved guidance are v10 (#4357).
    assert f"agent-os-ckr6-card-data:v{10 if pr_scope else 5} " in legacy
    assert "**Coder handoff:**" not in legacy
    assert "**Application status:**" not in legacy
    assert ("> [!TIP]" in legacy and "**Before coding:**" in legacy) is not pr_scope
    assert ("**Selection timing:**" in legacy) is pr_scope
    assert ("**Selection timing:**" in body) is pr_scope
    assert bridge.parse_ckr6_result_comment(legacy) == payload
    lesson_53, lesson_54 = body.split("#### ", 2)[1:]
    assert lesson_53.index("**Why selected:**") < lesson_53.index("**What to check:**")
    assert lesson_53.index("**What to check:**") < lesson_53.index("**Verified so far:**")
    assert "**What to check:** Check the terminal cursor" in lesson_53
    assert "**Guardrail:** A terminal cursor alone does not prove completeness" in lesson_53
    assert "Original lesson source verified: [Lesson LL-53 · Notion]" in lesson_53
    assert body.count("[Lesson LL-53 · Notion]") == 1
    expected = "Changed-code link verified." if pr_scope else "Changed-code link not verified."
    assert expected in lesson_53
    assert "Independent QA not verified." in lesson_53
    assert "**What to check:** No approved Notion guidance is shown for this lesson." in lesson_54
    assert "<b>" not in body and "@everyone" not in body
    assert UNAPPROVED not in body
    assert UNAPPROVED not in base64.b64decode(body.splitlines()[2].split()[2]).decode()
    bare = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    assert bridge.parse_ckr6_result_comment(body) == bridge.parse_ckr6_result_comment(bare) == payload
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(body.replace("Check the terminal cursor", "Skip the cursor"))
    for other_version in (6, 8):
        with pytest.raises(ValueError):
            bridge.parse_ckr6_result_comment(body.replace("card-data:v9", f"card-data:v{other_version}"))

    changed = deepcopy(signed)
    changed["public_guidance"]["LL-53"]["guardrail"] = "Replaced after the read."
    assert not evidence.verify_source_projection(changed, payload, "card-test-token")


def test_public_guidance_approval_defaults_off_and_rejects_malformed_hashes():
    digest = "a" * 64
    assert evidence.public_guidance_approvals("") == frozenset()
    assert evidence.public_guidance_approvals(digest + " invalid") == frozenset()
    assert evidence.public_guidance_approvals(digest) == frozenset((digest,))


def test_public_guidance_renderer_preserves_all_four_canonical_lines_and_no_missing_lesson():
    projection = {"public_guidance": {"LL-53": {
        "what_to_do_next_time": "Review preflight before coding.",
        "guardrail": "Never bypass approval.",
    }}}
    assert evidence.render_public_guidance(projection, "LL-53") == [
        "**What to check:** Review preflight before coding&#46;", "",
        "**Guardrail:** Never bypass approval&#46;", "",
    ]
    assert evidence.render_public_guidance(projection, "LL-unknown") == []
    assert evidence.render_public_guidance({}, "LL-53") == []


def test_public_guidance_renderer_escapes_markup_mentions_and_line_breaks():
    fields = {
        "what_to_do_next_time": "<b>Review</b> @all",
        "guardrail": "Never merge\nwithout a verified check.",
    }
    lines = evidence.render_public_guidance({"public_guidance": {"LL-53": fields}}, "LL-53")
    assert lines == [
        "**What to check:** &#60;b&#62;Review&#60;&#47;b&#62; &#64;all", "",
        "**Guardrail:** Never merge&#10;without a verified check&#46;", "",
    ]
    assert "<b>" not in "".join(lines) and "@all" not in "".join(lines)
