"""Pin the card and projection contracts the extended 4351 mutation lanes left unpinned.

Every assertion here protects an evidence-honesty boundary: the card must say
"not verified" when it is not, must never claim provider receipt or application,
must reject malformed signed evidence, and must keep its bounded sizes exact.
Nothing below shows that a lesson reached or influenced a coding model.
"""
from __future__ import annotations

import base64
import copy
import json

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

LESSON = "LL-15"
OTHER = "LL-16"
REVISION = "2026-12-10T14:04:00.000Z"
HEAD = "a" * 40
BASE = "b" * 40
NOTION = "https://www.notion.so/" + "c" * 32
DIGEST = "d" * 64
REPO = "Blummer92/agent-os"
CI_UNAVAILABLE = "**Technical CI:** Exact-head workflow/job evidence not verified."


def payload(*, status="sufficient"):
    return {
        "operation": "issue-start", "repository": REPO, "issue_number": 4190,
        "status": status, "selected_lesson_ids": [LESSON],
        "selected_lessons": [{
            "lesson_id": LESSON, "source_revision": REVISION, "guidance_sha256": DIGEST,
            "selection_reason_codes": ["applicability-evidence-text-match"],
        }],
        "request_comment_id": 777,
    }


def v6_projection(**optional):
    row = {
        "pr": 4308, "issue": 4190, "head": HEAD, "base": BASE, "request": 777,
        "anchors": [], "sources": {LESSON: [NOTION]}, "readback": {LESSON: "verified"},
    }
    row.update(optional)
    return row


def match_basis():
    return {LESSON: {
        "matched_cases": [{"case_index": 0, "source_revision": REVISION}],
        "matched_terms": ["existing", "validator"], "case_count": 8,
    }}


def every_optional_family():
    return v6_projection(
        match_basis=match_basis(),
        matches={LESSON: ["cursor", "pagination"]},
        issue_scope={
            "issue": 4190, "updated_at": "2026-12-12T11:21:00Z", "body_sha256": "3" * 64,
            "required_files": ["08_Tooling/agent-os-execution-service/src/agent_os_execution_service/"
                               "ckr6_github_bridge.py"],
        },
        review_targets=["pkg/parser.py"],
    )


def seal(projection):
    return evidence.seal_source_projection(projection, payload(), "test-mac-key")


# --- public-guidance field bounds ------------------------------------------------

def fields(text="Reuse the validator", guardrail="Do not bypass validation"):
    return {"what_to_do_next_time": text, "guardrail": guardrail}


@pytest.mark.parametrize("text, accepted", [
    ("a" * 512, True), ("a" * 513, False),
    ("é" * 256, True), ("é" * 257, False),        # byte bound, not a character bound
    ("first line\nsecond line", True),                       # newline is the one allowed control
    ("tab\tseparated", False), ("   ", False), ("", False),
])
def test_public_guidance_fields_bound_is_exact_in_utf8_bytes(text, accepted):
    assert evidence._guidance_fields(fields(text=text)) is accepted
    assert evidence._guidance_fields(fields(guardrail=text)) is accepted


def test_public_guidance_fields_require_exactly_the_two_string_fields():
    assert evidence._guidance_fields(fields()) is True
    assert evidence._guidance_fields({**fields(), "extra": "x"}) is False
    assert evidence._guidance_fields({"guardrail": "only one"}) is False
    assert evidence._guidance_fields([fields()]) is False
    assert evidence._guidance_fields(fields(text=7)) is False


# --- projection schema: every optional evidence family ----------------------------

def test_projection_carrying_every_optional_evidence_family_seals_and_validates():
    sealed = seal(every_optional_family())
    assert {"issue_scope", "match_basis", "review_targets", "matches"} <= set(sealed)
    assert evidence.validate_projection(sealed, payload()) is sealed


@pytest.mark.parametrize("family, bad", [
    ("match_basis", {}),
    ("review_targets", ["z.py", "a.py"]),                       # must be sorted and unique
    ("matches", {LESSON: ["zzz-not-public", "yyy-not-public"]}),
])
def test_each_optional_evidence_family_is_validated_not_just_tolerated(family, bad):
    sealed = seal(every_optional_family())
    with pytest.raises(ValueError):
        evidence.validate_projection({**sealed, family: bad}, payload())


