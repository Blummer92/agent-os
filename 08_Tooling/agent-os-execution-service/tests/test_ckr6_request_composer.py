"""CKR6 pre-publication request composition: no authorization or GitHub I/O."""
from __future__ import annotations

import io
import json
import sys

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_request_composer import (
    ComposeBlocked,
    compose_request_comment,
    require_independent_assessment_scope,
    main,
)

REPO = "Blummer92/agent-os"
HEAD = "a7bcc953ca18f6c4256beee3ad287ed99f6621c7"
PR = 4092
PREFIX = f"PR #{PR} exact head {HEAD}: "


def payload(**updates):
    obj = {
        "operation": "issue-start", "repository": REPO, "issue_number": PR,
        "task_reference": PREFIX + "shadow-only evidence verification",
        "capability_keywords": ["trusted evidence bridge", "JUnit execution"],
        "canonical_rule_refs": [f"https://github.com/{REPO}/issues/3690"],
    }
    obj.update(updates)
    return obj


@pytest.mark.parametrize("overrides,reason", [
    ({"specialized_knowledge_required": True}, "assessment-has-explicit-lesson-requirement"),
    ({"known_knowledge_refs": ["LL-40"]}, "assessment-has-explicit-lesson-requirement"),
    ({"library_hints": ["Notion API"]}, "assessment-has-explicit-lesson-requirement"),
    ({"operation": "failed-repair"}, "assessment-requires-issue-start"),
])
def test_independent_assessment_refuses_explicit_lesson_requirements(overrides, reason):
    original = payload(**overrides)
    before = json.dumps(original, sort_keys=True)
    with pytest.raises(ComposeBlocked, match="^" + reason + "$"):
        require_independent_assessment_scope(original)
    assert json.dumps(original, sort_keys=True) == before


def test_independent_assessment_mode_preserves_original_envelope(monkeypatch, capsys):
    request = payload()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    assert main(["--independent-assessment", "--pr-number", str(PR), "--head-sha", HEAD]) == 0
    got = capsys.readouterr()
    assert got.err == ""
    assert got.out == compose_request_comment(request, pr_number=PR, head_sha=HEAD)
    assert "specialized_knowledge_required" not in got.out


def test_independent_assessment_cli_does_not_downgrade_true(monkeypatch, capsys):
    request = payload(specialized_knowledge_required=True)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    assert main(["--independent-assessment", "--pr-number", str(PR), "--head-sha", HEAD]) == 2
    got = capsys.readouterr()
    assert got.out == ""
    assert got.err == "CKR6 request blocked: assessment-has-explicit-lesson-requirement\n"


def test_valid_pr_comment_exact_roundtrip_without_authority():
    request = payload()
    command = compose_request_comment(request, pr_number=PR, head_sha=HEAD)
    assert command.startswith(bridge.COMMAND_PREFIX)
    assert json.loads(command[len(bridge.COMMAND_PREFIX):]) == request
    assert bridge.parse_envelope(
        json.loads(command[len(bridge.COMMAND_PREFIX):])
    ).issue_number == PR
    assert "mutation_admissible" not in command
    assert "merge_authorized" not in command


@pytest.mark.parametrize("size,admitted", [
    (511, True), (512, True), (513, False), (523, False),
])
def test_task_reference_canonical_field_bound(size, admitted):
    task = PREFIX + "x" * (size - len(PREFIX))
    if admitted:
        assert compose_request_comment(
            payload(task_reference=task), pr_number=PR, head_sha=HEAD,
        )
    else:
        with pytest.raises(ComposeBlocked, match="^envelope-field-oversized$"):
            compose_request_comment(
                payload(task_reference=task), pr_number=PR, head_sha=HEAD,
            )


@pytest.mark.parametrize("override,reason", [
    ({"issue_number": 4093}, "pr-target-mismatch"),
    ({"task_reference": "PR #4093 exact head " + HEAD}, "pr-reference-unbound-or-ambiguous"),
    ({"task_reference": PREFIX + "also PR #4093"}, "pr-reference-unbound-or-ambiguous"),
    ({"task_reference": "PR #4092 missing head"}, "pr-head-unbound-or-ambiguous"),
    ({"task_reference": PREFIX + HEAD}, "pr-head-unbound-or-ambiguous"),
    ({"task_reference": "PR #4092 exact head " + "f" * 40}, "pr-head-unbound-or-ambiguous"),
    ({"operation": "lesson-refinement", "revision": {}}, "envelope-invalid"),
    ({"unexpected_authority": True}, "envelope-invalid"),
    ({"capability_keywords": ["x" * 513]}, "envelope-field-oversized"),
])
def test_invalid_request_blocks_without_transforming_inputs(override, reason):
    req = payload(**override)
    snapshot = json.dumps(req, sort_keys=True)
    with pytest.raises(ComposeBlocked, match="^" + reason + "$"):
        compose_request_comment(req, pr_number=PR, head_sha=HEAD)
    assert json.dumps(req, sort_keys=True) == snapshot


def test_strict_pairing_and_head_format():
    for kwargs, reason in [
        ({"pr_number": PR}, "pr-binding-incomplete"),
        ({"head_sha": HEAD}, "pr-binding-incomplete"),
        ({"pr_number": True, "head_sha": HEAD}, "pr-number-invalid"),
        ({"pr_number": PR, "head_sha": "a" * 39}, "pr-head-invalid"),
    ]:
        with pytest.raises(ComposeBlocked, match="^" + reason + "$"):
            compose_request_comment(payload(), **kwargs)


