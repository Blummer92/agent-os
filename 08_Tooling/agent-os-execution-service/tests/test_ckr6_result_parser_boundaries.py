"""Executable boundaries of ``parse_ckr6_result_comment`` (#4310 / #4351 mutation survivors).

The parser is a pure syntax check; every consumer treats ``TypeError``/``ValueError`` as "not a CKR6
result" and ignores the text. These tests pin the *reason* for each rejection, which is the only way
to show that each guard is reachable and distinct (many guards are individually redundant with the
final exact-rendering comparison), plus the exact size and length boundaries.
"""
from __future__ import annotations

import base64
import json
import re

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

from test_ckr6_v6_technical_ci import HEAD, REPO, observe

MAX = bridge.MAX_RESULT_COMMENT_BYTES
MARKER = bridge.CKR6_RESULT_MARKER
BASE = {
    "operation": "issue-start", "repository": REPO, "issue_number": 4339, "status": "sufficient",
    "selected_lesson_ids": ["LL-53"],
    "selected_lessons": [{"lesson_id": "LL-53", "selection_reason_codes": ["target-path-match"]}],
}
PROJECTION = {
    "pr": 4339, "issue": 4190, "head": HEAD, "base": "b" * 40, "request": 777, "anchors": [],
    "sources": {"LL-53": ["https://www.notion.so/" + "c" * 32]}, "readback": {"LL-53": "verified"},
}
CI_PREFIX, EV_PREFIX = bridge._CARD_TECHNICAL_CI_PREFIX, bridge._CARD_PROJECTION_PREFIX
SUFFIX = bridge._CARD_PAYLOAD_SUFFIX


def _sealed(projection):
    return evidence.seal_source_projection(projection, {**BASE, "request_comment_id": 777}, "test-signer")


def v4():
    return bridge.serialize_ckr6_result_comment(BASE, request_comment_id=777, presentation_card=True)


def v6(*, ci=True):
    return bridge.serialize_ckr6_result_comment(
        BASE, request_comment_id=777, presentation_card=True, card_projection=_sealed(PROJECTION),
        technical_ci=observe() if ci else None)


def v5():
    return bridge.serialize_ckr6_result_comment(
        BASE, request_comment_id=777, presentation_card=True,
        card_projection=_sealed({**{k: PROJECTION[k] for k in ("request", "sources", "readback")}, "issue": 4339}))


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def with_line(body: str, index: int, line: str) -> str:
    lines = body.split("\n")
    lines[index] = line
    return "\n".join(lines)


def swap_version(body: str, new: str) -> str:
    """Change only the data-line marker version (any digit width)."""
    assert re.fullmatch(r"v\d+", new) and "card-data:v" in body
    swapped = re.sub(r"card-data:v\d+ ", f"card-data:{new} ", body, count=1)
    assert swapped != body or f"card-data:{new} " in body
    return swapped


def reject(body, message, *, cause=None, error=ValueError):
    with pytest.raises(error) as caught:
        bridge.parse_ckr6_result_comment(body)
    assert str(caught.value) == message
    if cause is not None:
        assert str(caught.value.__cause__) == cause
    return caught.value


def padded_card(extra: int):
    """A canonical card whose payload is exactly MAX-1+extra bytes (marker line included)."""
    prefix = (MARKER + "\n").encode()

    def build(n):
        payload = {**BASE, "request_comment_id": 777, "reason_codes": ["x" * n]}
        return payload, bridge._canonical_result_json(payload)

    n = 1
    n += MAX - len(prefix) - len(build(n)[1].encode()) + extra
    payload, serialized = build(n)
    assert len(prefix) + len(serialized.encode()) == MAX + extra
    return payload, bridge._card_result_body(payload, serialized)


# ----------------------------------------------------------------- accepted forms
@pytest.mark.parametrize("make", [v4, v5, v6, lambda: v6(ci=False)])
def test_every_valid_card_form_round_trips(make):
    body = make()
    assert bridge.parse_ckr6_result_comment(body)["request_comment_id"] == 777