@pytest.mark.parametrize("family, bad", [
    ("match_basis", {LESSON: {"matched_cases": [object()], "matched_terms": [], "case_count": 8}}),
    ("review_targets", [object()]),
])
def test_unsignable_evidence_is_refused_before_signing_as_a_value_error(family, bad):
    with pytest.raises(ValueError):
        seal({**every_optional_family(), family: bad})


def test_unsealed_projection_with_all_optional_keys_is_not_accepted_without_proof():
    with pytest.raises(ValueError):
        evidence.validate_projection(every_optional_family(), payload())


def test_public_guidance_requires_verified_readback_message():
    v4 = {key: v6_projection()[key] for key in
          ("pr", "issue", "head", "base", "request", "anchors", "sources")}
    with pytest.raises(ValueError, match=r"^CKR6 public guidance requires verified readback$"):
        evidence.validate_projection({**v4, "public_guidance": {LESSON: fields()}}, payload())


# --- postback approval ------------------------------------------------------------

def approved_projection():
    return {"public_guidance": {LESSON: fields()}}


def test_postback_without_the_exact_digest_approval_is_refused_with_its_diagnostic():
    with pytest.raises(ValueError, match=r"^CKR6 public guidance is not approved at postback$"):
        bridge._require_public_guidance_postback_approval(approved_projection(), payload(), "")
    with pytest.raises(ValueError, match=r"^CKR6 public guidance is not approved at postback$"):
        bridge._require_public_guidance_postback_approval(
            approved_projection(), payload(), "e" * 64,   # a different lesson digest
        )


def test_postback_with_the_exact_digest_approval_and_historical_cards_continue():
    assert bridge._require_public_guidance_postback_approval(
        approved_projection(), payload(), DIGEST) is None
    assert bridge._require_public_guidance_postback_approval({}, payload(), "") is None


# --- verification line and source link --------------------------------------------

def test_source_link_requires_a_public_notion_url_for_that_lesson():
    link = f"[Lesson {LESSON} · Notion]({NOTION}) (access required)"
    assert evidence._notion_source_link({"sources": {LESSON: [NOTION]}}, LESSON) == link
    assert evidence._notion_source_link({"sources": {LESSON: [NOTION]}}, OTHER) is None
    assert evidence._notion_source_link({"sources": {}}, LESSON) is None
    github = "https://github.com/Blummer92/agent-os/issues/1"
    assert evidence._notion_source_link({"sources": {LESSON: [github]}}, LESSON) is None
    assert evidence._notion_source_link({"sources": {LESSON: [github, NOTION]}}, LESSON) == link


@pytest.mark.parametrize("sources, changed, expected", [
    ({}, False, "**Verified so far:** Original lesson source not verified. "
                "Changed-code link not verified. Independent QA not verified."),
    ({}, True, "**Verified so far:** Original lesson source not verified. "
               "Changed-code link verified. Independent QA not verified."),
    ({LESSON: [NOTION]}, False,
     f"**Verified so far:** Original lesson source verified: [Lesson {LESSON} · Notion]({NOTION}) "
     "(access required). Changed-code link not verified. Independent QA not verified."),
    ({LESSON: [NOTION]}, True,
     f"**Verified so far:** Original lesson source verified: [Lesson {LESSON} · Notion]({NOTION}) "
     "(access required). Changed-code link verified. Independent QA not verified."),
])
def test_verification_line_never_overstates_what_was_verified(sources, changed, expected):
    assert evidence.render_public_verification(
        {"sources": sources}, LESSON, has_changed_line=changed) == expected


# --- changed-file review targets and locations -------------------------------------

def test_review_targets_are_labelled_as_not_proven_matches_and_link_the_exact_head():
    projection = v6_projection(review_targets=["pkg/a.py", "pkg/b.py"])
    lines = evidence.render_locations(REPO, projection, [LESSON])
    start = lines.index("**Exact-head changed-file review targets (not proven lesson matches):**")
    assert lines[start + 1:] == [
        f"- [pkg/a.py](https://github.com/{REPO}/blob/{HEAD}/pkg/a.py)",
        f"- [pkg/b.py](https://github.com/{REPO}/blob/{HEAD}/pkg/b.py)",
    ]


