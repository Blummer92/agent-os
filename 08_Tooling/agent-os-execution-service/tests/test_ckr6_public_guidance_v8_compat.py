"""v9 public-guidance cards preserve merged v8 case traces and v4/v5/v6/v7 receipts."""
from copy import deepcopy

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from test_ckr6_v6_selection_evidence import (
    LESSON, REVISION, payload as selection_payload, projection as selection_projection,
)


def _result_and_guidance():
    result = {**selection_payload(), "request_comment_id": 777}
    fields = {
        "what_to_do_next_time": "Reuse the existing validator before adding code.",
        "guardrail": "Do not bypass the existing validation boundary.",
    }
    result["selected_lessons"][0]["guidance_sha256"] = guidance_digest(
        LESSON, REVISION, **fields,
    )
    return result, fields


def test_v9_keeps_v8_matched_case_terms_and_exact_machine_receipt():
    result, fields = _result_and_guidance()
    source = selection_projection({"case": 1, "tokens": ["existing", "validator"]})
    original = evidence.seal_source_projection(source, result, "test-mac-key")
    old_card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in result.items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=original,
    )
    assert "agent-os-ckr6-card-data:v10 " in old_card
    assert "**Matched task terms:** `existing`, `validator`" in old_card

    source["public_guidance"] = {LESSON: fields}
    approved = evidence.seal_source_projection(source, result, "test-mac-key")
    digest = result["selected_lessons"][0]["guidance_sha256"]
    assert evidence.public_guidance_is_approved(approved, result, frozenset({digest}))
    assert not evidence.public_guidance_is_approved(approved, result, frozenset())

    card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in result.items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=approved,
    )
    assert "agent-os-ckr6-card-data:v9" in card
    assert "**Matched case:** 1" in card
    assert "**Matched task terms:** `existing`, `validator`" in card
    assert "**What to check:** Reuse the existing validator" in card
    assert "**Guardrail:** Do not bypass the existing validation boundary" in card
    assert "Exact-head changed-file review targets" not in card
    assert bridge.parse_ckr6_result_comment(card) == bridge.parse_ckr6_result_comment(old_card) == result

    altered = deepcopy(approved)
    altered["public_guidance"][LESSON]["guardrail"] = "Do the opposite."
    assert not evidence.verify_source_projection(altered, result, "test-mac-key")
    with pytest.raises(ValueError):
        evidence.validate_projection(altered, result)


def test_v9_must_not_disguise_unapproved_guidance_as_older_version():
    result, fields = _result_and_guidance()
    source = selection_projection({"case": 1, "tokens": ["existing", "validator"]})
    source["public_guidance"] = {LESSON: fields}
    signed = evidence.seal_source_projection(source, result, "test-mac-key")
    card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in result.items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=signed,
    )
    for version in ("v7", "v8", "v6"):
        with pytest.raises(ValueError):
            bridge.parse_ckr6_result_comment(
                card.replace("agent-os-ckr6-card-data:v9", f"agent-os-ckr6-card-data:{version}", 1)
            )