def test_payload_exactly_at_the_comment_limit_is_accepted_and_one_byte_more_is_not():
    payload, body = padded_card(0)
    assert bridge.parse_ckr6_result_comment(body) == payload
    _, too_big = padded_card(1)
    reject(too_big, "CKR6 result card payload exceeds the bounded comment size")
    # The limit counts the marker line plus the payload, not the card wrapper around it.
    assert len(body.encode()) > MAX


# ----------------------------------------------------------------- each guard, by reason
def test_non_string_and_non_result_bodies():
    reject(b"x", "comment body must be str", error=TypeError)
    reject(None, "comment body must be str", error=TypeError)
    reject("x", "comment is not a CKR6 result comment")
    reject(MARKER, "comment is not a CKR6 result comment")


def test_card_size_budget_is_checked_before_decoding():
    card = v4()
    reject(card + " " * (2 * MAX), "CKR6 result card exceeds the bounded comment size")
    over = card + " " * (2 * MAX - len(card.encode()) + 1)
    assert len(over.encode()) == 2 * MAX + 1
    reject(over, "CKR6 result card exceeds the bounded comment size")
    exact = card + " " * (2 * MAX - len(card.encode()))
    assert len(exact.encode()) == 2 * MAX
    # Exactly at the budget it is within it; it then fails for a different reason (not the canonical rendering).
    reject(exact, "CKR6 result card does not match its canonical payload")


def test_legacy_receipt_is_two_lines_of_canonical_compact_json():
    payload = {**BASE, "request_comment_id": 777}
    line = bridge._canonical_result_json(payload)
    assert bridge.parse_ckr6_result_comment(MARKER + "\n" + line) == payload
    reject(MARKER + "\n" + line + "\n", "CKR6 result comment must contain exactly two lines")
    reject(MARKER + "\n" + line + "\n" + line, "CKR6 result comment must contain exactly two lines")
    reject(MARKER + "\n" + json.dumps(payload), "CKR6 result payload must be canonical compact JSON")
    reject(MARKER + "\n" + "[]", "CKR6 result payload must be canonical compact JSON")
    reject(MARKER + "\n" + '{"a":' * 200000, "CKR6 result payload nesting exceeds parser limits")


def test_card_data_line_must_be_strictly_base64_and_end_with_the_suffix():
    lines = v4().split("\n")
    data = lines[1]
    malformed = "CKR6 result card data is malformed"
    reject(with_line(v4(), 1, data[:-len(SUFFIX)] + "x"), malformed)   # wrong suffix
    cut = len(bridge._CARD_PAYLOAD_PREFIX) + 8
    reject(with_line(v4(), 1, data[:cut] + "!" + data[cut:]), malformed)     # non-alphabet, would be skipped
    reject(with_line(v4(), 1, data[:cut] + "\t" + data[cut:]), malformed)
    reject(with_line(v4(), 1, data[:-len(SUFFIX)] + "=" + SUFFIX), malformed)  # bad padding
    reject(with_line(v4(), 1, data[:cut] + data[cut + 1:]), malformed)           # truncated group
    # Valid base64 of non-UTF-8 bytes is also "malformed", never a crash.
    reject(with_line(v4(), 1, bridge._CARD_PAYLOAD_PREFIX + base64.b64encode(b"\xff\xfe").decode() + SUFFIX), malformed)


def test_card_evidence_line_must_be_strictly_base64_json():
    body = v6()
    line = body.split("\n")[2]
    cut = len(EV_PREFIX) + 8
    message = "CKR6 card evidence is malformed"
    reject(with_line(body, 2, line[:cut] + "!" + line[cut:]), message)
    reject(with_line(body, 2, EV_PREFIX + b64("{") + SUFFIX), message)
    reject(with_line(body, 2, EV_PREFIX + base64.b64encode(b"\xff").decode() + SUFFIX), message)