def test_unbound_issue_comment_remains_allowed_without_claiming_pr():
    req = payload(issue_number=3690, task_reference="Issue #3690 bounded CKR6 diagnostics")
    assert compose_request_comment(req).startswith(bridge.COMMAND_PREFIX)


def test_comment_byte_budget_enforced_after_canonical_encoding():
    req = payload(
        capability_keywords=["x" * 500] * 20,
        target_path_hints=["y" * 500] * 20,
    )
    with pytest.raises(ComposeBlocked, match="^comment-oversized$"):
        compose_request_comment(req, pr_number=PR, head_sha=HEAD)


def test_cli_stdin_success_emits_one_command_and_no_other_lines(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload())))
    result = main(["--pr-number", str(PR), "--head-sha", HEAD])
    out = capsys.readouterr()
    assert result == 0 and out.err == ""
    assert out.out == compose_request_comment(
        payload(), pr_number=PR, head_sha=HEAD,
    )


@pytest.mark.parametrize("raw,reason", [
    ("{not json", "invalid-json"),
    ('{"operation":"issue-start","operation":"failed-repair"}', "duplicate-json-field"),
    ("[]", "envelope-invalid"),
    ('{"secret":"' + "S" * 70000 + '"}', "input-oversized"),
])
def test_cli_rejects_malformed_input_with_no_partial_output(
    monkeypatch, capsys, raw, reason,
):
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    assert main(["--pr-number", str(PR), "--head-sha", HEAD]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.strip() == "CKR6 request blocked: " + reason
    assert "S" * 100 not in output.err


def test_failed_repair_preserves_attempt_identity_without_claiming_grant():
    req = payload(
        operation="failed-repair", attempt_id="attempt-7",
        failed_hypothesis="retrieval was expected to succeed",
        result_summary="CI gate rejected head", repair_context="ci-diagnosis",
    )
    command = compose_request_comment(req, pr_number=PR, head_sha=HEAD)
    parsed = bridge.parse_envelope(
        json.loads(command[len(bridge.COMMAND_PREFIX):])
    )
    assert parsed.attempt_id == "attempt-7"
    assert parsed.operation == "failed-repair"


def test_nonboundary_learning_operation_is_not_a_mutation_request():
    request = {
        "operation": "lesson-refinement", "repository": REPO,
        "issue_number": PR, "task_reference": PREFIX + "lesson correction",
        "refinement": {},
    }
    with pytest.raises(ComposeBlocked, match="^operation-not-boundary$"):
        compose_request_comment(request, pr_number=PR, head_sha=HEAD)


def test_pr_reference_matches_gate_grammar():
    url = f"https://github.com/{REPO}/pull/{PR}"
    assert compose_request_comment(
        payload(task_reference=f"{url} exact head {HEAD}"),
        pr_number=PR, head_sha=HEAD,
    ).startswith(bridge.COMMAND_PREFIX)
    for text in (
        f"PR {PR} exact head {HEAD}",
        f"{PREFIX} see https://github.com/{REPO}/pull/{PR + 1}",
    ):
        with pytest.raises(ComposeBlocked, match="^pr-reference-unbound-or-ambiguous$"):
            compose_request_comment(
                payload(task_reference=text), pr_number=PR, head_sha=HEAD,
            )


def test_reject_wrong_repository_for_pr():
    with pytest.raises(ComposeBlocked, match="^pr-repository-mismatch$"):
        compose_request_comment(
            payload(repository="example/unrelated"), pr_number=PR, head_sha=HEAD,
        )


def test_cli_maps_decoder_recursion_to_bounded_error(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))

    def over_recursion_limit(*args, **kwargs):
        raise RecursionError

    monkeypatch.setattr(json, "loads", over_recursion_limit)
    assert main([]) == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err == "CKR6 request blocked: invalid-json\n"


def test_cli_stdout_is_exact_utf8_even_with_non_utf8_shell(monkeypatch):
    request = payload(task_reference=PREFIX + "évidence")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="ascii")
    monkeypatch.setattr(sys, "stdout", stdout)
    assert main(["--pr-number", str(PR), "--head-sha", HEAD]) == 0
    stdout.flush()
    assert raw.getvalue() == compose_request_comment(
        request, pr_number=PR, head_sha=HEAD,
    ).encode("utf-8")


def test_cli_binds_a_pr_request_to_its_verified_linked_issue(monkeypatch, capsys):
    """The documented PR route targets the linked issue; the CLI must express it."""
    request = payload(issue_number=3690)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    assert main(["--pr-number", str(PR), "--head-sha", HEAD, "--linked-issue-number", "3690"]) == 0
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out == compose_request_comment(
        request, pr_number=PR, head_sha=HEAD, linked_issue_number=3690)
    for argv, reason in (
        (["--pr-number", str(PR), "--head-sha", HEAD], "pr-target-mismatch"),
        (["--pr-number", str(PR), "--head-sha", HEAD, "--linked-issue-number", "3691"], "pr-target-mismatch"),
        (["--linked-issue-number", "3690"], "pr-issue-binding-invalid"),
    ):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
        assert main(argv) == 2
        output = capsys.readouterr()
        assert output.out == "" and output.err.strip() == "CKR6 request blocked: " + reason
