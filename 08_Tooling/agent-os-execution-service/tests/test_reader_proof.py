import base64

import pytest

from reader_proof import unwrap_receipt
from test_ckr6_result_consumption import _comment, _consume, _result

_CARD = "## CKR6 review summary\n\n🟡 **Review**\n"


def _envelope(receipt, card=_CARD):
    encoded = base64.b64encode(receipt.encode()).decode()
    return f"<!-- agent-os-ckr6-result:v2 {encoded} -->\n\n{card}"


def test_legacy_receipt_reads_byte_for_byte():
    old = _comment(_result())
    assert unwrap_receipt(old["body"]) == old["body"]
    assert _consume({**old, "body": unwrap_receipt(old["body"])}) == _consume(old)


def test_v2_reads_same_trusted_record_and_unmodified_v1_reader_refuses_it():
    old = _comment(_result())
    newer = {**old, "body": _envelope(old["body"])}
    with pytest.raises(ValueError):
        _consume(newer)
    assert _consume({**newer, "body": unwrap_receipt(newer["body"])}) == _consume(old)


@pytest.mark.parametrize("change", [
    {"user": {"login": "github-actions[bot]", "id": 123, "type": "Bot"}},
    {"updated_at": "2026-11-11T10:01:30Z"},
    {"issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/2426"},
])
def test_wrapping_does_not_change_existing_evidence_refusals(change):
    old = {**_comment(_result()), **change}
    row = {**old, "body": unwrap_receipt(_envelope(old["body"]))}
    with pytest.raises(ValueError) as legacy:
        _consume(old)
    with pytest.raises(ValueError) as wrapped:
        _consume(row)
    assert str(legacy.value) == str(wrapped.value)


@pytest.mark.parametrize("receipt, card", [
    ("ordinary nonreceipt", _CARD),
    ("ordinary nonreceipt", ""),
    ("ordinary nonreceipt", _CARD + "a" * 16384),
])
def test_invalid_or_oversize_wrapping_refuses(receipt, card):
    with pytest.raises(ValueError):
        unwrap_receipt(_envelope(receipt, card))


def test_v2_does_not_change_request_binding():
    old = _comment(_result(), request_comment_id=1002)
    row = {**old, "body": unwrap_receipt(_envelope(old["body"]))}
    with pytest.raises(ValueError):
        _consume(row)