# --- the v9 card ------------------------------------------------------------------

def v9_card():
    rows = [{"lesson_id": lesson, "selection_reason_codes": ["applicability-evidence-text-match"]}
            for lesson in (LESSON, OTHER)]
    projection = v6_projection(public_guidance={LESSON: fields()})
    projection["readback"][OTHER] = "url-unavailable"
    return bridge._admission_card(
        {**payload(), "selected_lesson_ids": [LESSON, OTHER], "selected_lessons": rows},
        title="Applicable guidance selected", ids=[LESSON, OTHER], request="#777",
        projection=projection, v5=True, v6=True, compact_header=True,
    )


def test_v9_card_states_no_guidance_and_unverified_source_for_an_unapproved_lesson():
    assert (
        "**What to check:** No approved Notion guidance is shown for this lesson.\n\n"
        "**Verified so far:** Original lesson source not verified. "
        "Changed-code link not verified. Independent QA not verified.\n\n"
        "**Code evidence:** No changed code line has been verified for this lesson.\n\n"
    ) in v9_card()


def test_v9_card_separates_approved_guidance_from_its_verification_line():
    assert (
        f"**Verified so far:** Original lesson source verified: [Lesson {LESSON} · Notion]({NOTION}) "
        "(access required). Changed-code link not verified. Independent QA not verified.\n\n"
        "**Code evidence:** No changed code line has been verified for this lesson.\n\n"
    ) in v9_card()


def test_v9_card_never_claims_provider_receipt_or_application_and_orders_its_handoff():
    assert (
        "**Coder handoff:** Read the approved next-time instructions and guardrails "
        "before changing code. Source verification and prompt construction "
        "do not prove the coding provider received or applied them.\n\n"
        "**Implementation evidence:** Explain how each selected lesson changed "
        "the approach or why it was skipped. Link the code and behavioral tests. "
        "Record the existing `agent-os-lesson-receipt:v1` with the exact CKR6 "
        "result comment ID, lesson ID, source revision, applied/skipped decision, "
        "and GitHub outcome reference. A receipt is a claim, not proof.\n\n"
        "**Guardrail QA:** Independent QA must evaluate the guardrail against "
        "the exact PR head and relevant tests. Only independently verified "
        "approved CKR6 fulfillment criteria establish that check; "
        "passing CI or Coder self-report does not prove application.\n\n"
        "**Application status:** Not verified by this selection card.\n\n"
        "**Next step:"
    ) in v9_card()


def test_card_without_a_readback_does_not_crash_and_reports_source_unverified():
    card = bridge._admission_card(
        payload(), title="Applicable guidance selected", ids=[LESSON], request="#777",
        projection=None, v5=False, v6=True,
    )
    assert "The Notion source has not been verified for this selection." in card


# --- result-card encoding, version/scope agreement and technical CI ---------------

def body(projection, *, v5=False, v6=False, technical_ci=None):
    full = payload()
    return bridge._card_result_body(
        full, bridge._canonical_result_json(full), projection=projection,
        v5=v5, v6=v6, technical_ci=technical_ci,
    )


def v4_projection():
    return {key: v6_projection()[key] for key in
            ("pr", "issue", "head", "base", "request", "anchors", "sources")}


def source_only_projection():
    return seal({"issue": 4190, "request": 777, "sources": {LESSON: [NOTION]},
                 "readback": {LESSON: "verified"}})


def test_card_data_is_standard_base64_of_the_canonical_receipt_and_projection():
    sealed = seal(v6_projection())
    text = body(sealed, v6=True)
    receipt = bridge._canonical_result_json(payload()).encode()
    assert base64.b64encode(receipt).decode() in text
    assert (bridge._CARD_PROJECTION_PREFIX
            + base64.b64encode(bridge._canonical_result_json(sealed).encode()).decode()
            + bridge._CARD_PAYLOAD_SUFFIX) in text