def test_card_evidence_line_needs_both_its_prefix_and_its_suffix():
    body = v6(ci=False)
    line = body.split("\n")[2]
    needs = "CKR6 source card requires authenticated source evidence"
    reject(with_line(body, 2, line[:-len(SUFFIX)]), needs)            # prefix, no suffix
    reject(with_line(body, 2, line[len(EV_PREFIX) - 1:]), needs)      # suffix, no prefix
    reject(with_line(body, 2, ""), needs)


def test_every_known_card_marker_is_matched_by_the_version_agnostic_slice_pattern():
    prefixes = {getattr(bridge, f"_CARD_{name}_PREFIX") for name in
                ("PAYLOAD", "V5", "V6", "V7", "V8", "PUBLIC_GUIDANCE")}
    assert len(prefixes) == 6
    assert all(bridge._CARD_MARKER.match(prefix).group() == prefix for prefix in prefixes)


def test_a_wider_marker_version_still_slices_the_data_exactly(monkeypatch):
    expected = bridge.parse_ckr6_result_comment(v6(ci=False))
    wider = "<!-- agent-os-ckr6-card-data:v10 "
    monkeypatch.setattr(bridge, "_CARD_V6_PREFIX", wider)
    body = v6(ci=False)
    assert wider in body and len(wider) == len(bridge._CARD_V5_PREFIX) + 1
    assert bridge.parse_ckr6_result_comment(body) == expected


def test_marker_version_must_agree_with_the_evidence_it_carries():
    reject(swap_version(v4(), "v9"), "CKR6 v9 requires approved-guidance evidence")
    reject(swap_version(v4(), "v6"), "CKR6 source card requires authenticated source evidence")
    reject(swap_version(v4(), "v5"), "CKR6 source card requires authenticated source evidence")
    reject(swap_version(v6(ci=False), "v5"), "CKR6 v5 card cannot claim exact PR scope")
    reject(swap_version(v5(), "v6"), "CKR6 v6 card requires exact PR scope")
    reject(swap_version(v6(ci=False), "v4"), "CKR6 v4 card cannot carry source evidence")
    guided = with_line(v6(ci=False), 2, EV_PREFIX + b64(json.dumps({"public_guidance": {}, "readback": {}})) + SUFFIX)
    reject(guided, "CKR6 public guidance requires v9 marker")
    reject(swap_version(guided, "v9"), "CKR6 card evidence is invalid")


def test_v9_requires_both_public_guidance_and_readback():
    for projection in ({"readback": {}}, {"public_guidance": {}}, [], None):
        text = swap_version(v6(), "v9")
        if projection is not None:
            text = with_line(text, 2, EV_PREFIX + b64(json.dumps(projection)) + SUFFIX)
        reject(text, "CKR6 v9 requires approved-guidance evidence")


def test_changed_visible_card_text_is_not_the_canonical_rendering():
    reject(v4().replace("Applicable guidance selected", "Applicable guidance selecte"),
           "CKR6 result card does not match its canonical payload")


# ----------------------------------------------------------------- technical CI line
def ci_line(body):
    return body.split("\n")[3]


def with_ci(encoded: str, suffix: str = SUFFIX):
    return with_line(v6(), 3, CI_PREFIX + encoded + suffix)


def test_technical_ci_line_shape():
    malformed = "CKR6 technical CI data is malformed"
    reject(with_line(v6(), 3, ci_line(v6())[:-len(SUFFIX)] + "x"), malformed)
    # A CI line is only allowed on a PR-scoped (v6) card.
    on_v5 = "\n".join(v5().split("\n")[:3] + [ci_line(v6())] + v5().split("\n")[3:])
    reject(on_v5, malformed)


