"""Regression oracles for advisory display; all providers are local fakes."""
from copy import deepcopy
from hashlib import sha256
import json
from types import MappingProxyType

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge
from test_ckr6_card_visual import _projection as visual_projection, _result
from test_ckr6_issue_scope_context import _body, _issue, _live_subject_inputs, ISSUE, PATH, REPO


@pytest.mark.parametrize("files", [[PATH, PATH], ["", PATH], [" " + PATH], ["./" + PATH]])
def test_issue_scope_rejects_normalized_away_required_file_defects(files):
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(_body([json.dumps(path) for path in files]))) is None


def test_exact_public_issue_identity_and_calendar_date():
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(html_url=None)) is None
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(updated_at="2026-02-30T11:21:00Z")) is None
    live = MappingProxyType(_issue())
    assert evidence._verified_issue_scope(REPO, ISSUE, live)["body_sha256"] == sha256(
        live["body"].encode()
    ).hexdigest()


def test_card_displays_each_github_context_destination_once():
    projection = visual_projection()
    issue_url, pr_url = f"https://github.com/{REPO}/issues/4190", f"https://github.com/{REPO}/pull/4308"
    payload = dict(_result(("definition-case-matched",)), request_comment_id=777,
                   canonical_github_refs=[issue_url, pr_url])
    saved = deepcopy((projection, payload))
    card = bridge._result_card(payload, projection=projection)
    assert card.count(f"]({issue_url})") == card.count(f"]({pr_url})") == 1
    assert (projection, payload) == saved


def test_each_anchored_lesson_gets_one_limit_even_with_two_matches():
    p = visual_projection()
    p["anchors"].append(dict(p["anchors"][0], changed_line=45))
    card = bridge._result_card(dict(_result(), request_comment_id=777), projection=p)
    assert card.count("A code match does not prove the lesson was followed.") == 1
    assert "**Code evidence:**" in card and "[Code line 45]" in card


def test_strict_anchors_handle_unhashable_source_and_duplicate_anchor():
    payload = dict(_result(), request_comment_id=777)
    p = visual_projection()
    p["sources"]["LL-53"] = [{}]
    with pytest.raises(ValueError, match="source"):
        evidence.validate_projection(p, payload)
    p = visual_projection()
    p["anchors"].append(deepcopy(p["anchors"][0]))
    with pytest.raises(ValueError, match="anchor"):
        evidence.validate_projection(p, payload)


def test_bad_currency_shape_is_not_current(monkeypatch):
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: visual_projection())
    p = visual_projection()
    p["anchors"] = None
    assert evidence.projection_is_current({}, None, p, None) is False


def test_dropped_card_has_only_finite_diagnostic_and_bare_receipt(monkeypatch, capsys):
    def bad(*args, **kwargs):
        raise RuntimeError("private-fixture-value")
    result = _result()
    result.pop("request_comment_id")
    bare = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    monkeypatch.setattr(bridge, "_card_visual_style", bad)
    assert bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
    ) == bare
    assert capsys.readouterr().err.strip() == "ckr6-card: render-unavailable"


def test_default_receipt_ignores_presentation_only_data(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("disabled card evaluated rendering")
    result = _result()
    result.pop("request_comment_id")
    bare = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    monkeypatch.setattr(bridge, "_card_result_body", forbidden)
    assert bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, card_projection=visual_projection()
    ) == bare
    assert len(bare.splitlines()) == 2


def test_issue_scope_delegates_to_real_scanner(monkeypatch):
    from scripts.agent_os_issue_acceptance import parse_issue

    original = parse_issue.scan_issue_metadata
    seen = []
    def scan(body, **kwargs):
        seen.append(body)
        return original(body, **kwargs)
    monkeypatch.setattr(parse_issue, "scan_issue_metadata", scan)
    body = _body()
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(body))["required_files"] == [PATH]
    assert seen == [body]