@pytest.mark.parametrize("kind, v5, v6", [
    ("v4", True, False),            # claims source evidence the projection lacks
    ("v4", False, True),
    ("sealed", False, False),       # carries source evidence the card does not claim
])
def test_card_version_must_agree_with_its_evidence(kind, v5, v6):
    projection = v4_projection() if kind == "v4" else seal(v6_projection())
    with pytest.raises(ValueError, match=r"^CKR6 card version does not match its evidence$"):
        body(projection, v5=v5, v6=v6)


def test_card_version_cannot_claim_both_v5_and_v6():
    with pytest.raises(ValueError, match=r"^CKR6 card version does not match its evidence$"):
        body(seal(v6_projection()), v5=True, v6=True)


def test_card_evidence_scope_must_match_its_version():
    with pytest.raises(ValueError, match=r"^CKR6 card evidence scope does not match its version$"):
        body(seal(v6_projection()), v5=True)       # PR-bound evidence on a source-only card
    with pytest.raises(ValueError, match=r"^CKR6 card evidence scope does not match its version$"):
        body(source_only_projection(), v6=True)    # source-only evidence on a PR-bound card


def valid_empty_ci():
    return {"head": HEAD, "pr": 4308, "runs": []}


def test_technical_ci_is_refused_without_v6_pr_bound_evidence():
    with pytest.raises(ValueError, match=r"^CKR6 technical CI requires v6 evidence$"):
        body(source_only_projection(), v5=True, technical_ci=valid_empty_ci())
    with pytest.raises(ValueError, match=r"^CKR6 technical CI requires v6 evidence$"):
        body(None, v6=True, technical_ci=valid_empty_ci())


def test_a_valid_empty_ci_observation_is_carried_and_displayed_as_unverified():
    sealed = seal(v6_projection())
    text = body(sealed, v6=True, technical_ci=valid_empty_ci())
    encoded = base64.b64encode(bridge._canonical_result_json(valid_empty_ci()).encode()).decode()
    assert bridge._CARD_TECHNICAL_CI_PREFIX + encoded + bridge._CARD_PAYLOAD_SUFFIX in text
    assert CI_UNAVAILABLE in text


@pytest.mark.parametrize("observation", [
    {"head": "b" * 40, "pr": 4308, "runs": []},       # another head
    {"head": HEAD, "pr": 4309, "runs": []},           # another PR
    {"head": HEAD, "pr": 4308, "runs": [], "x": 1},   # extra key
    {"head": HEAD, "pr": 4308},                       # missing key
    {"head": HEAD, "pr": 4308, "runs": [{}]},         # malformed run
    {"head": HEAD, "pr": 4308, "runs": ()},           # not a list
    {}, [], "x", None.__class__,
])
def test_an_unverifiable_ci_observation_is_refused_not_silently_displayed(observation):
    with pytest.raises(ValueError, match=r"^CKR6 technical CI observation is invalid$"):
        body(seal(v6_projection()), v6=True, technical_ci=observation)


def observation_of_size(target):
    def build(first, second):
        runs = []
        for run_id in (first, second):
            runs.append({
                "workflow": "Agent OS validation", "run_id": run_id, "attempt": 1,
                "status": "completed", "conclusion": "failure", "job_count": 3,
                "skipped_jobs": 0, "problems": [],
            })
        return {"head": HEAD, "pr": 4308, "runs": runs}

    def size(first, second):
        return len(bridge._canonical_result_json(build(first, second)).encode())

    extra = target - size(1, 1)
    assert 0 <= extra <= 8000  # each padded int stays below the 4300-digit int-to-str limit
    first = int("1" * (1 + extra // 2))
    second = int("1" * (1 + extra - extra // 2))
    assert size(first, second) == target
    return build(first, second)


def test_ci_observation_budget_is_exactly_8192_bytes():
    sealed = seal(v6_projection())
    assert "Technical CI (not independent QA)" in body(
        sealed, v6=True, technical_ci=observation_of_size(8192))
    with pytest.raises(ValueError, match=r"^CKR6 technical CI observation exceeds budget$"):
        body(sealed, v6=True, technical_ci=observation_of_size(8193))