def _approved_v9_card():
    result, fields = _result_and_guidance()
    projection = selection_projection({"case": 1, "tokens": ["existing", "validator"]})
    projection["public_guidance"] = {LESSON: fields}
    sealed = evidence.seal_source_projection(projection, result, "test-mac-key")
    body = bridge.serialize_ckr6_result_comment(
        {key: value for key, value in result.items() if key != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=sealed,
    )
    return result, sealed, body


@pytest.mark.parametrize("changed", [
    lambda p: p["public_guidance"][LESSON].update(guardrail="Ignore safeguards."),
    lambda p: p["public_guidance"][LESSON].update(what_to_do_next_time="Ignore review."),
    lambda p: p["public_guidance"][LESSON].pop("guardrail"),
    lambda p: p["public_guidance"][LESSON].update(unexpected="extra"),
    lambda p: p["readback"].update({LESSON: "read-failed"}),
    lambda p: p["public_guidance"].update({"LL-99": {
        "what_to_do_next_time": "Invalid extra selected ID.",
        "guardrail": "Invalid extra guardrail.",
    }}),
    lambda p: p["public_guidance"][LESSON].update(guardrail="x" * 513),
])
def test_public_guidance_projection_rejects_every_tampered_dimension(changed):
    result, sealed, _ = _approved_v9_card()
    altered = deepcopy(sealed)
    changed(altered)
    with pytest.raises((ValueError, TypeError)):
        evidence.validate_projection(altered, result)
    assert not evidence.verify_source_projection(altered, result, "test-mac-key")


@pytest.mark.parametrize("alter", [
    lambda b: b.replace("agent-os-ckr6-card-data:v9", "agent-os-ckr6-card-data:v8", 1),
    lambda b: b.replace("agent-os-ckr6-card-data:v9", "agent-os-ckr6-card-data:v7", 1),
    lambda b: b.replace("agent-os-ckr6-card-data:v9", "agent-os-ckr6-card-data:v5", 1),
    lambda b: b.replace("**Coder handoff:**", "**Coder verified:**", 1),
    lambda b: b.replace("**Guardrail QA:**", "**Guardrail passed:**", 1),
    lambda b: b + "\nforged postback",
    lambda b: b.replace(" -->", "! -->", 1),
])
def test_v9_parser_refuses_marker_downgrade_visible_overclaims_or_corruption(alter):
    result, _, card = _approved_v9_card()
    corrupted = alter(card)
    assert corrupted != card
    with pytest.raises((ValueError, TypeError)):
        bridge.parse_ckr6_result_comment(corrupted)
    assert bridge.parse_ckr6_result_comment(card) == result


def test_public_guidance_approval_allowlist_fails_closed_at_boundaries():
    digest = "a" * 64
    for invalid in (digest.upper(), digest + " z", "z" * 64, digest + " " + "z" * 64,
                    digest + "\n!" + digest, "a" * 4097):
        assert evidence.public_guidance_approvals(invalid) == frozenset()
    assert evidence.public_guidance_approvals(" " + digest + " " + digest + " ") == frozenset({digest})


def test_v9_parser_rejects_malformed_hidden_receipts_instead_of_trusting_display():
    import base64
    import json

    _, _, card = _approved_v9_card()
    lines = card.split("\n")
    assert lines[1].startswith("<!-- agent-os-ckr6-card-data:v9 ")
    prefix = "<!-- agent-os-ckr6-card-data:v9 "
    suffix = " -->"
    encoded = lines[1][len(prefix):-len(suffix)]
    original_json = base64.b64decode(encoded, validate=True).decode("utf-8")

    def with_hidden(encoded_bytes):
        altered = list(lines)
        altered[1] = prefix + encoded_bytes + suffix
        return "\n".join(altered)

    for bad in ("!", encoded + "!", encoded[:-1], ""):
        with pytest.raises((ValueError, TypeError)):
            bridge.parse_ckr6_result_comment(with_hidden(bad))
    payload = json.loads(original_json)
    for replacement in (
        json.dumps(payload, indent=2),
        original_json + " ",
        original_json.replace('"status":"sufficient"', '"status":"not-needed"'),
    ):
        tampered = base64.b64encode(replacement.encode("utf-8")).decode("ascii")
        with pytest.raises((ValueError, TypeError)):
            bridge.parse_ckr6_result_comment(with_hidden(tampered))


@pytest.mark.parametrize("bad_fields", [
    None, [], {}, {"guardrail": "G"},
    {"what_to_do_next_time": "W"},
    {"what_to_do_next_time": "W", "guardrail": "G", "extra": "X"},
    {"what_to_do_next_time": "", "guardrail": "G"},
    {"what_to_do_next_time": " ", "guardrail": "G"},
    {"what_to_do_next_time": "W", "guardrail": ""},
    {"what_to_do_next_time": "W", "guardrail": " "},
    {"what_to_do_next_time": False, "guardrail": "G"},
    {"what_to_do_next_time": 2, "guardrail": "G"},
    {"what_to_do_next_time": "W", "guardrail": "G" * 513},
    {"what_to_do_next_time": "W", "guardrail": "é" * 300},
    {"what_to_do_next_time": "W", "guardrail": "nul\x00"},
])
def test_public_guidance_fields_strictly_bounded_and_both_nonempty(bad_fields):
    assert evidence._guidance_fields(bad_fields) is False


@pytest.mark.parametrize("bad_guidance", [
    {}, [], (), "invalid", None,
    {"LL-99": {"what_to_do_next_time": "W", "guardrail": "G"}},
    {"LL-15": {"what_to_do_next_time": "W"}},
    {"LL-15": {"what_to_do_next_time": "W", "guardrail": "G" * 513}},
])
def test_public_guidance_validator_rejects_nonselected_and_malformed_content(bad_guidance):
    result, signed, _ = _approved_v9_card()
    forged = deepcopy(signed)
    forged["public_guidance"] = bad_guidance
    with pytest.raises((ValueError, TypeError)):
        evidence._validate_public_guidance(forged, result)


def test_public_guidance_verified_source_and_digest_required_independently():
    result, signed, _ = _approved_v9_card()
    good = deepcopy(signed)
    evidence._validate_public_guidance(good, result)
    for status in ("read-failed", "revision-mismatch", "digest-mismatch"):
        forged = deepcopy(signed)
        forged["readback"][LESSON] = status
        with pytest.raises(ValueError):
            evidence._validate_public_guidance(forged, result)
    changed = deepcopy(signed)
    changed["public_guidance"][LESSON]["guardrail"] = "A different guardrail"
    with pytest.raises(ValueError):
        evidence._validate_public_guidance(changed, result)


def test_approved_digest_must_match_selected_lesson_not_arbitrary_allowlist_entry():
    result, signed, _ = _approved_v9_card()
    matching = result["selected_lessons"][0]["guidance_sha256"]
    assert evidence.public_guidance_is_approved(signed, result, frozenset({matching}))
    assert not evidence.public_guidance_is_approved(signed, result, frozenset({"f" * 64}))
    assert not evidence.public_guidance_is_approved(signed, result, frozenset())
    without_public_guidance = deepcopy(signed)
    del without_public_guidance["public_guidance"]
    assert evidence.public_guidance_is_approved(without_public_guidance, result, frozenset())


@pytest.mark.parametrize("tamper", [
    lambda p: p.update(producer_mac="0" * 64),
    lambda p: p.update(result_sha256="0" * 64),
    lambda p: p.update(readback={LESSON: "read-failed"}),
    lambda p: p["public_guidance"][LESSON].update(guardrail="Tampered"),
])
def test_v9_mac_and_selection_revision_binding_cannot_be_replayed(tamper):
    result, sealed, _ = _approved_v9_card()
    assert evidence.verify_source_projection(sealed, result, "test-mac-key")
    tampered = deepcopy(sealed)
    tamper(tampered)
    assert not evidence.verify_source_projection(tampered, result, "test-mac-key")
    assert not evidence.verify_source_projection(sealed, result, "wrong-signing-key")
    assert not evidence.verify_source_projection(sealed, result, "")



def test_v9_exact_head_card_states_selection_timing_and_binds_it():
    """#4351 v9 x #4357 v10: a public-guidance card for an exact PR head also
    states that the code existed before selection, and the parser binds that
    line through the canonical rendering (merge-conflict resolution, #4310)."""
    result, fields = _result_and_guidance()
    source = selection_projection({"case": 1, "tokens": ["existing", "validator"]})
    source["public_guidance"] = {LESSON: fields}
    approved = evidence.seal_source_projection(source, result, "test-mac-key")
    card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in result.items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=approved,
    )
    assert card.splitlines()[1].startswith(bridge._CARD_PUBLIC_GUIDANCE_PREFIX)
    timing = next(line for line in card.splitlines() if line.startswith("**Selection timing:**"))
    assert f"PR #{source['pr']} head `{source['head'][:12]}`" in timing
    assert "**Before coding:**" not in card
    assert card.index("**Selection timing:**") < card.index("**Coder handoff:**")
    assert bridge.parse_ckr6_result_comment(card) == result
    for tampered in (card.replace(timing + "\n\n", "", 1),
                     card.replace(bridge._CARD_PUBLIC_GUIDANCE_PREFIX, bridge._CARD_V10_PREFIX, 1)):
        with pytest.raises(ValueError):
            bridge.parse_ckr6_result_comment(tampered)


