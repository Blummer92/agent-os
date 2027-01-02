from __future__ import annotations

import json
from pathlib import Path

from workflow_scheduler.governance.github_issue_comment_ingress import (
    admit_issue_comment_event,
    main,
)

REPOSITORY = "Blummer92/agent-os"
ACTOR = "Blummer92"
HANDOFF = "executor-handoff:" + "a" * 64
SOURCE_CAPSULE = "pre-publication-evidence:" + "c" * 64
DEV_SHA = "b" * 40
FIRST_RUN_SHA = "d" * 40
DEV_TRIGGER = f"/agent-os dev-validate agent/1271-validation-profile-path-coverage {DEV_SHA} remote-validation-suite"
DIAGNOSTIC_ID = "ppux-canva-cdp-readonly"
DIAGNOSTIC_REQUEST_ID = "canva-cdp-1"
DIAGNOSTIC_TRIGGER = f"/agent-os diagnose {DIAGNOSTIC_ID} {DIAGNOSTIC_REQUEST_ID}"
ADOBE_DIAGNOSTIC_ID = "ppux-adobe-minimum-probe"
ADOBE_DIAGNOSTIC_TRIGGER = f"/agent-os diagnose {ADOBE_DIAGNOSTIC_ID} adobe-minimum-1"


def event(body: str, *, action: str = "created", actor: str = ACTOR) -> dict[str, object]:
    return {
        "action": action,
        "repository": {"full_name": REPOSITORY},
        "issue": {"number": 1203},
        "comment": {"id": 9981, "body": body, "user": {"login": actor}},
        "sender": {"login": actor},
    }


def admit(payload: object, *, run_attempt: int = 1):
    return admit_issue_comment_event(
        payload,
        expected_repository=REPOSITORY,
        allowed_actor=ACTOR,
        run_attempt=run_attempt,
    )


def test_exact_trigger_is_accepted_but_never_authorizes_or_invokes() -> None:
    result = admit(event(f"/agent-os resume {HANDOFF}"))
    assert result.status == "accepted"
    assert result.reason == "accepted-envelope"
    assert result.handoff_id_or_none == HANDOFF
    assert result.logical_trigger_id_or_none is not None
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    assert result.side_effects_performed is False


def test_extra_tokens_are_rejected() -> None:
    result = admit(event(f"/agent-os resume {HANDOFF} --force"))
    assert (result.status, result.reason) == ("ignored", "malformed-trigger")


def test_shell_syntax_cannot_enter_the_identifier() -> None:
    result = admit(event(f"/agent-os resume {HANDOFF}; rm -rf /"))
    assert (result.status, result.reason) == ("ignored", "malformed-trigger")
    assert result.handoff_id_or_none is None


def test_unauthorized_actor_is_blocked() -> None:
    result = admit(event(f"/agent-os resume {HANDOFF}", actor="mallory"))
    assert (result.status, result.reason) == ("blocked", "actor-not-allowed")


def test_sender_and_comment_actor_must_match() -> None:
    payload = event(f"/agent-os resume {HANDOFF}")
    payload["sender"] = {"login": "mallory"}
    result = admit(payload)
    assert (result.status, result.reason) == ("blocked", "actor-evidence-mismatch")


def test_rerun_is_not_executable_transport_authority() -> None:
    result = admit(event(f"/agent-os resume {HANDOFF}"), run_attempt=2)
    assert (result.status, result.reason) == ("blocked", "workflow-rerun")


def test_edited_event_is_blocked() -> None:
    result = admit(event(f"/agent-os resume {HANDOFF}", action="edited"))
    assert (result.status, result.reason) == ("blocked", "event-not-created")


def test_pull_request_comment_is_ignored() -> None:
    payload = event(f"/agent-os resume {HANDOFF}")
    payload["issue"]["pull_request"] = {"url": "https://example.invalid/pr/1"}
    result = admit(payload)
    assert (result.status, result.reason) == ("ignored", "pull-request-comment")


def test_repository_mismatch_is_blocked() -> None:
    payload = event(f"/agent-os resume {HANDOFF}")
    payload["repository"] = {"full_name": "someone/else"}
    result = admit(payload)
    assert (result.status, result.reason) == ("blocked", "repository-mismatch")


