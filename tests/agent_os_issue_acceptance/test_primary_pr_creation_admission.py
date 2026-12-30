import json
from pathlib import Path

import pytest

from scripts.agent_os_issue_acceptance import (
    exact_file_draft_route as route,
    primary_pr_creation_admission as admission,
)
from scripts.agent_os_issue_acceptance.primary_pr_creation_admission import (
    ActivePrimaryPr,
    BatchIssuePrimaryPrEvidence,
    PrimaryPrCreationAction,
    evaluate_batch_primary_pr_packaging,
    evaluate_primary_pr_creation_admission,
    live_primary_issue_link_failure,
)


def pr(number: int) -> ActivePrimaryPr:
    return ActivePrimaryPr(
        pull_request_number=number,
        branch=f"agent/{number}-fixture",
        head_sha=f"{number % 16:x}" * 40,
    )


def test_no_active_primary_pr_admits_creation_without_granting_write_authority() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2612,
        issue_open=True,
        evidence_current=True,
        active_primary_prs=(),
        changed_files=1,
        in_scope_changed_files=1,
        proposed_title="Fixture change",
        proposed_body="Part of #2612",
    )
    assert result.creation_admitted is True
    assert result.action is PrimaryPrCreationAction.CREATE_PRIMARY_PR
    assert result.existing_pull_request_number is None
    assert result.github_writes_authorized is False





def test_zero_net_diff_cannot_materialize_an_ordinary_primary_pr() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2593,
        issue_open=True,
        evidence_current=True,
        active_primary_prs=(),
        changed_files=0,
        in_scope_changed_files=0,
    )
    assert result.creation_admitted is False
    assert result.action is PrimaryPrCreationAction.MANUAL_RECONCILIATION
    assert result.reason_codes == ("primary-pr.empty-implementation-diff",)


def test_out_of_scope_only_diff_cannot_materialize_primary_pr() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2593,
        issue_open=True,
        evidence_current=True,
        active_primary_prs=(),
        changed_files=2,
        in_scope_changed_files=0,
    )
    assert result.creation_admitted is False
    assert result.reason_codes == ("primary-pr.no-in-scope-diff",)


def test_explicit_canonical_no_diff_contract_preserves_exception() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2593,
        issue_open=True,
        evidence_current=True,
        active_primary_prs=(),
        changed_files=0,
        in_scope_changed_files=0,
        canonical_no_diff_permitted=True,
        proposed_title="Fixture change",
        proposed_body="Part of #2593",
    )
    assert result.creation_admitted is True
    assert result.action is PrimaryPrCreationAction.CREATE_PRIMARY_PR


def test_existing_implementation_branch_without_active_pr_fails_closed() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2612,
        issue_open=True,
        evidence_current=True,
        active_primary_prs=(),
        changed_files=1,
        in_scope_changed_files=1,
        branch_exists=True,
    )
    assert result.creation_admitted is False
    assert result.action is PrimaryPrCreationAction.MANUAL_RECONCILIATION
    assert result.reason_codes == ("primary-pr.branch-without-active-pr",)


def test_batch_packaging_preserves_branch_without_pr_fail_closed_behavior() -> None:
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(
            BatchIssuePrimaryPrEvidence(
                issue_number=2612,
                issue_open=True,
                objective_ref="objective/branch-claim",
                changed_files=1,
                in_scope_changed_files=1,
                active_primary_prs=(),
                branch_exists=True,
            ),
        ),
        evidence_current=True,
    )
    assert result.packaging_admitted is False
    assert result.per_issue_admissions[0][1].action is PrimaryPrCreationAction.MANUAL_RECONCILIATION
    assert result.reason_codes == ("primary-pr.branch-without-active-pr",)


def test_one_active_primary_pr_reuses_existing_lineage() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2609,
        issue_open=True,
        evidence_current=True,
        active_primary_prs=(pr(2610),),
        changed_files=1,
        in_scope_changed_files=1,
    )
    assert result.creation_admitted is False
    assert result.action is PrimaryPrCreationAction.REUSE_EXISTING_PRIMARY_PR
    assert result.existing_pull_request_number == 2610
    assert result.reason_codes == ("primary-pr.existing-active",)