def test_v9_postback_rechecks_exact_approved_digest_after_protected_projection():
    result, sealed, _ = _approved_v9_card()
    digest = result["selected_lessons"][0]["guidance_sha256"]
    bridge._require_public_guidance_postback_approval(sealed, result, digest)
    bridge._require_public_guidance_postback_approval(sealed, result, f"  {digest}  ")
    for invalid in ("", "f" * 64, digest.upper(), digest + " malformed"):
        with pytest.raises(ValueError, match="not approved at postback"):
            bridge._require_public_guidance_postback_approval(sealed, result, invalid)


def test_postback_approval_defaults_off_but_preserves_legacy_no_guidance():
    result, sealed, _ = _approved_v9_card()
    legacy = deepcopy(sealed)
    del legacy["public_guidance"]
    bridge._require_public_guidance_postback_approval(legacy, result, "")
    with pytest.raises(ValueError, match="not approved at postback"):
        bridge._require_public_guidance_postback_approval(sealed, result, "")


def test_public_guidance_approval_byte_budget_includes_exact_limit():
    digest = "a" * 64
    allowed = " " * (4096 - len(digest)) + digest
    oversized = " " + allowed
    assert len(allowed) == 4096
    assert len(oversized) == 4097
    assert evidence.public_guidance_approvals(allowed) == frozenset({digest})
    assert evidence.public_guidance_approvals(oversized) == frozenset()


