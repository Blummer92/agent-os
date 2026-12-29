"""Producer/consumer contract for CKR6 card parent-issue context (#4310).

Reproduces ``ckr6-card: projection-no-verified-scope`` from run 49385929970:
the public body of PR #4352 as published at 2026-12-14T20:32Z (the CKR6
request time) carried one line-anchored ``Part of #3690`` claim plus ordinary
informational mentions. The mutation gate's parent parser
(``_linked_issue_from_pr_body``) and the canonical acceptance parser
(``parse_linked_issue_result``) both classify those mentions as
non-authoritative, but the card's display consumer treated every mention as a
competing parent and discarded the verified PR/head projection.

These tests use both real parsers and the real exact-head binder; only the
GitHub transport is a recorded in-memory reader. Display context never grants
closure, gate or authorization authority.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from scripts.agent_os_issue_acceptance.parse_pr import parse_linked_issue_result

REPO = "Blummer92/agent-os"
PR = 4352
PARENT = 3690
HEAD = "cf6525d2978a94c0e9bd7b6161f42e13a96df7fc"  # exact head named by request 7712976365
TITLE = "fix(3690): prove timestamp-only post-approval identity refresh"
BODY_4352 = (Path(__file__).parent / "fixtures" / "ckr6_pr4352_body_20261214T2032Z.txt").read_text(
    encoding="utf-8"
)
TASK_REFERENCE = (
    f"Review PR #{PR} exact head {HEAD}. Retrieve applicable Notion lessons for governance "
    "simplification, timestamp-only repository evidence drift, canonical identity verification, "
    "approval applicability, and production integration QA. Selection only; do not merge, mark "
    "Ready, bypass gates, or publish a lesson."
)


def _inputs(body=BODY_4352, *, head=HEAD, live_head=HEAD, pr=PR, title=TITLE, parent_number=PARENT):
    event = {"issue": {"number": pr, "pull_request": {}}, "comment": {"id": 7712976365}}
    envelope = SimpleNamespace(
        task_reference=TASK_REFERENCE.replace(HEAD, head).replace(f"#{PR}", f"#{pr}"),
        repository=REPO, issue_number=pr,
    )
    pull = {
        "number": pr, "state": "open", "body": body, "title": title,
        "head": {"sha": live_head, "ref": "agent/3690-timestamp-identity-proof-20261214",
                 "repo": {"full_name": REPO}},
        "base": {"sha": "b" * 40, "ref": "main", "repo": {"full_name": REPO}},
    }
    reads = []
    github = SimpleNamespace(
        read_pull=lambda n: (reads.append(("pull", n)), pull)[1],
        read_issue=lambda n: (reads.append(("issue", n)), {
            "number": n, "updated_at": "2026-12-14T19:00:00Z",
            "html_url": f"https://github.com/{REPO}/issues/{n}", "body": "",
        })[1],
    )
    return event, envelope, github, reads


def test_recorded_pr4352_body_reproduces_the_parser_disagreement():
    """Both producers agree the mentions are informational; only Part-of links."""
    from agent_os_execution_service.ckr6_mutation_gate import _linked_issue_from_pr_body

    assert _linked_issue_from_pr_body(BODY_4352) == PARENT
    parsed = parse_linked_issue_result(BODY_4352, TITLE)
    assert parsed.issue_number is None  # never closure authority
    assert not parsed.explicit_candidates
    assert parsed.reasons[0].startswith("Only non-authoritative issue references were detected:")
    assert {ref.issue_number for ref in parsed.bare_references} >= {PARENT, 4271, 1614, PR}
    assert all(ref.keyword is None for ref in parsed.bare_references)


def test_recorded_pr4352_request_projects_verified_pr_and_parent():
    event, envelope, github, reads = _inputs()
    projection = evidence.build_issue_scope_projection(event, envelope, github)
    assert projection is not None, "projection-no-verified-scope regression"
    assert (projection["pr"], projection["issue"], projection["head"]) == (PR, PARENT, HEAD)
    assert projection["anchors"] == [] and projection["sources"] == {}
    assert reads == [("pull", PR), ("issue", PARENT)]


@pytest.mark.parametrize("body", [
    "Part of #4309.\n\nSee #1614 and PR #4271 for history.",
    "- Part of #4309\n\nInspected #1614, #1615 and #2409.",
    "Part of: https://github.com/Blummer92/agent-os/issues/4309\n\nBaseline #4271.",
    # Prose naming the same parent with a closing verb is not GitHub-effective
    # and matches the gate's closing_looking <= linked rule (live #4352 body).
    "Part of #4309.\n\nRemain Draft; do not merge, Ready, close #4309, or bypass gates.",
])
def test_single_part_of_parent_survives_informational_mentions(body):
    parsed = parse_linked_issue_result(body)
    assert parsed.issue_number is None
    assert evidence._report_only_parent_context(parsed, 4309, body) == 4309


@pytest.mark.parametrize("body,issue", [
    # Two linkage claims: ambiguous in the gate parser.
    ("Part of #4309\nPart of #4310", 4309),
    # A closing claim elsewhere: canonical RESOLVED to another issue.
    ("Part of #4309\nFixes #4310", 4309),
    # A keyworded, closing-looking mention is not informational.
    ("Part of #4309\nThis resolves #4310 later.", 4309),
    ("Part of #4309\nDo not close #4309 or resolve #4310.", 4309),
    # A qualified Non-closing directive naming two linked issues.
    ("Part of #4309\nNon-closing: #4309, #4310", 4309),
    # A dangling Non-closing directive fails canonical validation.
    ("Part of #4309\nSee #4311\nNon-closing: #4309", 4309),
    # A cross-repository parent binds nothing here.
    ("Part of Blummer92/other#4309", 4309),
    ("Part of https://github.com/other/repo/issues/4309\nSee #4309", 4309),
    # Closing plus a Non-closing contradiction.
    ("Fixes #4309\nNon-closing: #4309", 4309),
    # Mentions without any line-anchored linkage claim.
    ("See #4309 and #4310", 4309),
    ("See #4309", 4309),
    # Inline Part-of prose is not a line-anchored claim.
    ("This is part of #4309.", 4309),
    # Code, quotes and comments cannot carry a claim.
    ("```\nPart of #4309\n```\nSee #4309", 4309),
    ("> Part of #4309\nSee #4309", 4309),
    ("<!-- Part of #4309 -->\nSee #4309", 4309),
    # A gate parent that differs from the requested parent.
    ("Part of #4309\nSee #4310", 4310),
    # Absent or malformed body.
    ("", 4309),
])
def test_ambiguous_or_unlinked_parent_context_stays_denied(body, issue):
    assert evidence._report_only_parent_context(
        parse_linked_issue_result(body), issue, body,
    ) is None


@pytest.mark.parametrize("title,body", [
    # The gate parser reads only the body; a closing-looking title naming
    # another issue must still deny the display parent.
    ("Fixes #4310: card repair", "Part of #4309\n\nSee #1614."),
    ("Resolves https://github.com/Blummer92/agent-os/issues/4310", "Part of #4309"),
    # A closing-looking reference into another repository is invisible to
    # the gate parser, even when it reuses the parent's number.
    ("card repair", "Part of #4309\nThis fixes Blummer92/other#4309 too."),
    # GitHub-effective closing references hidden from both producers by
    # markdown masking (independent QA, #4310).
    ("card repair", "Part of #4309\n`Fixes #4310`"),
    ("card repair", "Part of #4309\n\n```\nFixes #4310\n```"),
    ("card repair", "Part of #4309\n\n> Fixes #4310"),
    ("card repair", "Part of #4309\n<!-- Fixes #4310 -->"),
])
def test_closing_looking_mentions_outside_the_gate_parser_deny(title, body):
    parsed = parse_linked_issue_result(body, title)
    assert parsed.issue_number is None
    assert evidence._report_only_parent_context(parsed, 4309, body, title) is None


def test_same_parent_closing_looking_title_is_not_a_competing_claim():
    body = "Part of #4309\n\nSee #1614."
    title = "Closes #4309 eventually (not this PR)"
    parsed = parse_linked_issue_result(body, title)
    assert evidence._report_only_parent_context(parsed, 4309, body, title) == 4309


def test_non_text_title_is_denied():
    body = "Part of #4309"
    assert evidence._report_only_parent_context(
        parse_linked_issue_result(body), 4309, body, None) is None


@pytest.mark.parametrize("body", [None, 4309, b"Part of #4309"])
def test_non_text_body_is_denied(body):
    assert evidence._report_only_parent_context(
        parse_linked_issue_result("Part of #4309"), 4309, body,
    ) is None


def test_stale_exact_head_is_still_refused_after_parent_repair():
    event, envelope, github, _ = _inputs(live_head="d" * 40)
    with pytest.raises(ValueError, match="pr-head-not-current"):
        evidence.build_issue_scope_projection(event, envelope, github)


def test_self_referencing_parent_is_ambiguous():
    event, envelope, github, _ = _inputs(body=f"Part of #{PR}\n\nSee #{PARENT}.")
    with pytest.raises(ValueError, match="ambiguous"):
        evidence.build_issue_scope_projection(event, envelope, github)


def test_request_without_exact_head_or_with_two_prs_has_no_scope():
    event, envelope, github, reads = _inputs()
    envelope.task_reference = f"Review PR #{PR} and PR #4271 at {HEAD}."
    assert evidence.build_issue_scope_projection(event, envelope, github) is None
    envelope.task_reference = f"Review PR #{PR}."
    assert evidence.build_issue_scope_projection(event, envelope, github) is None
    assert reads == []


def test_projection_reads_live_title_for_effective_closing_references():
    event, envelope, github, _ = _inputs(title="Fixes #4271: timestamp identity")
    assert evidence.build_issue_scope_projection(event, envelope, github) is None