def test_2609_duplicate_pr_reproduction_fails_closed() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2609,
        issue_open=True,
        evidence_current=True,
        active_primary_prs=(pr(2610), pr(2611)),
        changed_files=1,
        in_scope_changed_files=1,
    )
    assert result.creation_admitted is False
    assert result.action is PrimaryPrCreationAction.MANUAL_RECONCILIATION
    assert result.reason_codes == ("primary-pr.multiple-active",)


def test_stale_evidence_never_admits_creation() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2612,
        issue_open=True,
        evidence_current=False,
        active_primary_prs=(),
        changed_files=1,
        in_scope_changed_files=1,
    )
    assert result.creation_admitted is False
    assert result.reason_codes == ("primary-pr-evidence.stale",)


def test_closed_issue_never_admits_creation() -> None:
    result = evaluate_primary_pr_creation_admission(
        issue_number=2612,
        issue_open=False,
        evidence_current=True,
        active_primary_prs=(),
        changed_files=1,
        in_scope_changed_files=1,
    )
    assert result.creation_admitted is False
    assert result.reason_codes == ("issue.not-open",)


def issue(number: int, objective_ref: str, *active: ActivePrimaryPr) -> BatchIssuePrimaryPrEvidence:
    return BatchIssuePrimaryPrEvidence(
        issue_number=number,
        issue_open=True,
        objective_ref=objective_ref,
        changed_files=1,
        in_scope_changed_files=1,
        active_primary_prs=active,
        proposed_title="Fixture change",
        proposed_body=f"Part of #{number}",
    )


def test_2447_independent_batch_issues_require_separate_primary_prs() -> None:
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(
            issue(2442, "objective/candidate-packet-identity"),
            issue(2443, "objective/candidate-packet-transport"),
        ),
        evidence_current=True,
    )
    assert result.packaging_admitted is False
    assert result.reason_codes == ("primary-pr.independent-issues-require-separate-prs",)
    assert result.github_writes_authorized is False


def test_2423_2424_simultaneous_selection_does_not_authorize_combined_pr() -> None:
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(
            issue(2423, "objective/acceptance-report-transport"),
            issue(2424, "objective/acceptance-report-rendering"),
        ),
        evidence_current=True,
    )
    assert result.packaging_admitted is False


def test_shared_focused_objective_is_proven_by_canonical_objective_evidence() -> None:
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(
            issue(10, "objective/one-focused-implementation"),
            issue(11, "objective/one-focused-implementation"),
        ),
        evidence_current=True,
    )
    assert result.packaging_admitted is True
    assert result.reason_codes == ("primary-pr.shared-focused-objective-proven",)


def test_shared_objective_cannot_be_asserted_without_canonical_evidence() -> None:
    try:
        BatchIssuePrimaryPrEvidence(
            issue_number=10,
            issue_open=True,
            objective_ref="",
            changed_files=1,
            in_scope_changed_files=1,
            active_primary_prs=(),
        )
    except ValueError as exc:
        assert "objective_ref" in str(exc)
    else:  # pragma: no cover - the guard must reject unproven objective evidence
        assert False, "empty objective evidence must not admit packaging"


def test_2447_second_execution_wave_reuses_the_existing_primary_pr() -> None:
    """#2688-#2695 reproduction: a second batch wave must not open a second primary PR."""
    first_wave = evaluate_batch_primary_pr_packaging(
        issue_evidence=(issue(2688, "objective/lp4-zero-comparable-runs"),),
        evidence_current=True,
    )
    assert first_wave.packaging_admitted is True
    assert first_wave.per_issue_admissions[0][1].action is PrimaryPrCreationAction.CREATE_PRIMARY_PR

    second_wave = evaluate_batch_primary_pr_packaging(
        issue_evidence=(issue(2688, "objective/lp4-zero-comparable-runs", pr(2703)),),
        evidence_current=True,
    )
    assert second_wave.packaging_admitted is False
    assert second_wave.per_issue_admissions[0][1].action is PrimaryPrCreationAction.REUSE_EXISTING_PRIMARY_PR
    assert second_wave.per_issue_admissions[0][1].existing_pull_request_number == 2703
    assert second_wave.reason_codes == ("primary-pr.existing-active",)