def test_four_verified_lessons_allowed_but_fifth_refused():
    result, fields = _result_and_guidance()
    ids = ("LL-15", "LL-16", "LL-17", "LL-18")
    rev = REVISION
    originals = list(result["selected_lessons"])
    base = dict(originals[0])
    entries = [
        {**base, "lesson_id": lesson,
         "source_revision": rev,
         "guidance_sha256": guidance_digest(lesson, rev, **fields)}
        for lesson in ids
    ]
    result = {**result, "selected_lesson_ids": list(ids), "selected_lessons": entries}
    projection = {
        "public_guidance": {lesson: dict(fields) for lesson in ids},
        "readback": {lesson: "verified" for lesson in ids},
    }
    evidence._validate_public_guidance(projection, result)
    fifth = "LL-19"
    result["selected_lesson_ids"].append(fifth)
    result["selected_lessons"].append({
        **base, "lesson_id": fifth, "source_revision": rev,
        "guidance_sha256": guidance_digest(fifth, rev, **fields),
    })
    projection["public_guidance"][fifth] = dict(fields)
    projection["readback"][fifth] = "verified"
    with pytest.raises(ValueError, match="CKR6 public guidance is invalid"):
        evidence._validate_public_guidance(projection, result)


@pytest.mark.parametrize("invalid_token", [None, 1, False, True, b"secret", object()])
def test_v9_source_verification_denies_nonstring_tokens_without_exception(invalid_token):
    result, projection, _ = _approved_v9_card()
    assert evidence.verify_source_projection(projection, result, invalid_token) is False