def test_duplicate_comments_share_one_logical_trigger_identity() -> None:
    first = event(f"/agent-os resume {HANDOFF}")
    second = event(f"/agent-os resume {HANDOFF}")
    second["comment"]["id"] = 9982
    assert admit(first).logical_trigger_id_or_none == admit(second).logical_trigger_id_or_none


def test_different_handoffs_have_different_logical_trigger_identities() -> None:
    first = admit(event(f"/agent-os resume {HANDOFF}"))
    other = "executor-handoff:" + "b" * 64
    second = admit(event(f"/agent-os resume {other}"))
    assert first.logical_trigger_id_or_none != second.logical_trigger_id_or_none


def test_result_never_copies_comment_body() -> None:
    body = f"/agent-os resume {HANDOFF}"
    result = admit(event(body))
    encoded = json.dumps(result.to_dict(), sort_keys=True)
    assert body not in encoded


def test_cli_writes_bounded_canonical_json(tmp_path: Path) -> None:
    event_path = tmp_path / "event.json"
    output_path = tmp_path / "out" / "transport.json"
    event_path.write_text(json.dumps(event(f"/agent-os resume {HANDOFF}")), encoding="utf-8")
    assert main([
        "--event", str(event_path),
        "--repository", REPOSITORY,
        "--allowed-actor", ACTOR,
        "--run-attempt", "1",
        "--output", str(output_path),
    ]) == 0
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert payload["status"] == "accepted"
    assert payload["execution_authorized"] is False
    assert payload["scheduler_invoked"] is False
    assert payload["side_effects_performed"] is False


def test_exact_discovery_trigger_is_accepted_without_handoff_authority() -> None:
    result = admit(event("/agent-os discover"))
    assert result.status == "accepted"
    assert result.reason == "accepted-discovery-envelope"
    assert result.handoff_id_or_none is None
    assert result.logical_trigger_id_or_none is not None
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    assert result.side_effects_performed is False


def test_discovery_trigger_rejects_arguments_and_fake_handoff_text() -> None:
    result = admit(event(f"/agent-os discover {HANDOFF}"))
    assert (result.status, result.reason) == ("ignored", "malformed-trigger")
    assert result.handoff_id_or_none is None


def test_duplicate_discovery_comments_share_logical_identity() -> None:
    first = event("/agent-os discover")
    second = event("/agent-os discover")
    second["comment"]["id"] = 9982
    assert admit(first).logical_trigger_id_or_none == admit(second).logical_trigger_id_or_none


def test_exact_first_publication_activation_is_bounded_and_non_authorizing() -> None:
    result = admit(event(f"/agent-os activate-first-publication {SOURCE_CAPSULE}"))
    assert result.status == "accepted"
    assert result.reason == "accepted-first-publication-activation-envelope"
    assert result.source_capsule_id_or_none == SOURCE_CAPSULE
    assert result.handoff_id_or_none is None
    assert result.logical_trigger_id_or_none is not None
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    assert result.side_effects_performed is False


def test_activation_rejects_extra_tokens_and_noncanonical_capsule() -> None:
    extra = admit(event(f"/agent-os activate-first-publication {SOURCE_CAPSULE} --publish"))
    bad = admit(event("/agent-os activate-first-publication pre-publication-evidence:abc"))
    assert (extra.status, extra.reason) == ("ignored", "malformed-trigger")
    assert (bad.status, bad.reason) == ("ignored", "malformed-trigger")


def test_duplicate_activation_comments_converge_but_capsule_change_does_not() -> None:
    first = admit(event(f"/agent-os activate-first-publication {SOURCE_CAPSULE}"))
    duplicate_event = event(f"/agent-os activate-first-publication {SOURCE_CAPSULE}")
    duplicate_event["comment"]["id"] = 9982
    duplicate = admit(duplicate_event)
    changed = admit(event(f"/agent-os activate-first-publication pre-publication-evidence:{'d' * 64}"))
    assert first.logical_trigger_id_or_none == duplicate.logical_trigger_id_or_none
    assert first.logical_trigger_id_or_none != changed.logical_trigger_id_or_none


def test_exact_dev_validation_trigger_is_accepted_but_non_authorizing() -> None:
    result = admit(event(DEV_TRIGGER))
    assert result.status == "accepted"
    assert result.reason == "accepted-dev-validation-envelope"
    assert result.dev_validation_branch_or_none == "agent/1271-validation-profile-path-coverage"
    assert result.dev_validation_sha_or_none == DEV_SHA
    assert result.dev_validation_id_or_none == "remote-validation-suite"
    assert result.handoff_id_or_none is None
    assert result.logical_trigger_id_or_none is not None
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    assert result.side_effects_performed is False