def test_2447_a_different_branch_slug_never_admits_a_second_primary_pr() -> None:
    existing = ActivePrimaryPr(
        pull_request_number=2703,
        branch="agent/2688-lp-fix",
        head_sha="6" * 40,
    )
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(
            BatchIssuePrimaryPrEvidence(
                issue_number=2688,
                issue_open=True,
                objective_ref="objective/lp4-zero-comparable-runs",
                changed_files=1,
                in_scope_changed_files=1,
                active_primary_prs=(existing,),
            ),
        ),
        evidence_current=True,
    )
    assert result.packaging_admitted is False
    assert result.per_issue_admissions[0][1].existing_pull_request_number == 2703


def test_batch_packaging_rejects_stale_evidence_for_every_issue() -> None:
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(
            issue(2442, "objective/shared"),
            issue(2443, "objective/shared"),
        ),
        evidence_current=False,
    )
    assert result.packaging_admitted is False
    assert result.reason_codes == ("primary-pr-evidence.stale",)


def test_batch_packaging_surfaces_multiple_active_primary_prs_for_reconciliation() -> None:
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(issue(2695, "objective/lp4-observation-quality", pr(2710), pr(2722)),),
        evidence_current=True,
    )
    assert result.packaging_admitted is False
    assert result.per_issue_admissions[0][1].action is PrimaryPrCreationAction.MANUAL_RECONCILIATION
    assert result.reason_codes == ("primary-pr.multiple-active",)


# --- #3722: the exact proposed or live PR text must carry the primary link --