def test_technical_ci_encoded_length_budget_is_exact():
    over = "CKR6 technical CI data exceeds budget"
    reject(with_ci(""), over)                                   # 0 is not allowed
    reject(with_ci("A" * 11001), over)                          # one over the encoded budget
    # At the budget (11000) and at one byte it is a *different* failure, not the budget.
    assert str(reject(with_ci("A" * 11000), "CKR6 technical CI data is malformed").__cause__) == over
    reject(with_ci("A"), "CKR6 technical CI data is malformed")  # 1 char: allowed length, undecodable
    assert not isinstance(reject(with_ci("A"), "CKR6 technical CI data is malformed").__cause__, type(None))


def test_technical_ci_decoded_size_budget_is_exact():
    def sized(n):
        pad = n - len(json.dumps({"a": ""}, separators=(",", ":")))
        return b64(json.dumps({"a": "x" * pad}, separators=(",", ":")))
    malformed = "CKR6 technical CI data is malformed"
    assert str(reject(with_ci(sized(8193)), malformed).__cause__) == "CKR6 technical CI data exceeds budget"
    # 8192 bytes is within budget: it fails later, at the exact-rendering comparison, not at the budget.
    at_limit = sized(8192)
    assert len(base64.b64decode(at_limit)) == 8192
    error = None
    try:
        bridge.parse_ckr6_result_comment(with_ci(at_limit))
    except (TypeError, ValueError) as exc:
        error = exc
    assert error is not None
    assert str(error.__cause__) != "CKR6 technical CI data exceeds budget"


def test_technical_ci_must_be_strict_base64_utf8_canonical_json():
    malformed = "CKR6 technical CI data is malformed"
    good = ci_line(v6())[len(CI_PREFIX):-len(SUFFIX)]
    cut = 8
    reject(with_ci(good[:cut] + "!" + good[cut:]), malformed)                       # non-alphabet char
    reject(with_ci(base64.b64encode(b"\xff\xfe").decode()), malformed)              # not UTF-8
    reject(with_ci(b64("{")), malformed)                                            # not JSON
    decoded = base64.b64decode(good).decode()
    spaced = json.dumps(json.loads(decoded), indent=1)
    assert spaced != decoded
    err = reject(with_ci(b64(spaced)), malformed)
    assert str(err.__cause__) == "CKR6 technical CI data is not canonical"
    reject(with_ci(b64("[]")), "CKR6 technical CI observation is invalid")


# ----------------------------------------------------------------- public guidance validation reasons
def test_public_guidance_validation_reports_which_check_failed():
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    from test_ckr6_v6_field_provenance import _payload

    rev, advice, guardrail = "2026-11-20T10:00:00Z", "Check the cursor.", "A cursor alone is not completeness."
    good = {"what_to_do_next_time": advice, "guardrail": guardrail}
    payload = _payload()
    value = {"public_guidance": {"LL-53": good}, "readback": {"LL-53": "verified"}}

    def check(v, p, message, *, cause=False):
        with pytest.raises(ValueError) as caught:
            evidence._validate_public_guidance(v, p)
        assert str(caught.value) == message
        assert (caught.value.__cause__ is not None) is cause

    for bad in ({}, [], None, {f"LL-{n}": good for n in range(100, 140)}):
        check({"public_guidance": bad, "readback": {}}, payload, "CKR6 public guidance is invalid")
    check(value, payload, "CKR6 public guidance lacks selection provenance", cause=True)

    for item in payload["selected_lessons"]:
        item.update(source_revision=rev, guidance_sha256=guidance_digest(item["lesson_id"], rev, advice, guardrail))
    assert evidence._validate_public_guidance(value, payload) is None
    mismatch = "CKR6 public guidance does not match verified selection"
    check({**value, "public_guidance": {"LL-99": good}}, payload, mismatch)                 # not selected
    check({**value, "readback": {"LL-53": "read-failed"}}, payload, mismatch)              # not verified
    check({**value, "public_guidance": {"LL-53": {"guardrail": guardrail}}}, payload, mismatch)  # fields invalid
    check({**value, "public_guidance": {"LL-53": {**good, "guardrail": "other"}}}, payload, mismatch)  # digest differs