def test_dev_validation_rejects_arbitrary_command_and_protected_branch() -> None:
    arbitrary = admit(event(f"{DEV_TRIGGER} ; rm -rf /"))
    protected = admit(event(f"/agent-os dev-validate main {DEV_SHA} remote-validation-suite"))
    unknown = admit(event(f"/agent-os dev-validate agent/x {DEV_SHA} arbitrary-suite"))
    assert (arbitrary.status, arbitrary.reason) == ("ignored", "malformed-trigger")
    assert (protected.status, protected.reason) == ("ignored", "malformed-trigger")
    assert (unknown.status, unknown.reason) == ("ignored", "malformed-trigger")


def test_duplicate_dev_validation_comments_share_identity_but_sha_change_does_not() -> None:
    first = admit(event(DEV_TRIGGER))
    duplicate_event = event(DEV_TRIGGER)
    duplicate_event["comment"]["id"] = 9982
    duplicate = admit(duplicate_event)
    changed = admit(event(DEV_TRIGGER.replace(DEV_SHA, "c" * 40)))
    assert first.logical_trigger_id_or_none == duplicate.logical_trigger_id_or_none
    assert first.logical_trigger_id_or_none != changed.logical_trigger_id_or_none


def test_retired_first_run_validation_command_is_ignored_and_non_authorizing() -> None:
    """GCE Wave 1 retired `/agent-os validate-first-run`: the command is no
    longer admitted, carries no candidate SHA and no trigger identity."""
    result = admit(event(f"/agent-os validate-first-run {FIRST_RUN_SHA}"))
    assert (result.status, result.reason) == ("ignored", "malformed-trigger")
    assert result.first_run_candidate_sha_or_none is None
    assert result.handoff_id_or_none is None
    assert result.source_capsule_id_or_none is None
    assert result.logical_trigger_id_or_none is None
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    assert result.side_effects_performed is False
    # The serialized evidence schema is preserved: consumers still parse the
    # field, now always null.
    assert result.to_dict()["first_run_candidate_sha_or_none"] is None


def test_retired_first_run_validation_rejects_noncanonical_sha_and_extra_tokens() -> None:
    short = admit(event("/agent-os validate-first-run abc"))
    upper = admit(event(f"/agent-os validate-first-run {FIRST_RUN_SHA.upper()}"))
    extra = admit(event(f"/agent-os validate-first-run {FIRST_RUN_SHA} --force"))
    assert (short.status, short.reason) == ("ignored", "malformed-trigger")
    assert (upper.status, upper.reason) == ("ignored", "malformed-trigger")
    assert (extra.status, extra.reason) == ("ignored", "malformed-trigger")
    assert short.logical_trigger_id_or_none is None
    assert upper.logical_trigger_id_or_none is None
    assert extra.logical_trigger_id_or_none is None


def test_retired_first_run_validation_rerun_and_duplicate_carry_no_identity() -> None:
    first = admit(event(f"/agent-os validate-first-run {FIRST_RUN_SHA}"))
    duplicate_event = event(f"/agent-os validate-first-run {FIRST_RUN_SHA}")
    duplicate_event["comment"]["id"] = 9982
    duplicate = admit(duplicate_event)
    changed = admit(event(f"/agent-os validate-first-run {'e' * 40}"))
    rerun = admit(event(f"/agent-os validate-first-run {FIRST_RUN_SHA}"), run_attempt=2)
    for result in (first, duplicate, changed, rerun):
        assert result.logical_trigger_id_or_none is None
        assert result.first_run_candidate_sha_or_none is None
    assert (rerun.status, rerun.reason) == ("blocked", "workflow-rerun")


def test_exact_codespaces_diagnostic_trigger_is_bounded_and_non_authorizing() -> None:
    result = admit(event(DIAGNOSTIC_TRIGGER))
    assert result.status == "accepted"
    assert result.reason == "accepted-codespaces-diagnostic-envelope"
    assert result.diagnostic_id_or_none == DIAGNOSTIC_ID
    assert result.diagnostic_request_id_or_none == DIAGNOSTIC_REQUEST_ID
    assert result.logical_trigger_id_or_none is not None
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    assert result.side_effects_performed is False