TEMPLATE = (Path(__file__).resolve().parents[2] / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
FILLED = TEMPLATE.replace("#N", "#4531")


def _create(**text):
    return evaluate_primary_pr_creation_admission(
        issue_number=4531, issue_open=True, evidence_current=True,
        active_primary_prs=(), changed_files=1, in_scope_changed_files=1, **text,
    )


def test_creation_is_admitted_for_text_that_links_the_admitted_issue():
    result = _create(proposed_title="feat: runtime slices", proposed_body=FILLED)
    assert result.creation_admitted is True
    assert result.github_writes_authorized is False


@pytest.mark.parametrize(("title", "body", "reason"), [
    ("Feat/runtime slices 1 3 2", TEMPLATE, "ckr6-issue-link-missing"),
    ("t", "", "ckr6-issue-link-missing"),
    ("t", "Part of #4531\nPart of #4532", "ckr6-issue-link-ambiguous"),
    ("t", "Part of #4532", "primary-pr.link-target-mismatch"),
    ("Fixes #99", "Part of #4531", "primary-pr.closing-reference-conflict"),
    ("t", "Part of #4531\n<!-- closes #99 -->", "primary-pr.closing-reference-conflict"),
])
def test_creation_is_refused_for_text_that_does_not_link_the_admitted_issue(title, body, reason):
    result = _create(proposed_title=title, proposed_body=body)
    assert result.creation_admitted is False
    assert result.action is PrimaryPrCreationAction.MANUAL_RECONCILIATION
    assert result.reason_codes == (reason,)


def test_proposed_title_and_body_are_supplied_together():
    with pytest.raises(TypeError):
        _create(proposed_title="t")


def _reader(pull, issue=None):
    base = f"https://api.github.com/repos/{route.REPO}"
    records = {f"{base}/pulls/{pull['number']}": pull}
    if issue is not None:
        records[f"{base}/issues/{issue['number']}"] = issue

    def get(url):
        if url not in records:
            raise route.VerificationFailure("api-read-unavailable")
        return records[url]
    return get


def _pull(body=FILLED, **changes):
    return {"number": 4514, "title": "Feat/runtime slices 1 3 2", "body": body,
            "user": {"login": "Blummer92", "id": route.OWNER_ID, "type": "User"}} | changes


OPEN_ISSUE = {"number": 4531, "state": "open"}


def test_live_pull_request_linked_to_one_open_issue_passes():
    assert live_primary_issue_link_failure(4514, _reader(_pull(), OPEN_ISSUE)) is None


@pytest.mark.parametrize(("pull", "issue", "reason"), [
    (_pull(TEMPLATE), OPEN_ISSUE, "ckr6-issue-link-missing"),
    (_pull(None), OPEN_ISSUE, "ckr6-issue-link-missing"),
    (_pull(title="Fixes #99"), OPEN_ISSUE, "primary-pr.closing-reference-conflict"),
    (_pull(), OPEN_ISSUE | {"state": "closed"}, "primary-pr.link-target-not-open-issue"),
    (_pull(), OPEN_ISSUE | {"pull_request": {}}, "primary-pr.link-target-not-open-issue"),
    (_pull(), OPEN_ISSUE | {"number": 1}, "api-read-unavailable"),
    (_pull(), None, "api-read-unavailable"),
])
def test_live_pull_request_without_one_open_primary_issue_fails(pull, issue, reason):
    assert live_primary_issue_link_failure(4514, _reader(pull, issue)) == reason


def test_dependabot_needs_no_fabricated_issue():
    bot = {"login": "dependabot[bot]", "id": 49699333, "type": "Bot"}
    assert live_primary_issue_link_failure(4514, _reader(_pull("Bumps x", user=bot))) is None


@pytest.mark.parametrize("user", [
    {"login": "dependabot[bot]", "id": 1, "type": "Bot"},
    {"login": "dependabot[bot]", "id": 49699333, "type": "User"},
    {"login": "dependabot", "id": 49699333, "type": "Bot"},
    None,
])
def test_only_the_genuine_dependabot_account_is_exempt(user):
    pull = _pull("Bumps x", user=user, title="dependabot: bump x")
    assert live_primary_issue_link_failure(4514, _reader(pull)) == "ckr6-issue-link-missing"


def test_exact_file_draft_keeps_its_existing_owner_grant_route(monkeypatch):
    calls = []
    monkeypatch.setattr(admission.exact_file_draft_route, "verify",
                        lambda number, get, **kw: calls.append((number, kw)))
    pull = _pull("exact-file GitHub Change Request", number=4092)
    assert live_primary_issue_link_failure(4092, _reader(pull)) is None
    assert calls == [(4092, {"check_git": False})]


def test_exact_file_draft_without_a_verified_grant_is_refused():
    pull = _pull("exact-file GitHub Change Request", number=4092)
    assert live_primary_issue_link_failure(4092, _reader(pull)) == "pr-must-be-open-draft"


@pytest.mark.parametrize(("body", "code", "linked"), [(FILLED, 0, True), (TEMPLATE, 1, False)])
def test_linkage_command_reads_the_live_text_and_sets_the_exit_code(monkeypatch, capsys, body, code, linked):
    monkeypatch.setattr(admission.exact_file_draft_route, "_get_json", _reader(_pull(body), OPEN_ISSUE))
    assert admission.main(["--repository", route.REPO, "--pr-number", "4514"]) == code
    assert json.loads(capsys.readouterr().out)["linked"] is linked


def test_linkage_command_refuses_another_repository(capsys):
    assert admission.main(["--repository", "other/repo", "--pr-number", "4514"]) == 1
    assert json.loads(capsys.readouterr().out)["reason_code"] == "repository-not-allowed"

@pytest.mark.parametrize(("body", "advice"), [
    ("Part of #N", "Part of #<number>"),
    ("Part of #4531\n\nFocused fix for #4391.", "closing word"),
])
def test_linkage_command_says_what_to_change(monkeypatch, capsys, body, advice):
    """A correct link plus "fix ... #4391" prose is refused; the reason must be findable."""
    monkeypatch.setattr(admission.exact_file_draft_route, "_get_json",
                        lambda url: {"number": 4514, "title": "t", "body": body, "user": {}})
    assert admission.main(["--repository", "Blummer92/agent-os", "--pr-number", "4514"]) == 1
    assert advice in capsys.readouterr().err


# --- LL-87: closing wording aimed at the linked issue is not a disclaimer ---
# GitHub ignores negation: #4550 said it did not close its linked issue and
# merging it closed that issue anyway. Only the standalone directive may
# carry closing wording, and only for the linked issue.

BODY_4550 = (
    "## Linked issue\n"
    "Part of #4532 (non-closing). Test-only follow-up to AC-2; does not claim "
    "to implement or close #4532.\n\n"
    "## What changed\n"
    "The host fixture now checks cleanup only for socket directories allocated "
    "by launches in that fixture.\n"
)
BODY_3156 = "Part of #2772\n\nThis PR deliberately does **not** close #2772."


@pytest.mark.parametrize(("title", "body", "issue"), [
    ("test(ckr2): isolate lesson host socket cleanup checks (#4532)", BODY_4550, 4532),
    ("t", BODY_3156, 2772),
    ("t", "Part of #4531\nCloses #4531", 4531),
    ("t", "Part of #4531\n\nThis fixes #4531.", 4531),
    ("fix: close #4531", "Part of #4531", 4531),
    ("t", "Closes #4531\n\nThis does not close #4531.", 4531),
    ("t", "Non-closing: #4531\nCloses #4531", 4531),
    ("t", "Part of #4531\n\n`close #4531` in a code span still counts.", 4531),
    # F1: GitHub merge-closes cross-repo targets when the merger has
    # permission there, in prose, standalone, and URL forms alike.
    ("t", "Part of #4531\nThis fixes octo-org/octo-repo#100.", 4531),
    ("t", "Part of #4531\nFixes octo-org/octo-repo#100", 4531),
    ("t", "Part of #4531\nFixes https://github.com/octo-org/octo-repo/issues/100", 4531),
    ("t", "Closes #4531\nFixes octo-org/octo-repo#100", 4531),
    # F5: a directive line carrying trailing negation, and a Non-closing
    # declaration with a trailing period, are contradictions.
    ("t", "Closes #4531? No — it does not, this is partial.", 4531),
    ("t", "Closes #4531\nNon-closing: #4531.", 4531),
])
def test_closing_wording_outside_the_standalone_directive_is_refused(title, body, issue):
    pull = _pull(body, title=title)
    reader = _reader(pull, {"number": issue, "state": "open"})
    assert live_primary_issue_link_failure(4514, reader) == "primary-pr.closing-reference-conflict"


@pytest.mark.parametrize(("title", "body"), [
    ("t", "Closes #4531\n\nSummary."),
    ("t", "Fixes: #4531"),
    ("t", "Resolves #4531"),
    ("t", "Part of #4531\n\nSummary."),
    ("fix(x): thing (#4531)", "Part of #4531"),
    ("t", "Closes #4531."),
    ("t", "Part of #4531\nNon-closing: #4531."),
])
def test_legitimate_linkage_and_standalone_closure_pass(title, body):
    pull = _pull(body, title=title)
    assert live_primary_issue_link_failure(4514, _reader(pull, OPEN_ISSUE)) is None


def test_creation_is_refused_for_the_4550_body_shape():
    result = evaluate_primary_pr_creation_admission(
        issue_number=4532, issue_open=True, evidence_current=True,
        active_primary_prs=(), changed_files=1, in_scope_changed_files=1,
        proposed_title="test(ckr2): isolate lesson host socket cleanup checks (#4532)",
        proposed_body=BODY_4550,
    )
    assert result.creation_admitted is False
    assert result.reason_codes == ("primary-pr.closing-reference-conflict",)


# --- Fix #2 (#3722): admission before publication AND editing ---

SAFE_123 = "Part of #123 (non-closing); #123 remains open."


def _edit(title, body, issue=123):
    return admission.evaluate_primary_pr_text_admission(
        issue_number=issue, proposed_title=title, proposed_body=body,
    )


@pytest.mark.parametrize(("title", "body"), [
    ("t", "Closes #123\n\nSummary."),
    ("t", SAFE_123),
    ("fix(x): thing (#123)", "Part of #123\n\nSummary."),
])
def test_edit_admission_accepts_legitimate_closure_and_safe_non_closing(title, body):
    result = _edit(title, body)
    assert result.admitted is True
    assert result.safe_alternative is None
    assert result.github_writes_authorized is False


@pytest.mark.parametrize(("title", "body", "reason"), [
    ("t", "Part of #123\n\ndoes not close #123", "primary-pr.closing-reference-conflict"),
    ("t", "Part of #123\n\nThis does not claim to implement or close #123.",
     "primary-pr.closing-reference-conflict"),
    ("Fixes #99", "Part of #123", "primary-pr.closing-reference-conflict"),
    ("t", "Part of #123\n\nCloses #99", "ckr6-issue-link-ambiguous"),
    ("t", "Summary only.", "ckr6-issue-link-missing"),
    ("t", "Part of #123\nPart of #124", "ckr6-issue-link-ambiguous"),
    ("t", "Part of #124", "primary-pr.link-target-mismatch"),
    ("t", "Closes #124", "primary-pr.link-target-mismatch"),
])
def test_edit_admission_rejects_unsafe_or_unlinked_text(title, body, reason):
    result = _edit(title, body)
    assert result.admitted is False
    assert result.reason_codes == (reason,)
    assert result.safe_alternative == SAFE_123
    assert result.github_writes_authorized is False


def test_safe_alternative_itself_is_admitted_and_detector_clean():
    from scripts.agent_os_issue_acceptance.parse_pr import (
        detect_github_effective_closing_references,
    )
    assert detect_github_effective_closing_references(SAFE_123, "t") == ()
    assert _edit("t", SAFE_123).admitted is True


def test_creation_without_exact_proposed_text_is_not_admitted():
    result = _create()
    assert result.creation_admitted is False
    assert result.action is PrimaryPrCreationAction.MANUAL_RECONCILIATION
    assert result.reason_codes == ("primary-pr.proposed-text-missing",)
    assert result.safe_alternative == (
        "Part of #4531 (non-closing); #4531 remains open."
    )


def test_creation_rejection_carries_safe_alternative():
    result = evaluate_primary_pr_creation_admission(
        issue_number=4532, issue_open=True, evidence_current=True,
        active_primary_prs=(), changed_files=1, in_scope_changed_files=1,
        proposed_title="test(ckr2): isolate lesson host socket cleanup checks (#4532)",
        proposed_body=BODY_4550,
    )
    assert result.creation_admitted is False
    assert result.safe_alternative == (
        "Part of #4532 (non-closing); #4532 remains open."
    )


def _batch_evidence(body, issue=123):
    return BatchIssuePrimaryPrEvidence(
        issue_number=issue, issue_open=True,
        objective_ref="objective/one-focused-implementation",
        changed_files=1, in_scope_changed_files=1,
        proposed_title="t", proposed_body=body,
    )


def test_batch_packaging_blocks_unsafe_text_and_admits_safe_text():
    unsafe = evaluate_batch_primary_pr_packaging(
        issue_evidence=(_batch_evidence("Part of #123\n\ndoes not close #123"),),
        evidence_current=True,
    )
    assert unsafe.packaging_admitted is False
    assert unsafe.reason_codes == ("primary-pr.closing-reference-conflict",)
    assert unsafe.per_issue_admissions[0][1].safe_alternative == SAFE_123

    safe = evaluate_batch_primary_pr_packaging(
        issue_evidence=(_batch_evidence(SAFE_123),),
        evidence_current=True,
    )
    assert safe.packaging_admitted is True


def test_batch_packaging_without_proposed_text_cannot_admit_creation():
    result = evaluate_batch_primary_pr_packaging(
        issue_evidence=(BatchIssuePrimaryPrEvidence(
            issue_number=123, issue_open=True,
            objective_ref="objective/one-focused-implementation",
            changed_files=1, in_scope_changed_files=1,
        ),),
        evidence_current=True,
    )
    assert result.packaging_admitted is False
    assert result.reason_codes == ("primary-pr.proposed-text-missing",)


def test_bypassed_edit_is_still_caught_by_live_link_consumer():
    """An edit published without admission cannot defeat the merge-time check."""
    pull = _pull(BODY_4550, title="test(ckr2): cleanup (#4532)")
    reader = _reader(pull, {"number": 4532, "state": "open"})
    assert live_primary_issue_link_failure(4514, reader) == (
        "primary-pr.closing-reference-conflict"
    )