def test_codespaces_diagnostic_rejects_unknown_identity_shell_and_extra_tokens() -> None:
    unknown = admit(event("/agent-os diagnose arbitrary canva-cdp-1"))
    shell = admit(event(f"{DIAGNOSTIC_TRIGGER}; rm -rf /"))
    extra = admit(event(f"{DIAGNOSTIC_TRIGGER} extra"))
    assert (unknown.status, unknown.reason) == ("ignored", "malformed-trigger")
    assert (shell.status, shell.reason) == ("ignored", "malformed-trigger")
    assert (extra.status, extra.reason) == ("ignored", "malformed-trigger")


def test_duplicate_codespaces_diagnostic_comments_share_identity_but_request_change_does_not() -> None:
    first = admit(event(DIAGNOSTIC_TRIGGER))
    duplicate_event = event(DIAGNOSTIC_TRIGGER)
    duplicate_event["comment"]["id"] = 9982
    duplicate = admit(duplicate_event)
    changed = admit(event(f"/agent-os diagnose {DIAGNOSTIC_ID} canva-cdp-2"))
    assert first.logical_trigger_id_or_none == duplicate.logical_trigger_id_or_none
    assert first.logical_trigger_id_or_none != changed.logical_trigger_id_or_none



def test_3094_exact_adobe_diagnostic_identity_is_bounded_and_non_authorizing() -> None:
    result = admit(event(ADOBE_DIAGNOSTIC_TRIGGER))
    assert result.status == "accepted"
    assert result.reason == "accepted-codespaces-diagnostic-envelope"
    assert result.diagnostic_id_or_none == ADOBE_DIAGNOSTIC_ID
    assert result.diagnostic_request_id_or_none == "adobe-minimum-1"
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    assert result.side_effects_performed is False


def test_3094_adobe_diagnostic_cannot_accept_shell_url_argv_or_browser_flags() -> None:
    for suffix in (
        " https://example.invalid",
        " --url https://example.invalid",
        " --disable-web-security",
        " --user-data-dir=/tmp/profile",
        " --remote-debugging-port=9222",
        " ; rm -rf /",
        " --eval alert(1)",
    ):
        result = admit(event(ADOBE_DIAGNOSTIC_TRIGGER + suffix))
        assert (result.status, result.reason) == ("ignored", "malformed-trigger")
        assert result.diagnostic_id_or_none is None


def test_3463_fixed_environment_qualification_ingress_is_bounded() -> None:
    trigger = "/agent-os diagnose codespaces-environment-qualification-readonly qualify-3463-1"
    result = admit(event(trigger))
    assert result.status == "accepted"
    assert result.reason == "accepted-codespaces-diagnostic-envelope"
    assert result.diagnostic_id_or_none == "codespaces-environment-qualification-readonly"
    assert result.diagnostic_request_id_or_none == "qualify-3463-1"
    assert result.execution_authorized is False
    assert result.scheduler_invoked is False
    for bad in (trigger + " --command id", trigger + " https://example.invalid", trigger + "; whoami"):
        assert admit(event(bad)).reason == "malformed-trigger"
    assert admit(event(trigger, actor="unapproved")).reason == "actor-not-allowed"
    assert admit(event(trigger), run_attempt=2).reason == "workflow-rerun"
    again = event(trigger)
    again["comment"]["id"] = 9982
    assert admit(event(trigger)).logical_trigger_id_or_none == admit(again).logical_trigger_id_or_none


def test_transport_reader_preserves_full_envelope_with_explicit_utf8():
    from unittest.mock import Mock
    from workflow_scheduler.governance.github_issue_comment_ingress import ingress_result_from_file
    original = admit(event(f"/agent-os resume {HANDOFF}"))
    source = Mock()
    source.read_text.return_value = json.dumps(original.to_dict())
    restored = ingress_result_from_file(source)
    assert restored == original
    source.read_text.assert_called_once_with(encoding="utf-8")


def test_transport_reader_fails_with_bounded_object_diagnostic(tmp_path):
    import pytest
    from workflow_scheduler.governance.github_issue_comment_ingress import ingress_result_from_file
    transport = tmp_path / "transport.json"
    for text in ("null", "[]", "false", "123", '"untrusted"'):
        transport.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match="^transport evidence must be an object$"):
            ingress_result_from_file(transport)
