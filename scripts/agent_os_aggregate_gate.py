"""Terminal aggregator-gate decision for the Agent OS Validation Gate (#3114).

GitHub reports skipped jobs as Success on the enclosing workflow, so a
skipped authoritative aggregate would otherwise read as a green Validation
Gate. This module is the single decision point the workflow's `aggregate-gate`
job calls: the gate is open only when the authoritative aggregate job itself
reports exactly ``success``. Any other disposition — skipped, failure,
cancelled — closes the gate and can never become merge/Ready authority.

Completed exact-head aggregate success (#2638/#3043 reuse) still reports
``success`` at the job level, so reuse behavior is unchanged.

NC19 (hosted, 2026-11-08): a skipped ``validate`` job left the gate with
no authority output at all, so no terminal status was published — safe
block, but no red. :func:`resolve_terminal_authority` re-derives that
authority from the trusted event context when (and only when) the validate
job's output is absent; see its docstring for the exact truth table.
"""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Callable, Iterable, Mapping, NamedTuple

AGGREGATE_JOB_NAME = "Run aggregate validation"

# The required-check publisher identity contract lives in the
# scripts.agent_os_required_check package, which the workflow-scheduler wheel
# ships (#4316); this module re-exports it for its CLI and existing callers.
try:  # imported as scripts.agent_os_aggregate_gate (repo root on sys.path)
    from scripts.agent_os_required_check import (  # noqa: F401
        AUTHORITATIVE_STATUS_CONTEXT,
        StatusPublisher,
        GITHUB_ACTIONS_PUBLISHER,
        STATUS_APP_PUBLISHER,
        AUTHORITATIVE_PUBLISHER,
        CANDIDATE_STATUS_CONTEXT,
        APP_PUBLISHED_CONTEXTS,
        publisher_is_configured,
        trusted_publisher_for,
        consumer_identity,
        created_by,
        select_trusted_status,
        VALIDATION_WORKFLOW_PATH,
        attempt_url,
        certified_attempt,
        newest_validation_run,
        certification_is_current,
        latest_authoritative_state,
    )
except ModuleNotFoundError:  # run as `python3 scripts/agent_os_aggregate_gate.py`
    from agent_os_required_check import (  # type: ignore[no-redef]  # noqa: F401
        AUTHORITATIVE_STATUS_CONTEXT,
        StatusPublisher,
        GITHUB_ACTIONS_PUBLISHER,
        STATUS_APP_PUBLISHER,
        AUTHORITATIVE_PUBLISHER,
        CANDIDATE_STATUS_CONTEXT,
        APP_PUBLISHED_CONTEXTS,
        publisher_is_configured,
        trusted_publisher_for,
        consumer_identity,
        created_by,
        select_trusted_status,
        VALIDATION_WORKFLOW_PATH,
        attempt_url,
        certified_attempt,
        newest_validation_run,
        certification_is_current,
        latest_authoritative_state,
    )



# A publishable verdict SHA is a full 40-hex commit SHA; anything else is
# unbound and fails closed (see resolve_terminal_authority).
SHA = re.compile(r"[0-9a-f]{40}\Z")

_OPEN = "authoritative aggregate established on this head; gate open."


# The plan job is the only place focused (for example Teacher OS React) commands
# run; the aggregate does not repeat them. A plan that ran and did not succeed is
# a verdict on this head, so it must close the gate. ``skipped`` (non-PR events,
# where no plan runs) and an unset value stay neutral and change nothing.
_PLAN_BLOCKING = frozenset({"failure", "cancelled"})


class FrontendBlock(NamedTuple):
    """Why the frontend job closes the gate: the commit-status state to publish
    and a short reason that fits GitHub's 140-character status description."""

    state: str
    reason: str


def frontend_blocker(
    frontend_result: str,
    frontend_required: bool,
    tested_sha: str = "",
    expected_sha: str = "",
) -> FrontendBlock | None:
    """Return why the frontend check job closes the gate, or ``None``.

    The frontend job (``scripts/agent_os_frontend_checks.py``) owns every Node
    project's mandatory checks and runs on pull_request and workflow_dispatch
    events regardless of which validation profile the selector chose. When it is
    ``required`` for the event, only an exact ``success`` may stand: skipped,
    cancelled, failed, or unreported all close the gate, because none of them is
    proof that the applicable frontend checks executed. A job that ran and found
    no applicable project reports ``success`` itself and states that in its
    check annotation and summary, so legitimate non-applicability never needs a
    skip. A required ``success`` must also name the SHA it tested and that SHA
    must equal a non-empty ``expected_sha``, the one this verdict is minted for:
    validation evidence from another SHA, or with no SHA to bind to, never
    stands. When the job is not required
    (``push`` to main, where no frontend job runs) only an explicit failure or
    cancellation blocks.
    """
    if any(type(value) is not str for value in (frontend_result, tested_sha, expected_sha)):
        raise TypeError("job results and SHAs must be strings")
    if frontend_result == "success":
        if frontend_required and not expected_sha:
            return FrontendBlock("error", "Frontend checks have no verdict SHA to bind to")
        if frontend_required and tested_sha != expected_sha:
            return FrontendBlock("error", "Frontend checks tested a different SHA than this verdict")
        return None
    if frontend_required or frontend_result in _PLAN_BLOCKING:
        state = "failure" if frontend_result == "failure" else "error"
        return FrontendBlock(state, f"Frontend checks reported {frontend_result or 'unreported'}")
    return None


class DuplicateEvidence(NamedTuple):
    """What the ``duplicate-code`` job of this run reported (#4484)."""

    result: str = ""
    required: bool = False
    tested_sha: str = ""


def _duplicate_from_env(env: Callable[[str, str], str]) -> DuplicateEvidence:
    return DuplicateEvidence(
        env("DUPLICATE_RESULT", ""), _required_from_env(env, "DUPLICATE_REQUIRED"), env("DUPLICATE_TESTED_SHA", ""),
    )


def duplicate_blocker(evidence: DuplicateEvidence, expected_sha: str = "") -> FrontendBlock | None:
    """Return why the duplicate-code gate job (#4484) closes the gate, or ``None``.

    Same contract as :func:`frontend_blocker`: when required, only an exact
    ``success`` that names the SHA this verdict covers may stand. The job itself
    (``scripts/jscpd_duplicate_gate.py``) fails on verified new duplication and on
    missing, incomplete or mismatched evidence, so neither can arrive as success.
    """
    block = frontend_blocker(evidence.result, evidence.required, evidence.tested_sha, expected_sha)
    if block is None:
        return None
    return block._replace(reason=block.reason.replace("Frontend checks", "Duplicate-code gate"))


def _frontend_message(block: FrontendBlock) -> str:
    return (
        f"{block.reason}; only an exact success of the frontend job, tested on the SHA "
        "this verdict covers, proves the applicable frontend checks executed and passed; "
        "the gate is closed."
    )


def _duplicate_message(block: FrontendBlock) -> str:
    return (
        f"{block.reason}; only an exact success of the duplicate-code job, on the SHA this "
        "verdict covers, proves this change adds no verified production duplication; "
        "the gate is closed."
    )


# Direct CKR6 evidence (#4254), published by the trusted CKR6 host for one head.
# It is a conjunct only: it can close this gate and can never open it.
CKR6_STATUS_CONTEXT = "agent-os/ckr6-direct-aggregate"
_CKR6_OPEN = frozenset({"not-applicable"})  # status identity alone is not approval


def ckr6_evidence_state(
    statuses: object, *, writer: str, writer_id: str = "", enabled: bool
) -> str:
    """Screen status identity; a status alone is not protected progression evidence."""
    if not enabled:
        return "not-applicable"
    if (not isinstance(writer, str) or not writer.endswith("[bot]")
            or writer.casefold() == "github-actions[bot]"
            or not isinstance(writer_id, str)
            or re.fullmatch(r"[1-9][0-9]{0,19}", writer_id) is None
            or writer_id == "41898282"):
        return "blocked"
    if not isinstance(statuses, list) or any(not isinstance(row, Mapping) for row in statuses):
        return "blocked"
    rows = [entry for entry in statuses if entry.get("context") == CKR6_STATUS_CONTEXT]
    if not rows:
        return "not-applicable"  # an unclaimed head remains on the manual path
    ids = [entry.get("id") for entry in rows]
    if (any(type(value) is not int or value <= 0 for value in ids)
            or len(set(ids)) != len(ids)):
        return "blocked"
    newest = max(rows, key=lambda entry: entry["id"])
    creator = newest.get("creator")
    if (not isinstance(creator, Mapping) or creator.get("login") != writer
            or creator.get("type") != "Bot" or type(creator.get("id")) is not int
            or creator["id"] != int(writer_id)):
        return "blocked"
    state = newest.get("state")
    if type(state) is not str:
        return "blocked"
    return {"success": "accepted", "pending": "pending"}.get(state, "blocked")


def evaluate_aggregate_gate(
    validate_result: str,
    plan_result: str = "",
    frontend_result: str = "",
    frontend_required: bool = False,
    frontend_tested_sha: str = "",
    frontend_expected_sha: str = "",
    ckr6_state: str = "not-applicable",
    duplicate: DuplicateEvidence = DuplicateEvidence(),
) -> tuple[bool, str]:
    """Decide the gate disposition from the authoritative aggregate job result.

    ``frontend_required`` and ``duplicate.required`` default to ``False`` only so
    earlier callers keep their meaning; the sole production callers are
    :func:`main` and :func:`status_main`, whose
    environment parsing fails closed (see :func:`_required_from_env`), and a
    test pins that no other production caller exists.

    Returns ``(gate_open, message)``. The gate opens only for an exact
    ``success`` aggregate disposition, a plan job that did not fail, and frontend
    and duplicate-code jobs that satisfy :func:`frontend_blocker` and
    :func:`duplicate_blocker` for the same verdict SHA.
    """
    if type(validate_result) is not str or type(plan_result) is not str:
        raise TypeError("job results must be strings")
    if plan_result in _PLAN_BLOCKING:
        return (
            False,
            f"focused validation plan reported {plan_result}; aggregate success "
            "cannot stand for a head whose focused commands did not pass; the gate is closed.",
        )
    block = frontend_blocker(frontend_result, frontend_required, frontend_tested_sha, frontend_expected_sha)
    if block is not None:
        return False, _frontend_message(block)
    block = duplicate_blocker(duplicate, frontend_expected_sha)
    if block is not None:
        return False, _duplicate_message(block)
    if validate_result == "success" and ckr6_state not in _CKR6_OPEN:
        return (
            False,
            f"CKR6 direct evidence for this head is {ckr6_state or 'unreported'}; "
            "the gate is closed.",
        )
    if validate_result == "success":
        return True, _OPEN
    return (
        False,
        f"authoritative aggregate ({AGGREGATE_JOB_NAME}) did not report "
        f"success: {validate_result or 'unreported'}; a skipped aggregate is "
        "not aggregate success; the gate is closed.",
    )


_RUN_ID = re.compile(r"[1-9][0-9]{0,19}")


class TerminalStatus(NamedTuple):
    state: str
    description: str


def evaluate_reuse(statuses: Iterable[Mapping[str, object]]) -> tuple[bool, str]:
    """Decide exact-head reuse: only a latest ``success`` may be reused."""
    state = latest_authoritative_state(statuses)
    return state == "success", state


def decide_terminal_status(
    *,
    authoritative: bool,
    reused: bool,
    validate_result: str,
    aggregate_outcome: str = "",
    main_health_outcome: str = "",
    main_recovery_stop_outcome: str = "",
    plan_result: str = "",
    frontend_result: str = "",
    frontend_required: bool = False,
    frontend_tested_sha: str = "",
    frontend_expected_sha: str = "",
    ckr6_state: str = "not-applicable",
    aggregate_reused_from_run: str = "",
    duplicate: DuplicateEvidence = DuplicateEvidence(),
    linkage_outcome: str = "",
) -> TerminalStatus | None:
    """Map the authoritative run disposition to the terminal commit status.

    Returns ``None`` when nothing may be published: non-authoritative runs
    (ordinary Draft, diagnostic dispatch, main push) and reused success, where
    the latest ``success`` already stands and re-minting it could overwrite
    newer contradictory evidence.
    """
    if not authoritative:
        return None
    if plan_result in _PLAN_BLOCKING:
        # Newest status wins (#2761), so this also supersedes a reused success.
        state = "failure" if plan_result == "failure" else "error"
        return TerminalStatus(state, f"Focused validation plan {plan_result} on this exact head; no verdict can pass")
    block = (
        frontend_blocker(frontend_result, frontend_required, frontend_tested_sha, frontend_expected_sha)
        or duplicate_blocker(duplicate, frontend_expected_sha)
    )
    if block is not None:
        # Same supersession rule as the plan: newest status wins, so this also
        # supersedes a reused aggregate success. A proven failure is a failure;
        # a skipped/missing/cancelled/other-SHA result is "no verdict", never a pass.
        return TerminalStatus(block.state, f"{block.reason} on this exact head; no verdict can pass")
    if validate_result == "success":
        if ckr6_state == "pending":
            # Publish nothing: this run keeps its own pending status, so a re-run
            # of the failed gate job can still publish success once CKR6 accepts.
            if reused:
                return TerminalStatus("pending", "CKR6 evaluation not yet accepted for this exact head")
            return None
        if ckr6_state not in _CKR6_OPEN:
            return TerminalStatus("error", "CKR6 evidence rejected for this exact head; no verdict can pass")
        if reused:
            return None
        if aggregate_reused_from_run:
            # #3690: this Ready run verified that an exact-head Draft
            # final-candidate run already passed the aggregate under the same
            # workflow file; its own plan/frontend/main-health ran fresh. A
            # malformed source id never becomes success.
            if aggregate_outcome != "success" or not _RUN_ID.fullmatch(aggregate_reused_from_run):
                return TerminalStatus("error", "Aggregate reuse evidence is malformed; no verdict can pass")
            return TerminalStatus(
                "success",
                f"Exact-head aggregate reused from Draft run {aggregate_reused_from_run}; Ready checks ran fresh",
            )
        if aggregate_outcome == "success":
            return TerminalStatus("success", "Authoritative aggregate validation passed on this exact head")
        return TerminalStatus("error", "Aggregate job reported success without a successful aggregate step")
    if validate_result == "failure":
        if main_health_outcome == "failure" or main_recovery_stop_outcome == "failure":
            return TerminalStatus(
                "pending",
                "Authority not established: exact-current main health withheld candidate aggregate",
            )
        if linkage_outcome == "failure":  # #3722: names the cause; never opens the gate
            return TerminalStatus(
                "failure", "PR must link exactly one open primary issue (Part of #N); fix the description and re-run")
        if aggregate_outcome == "failure":
            return TerminalStatus("failure", "Authoritative aggregate validation failed on this exact head")
        return TerminalStatus("error", "Authoritative aggregate run failed before a verdict (infrastructure)")
    if validate_result == "cancelled":
        return TerminalStatus("error", "Authoritative aggregate run was cancelled; no verdict")
    return TerminalStatus("error", f"Authoritative aggregate run ended {validate_result or 'unreported'}; no verdict")


def resolve_terminal_authority(
    *,
    validate_authoritative: str,
    event_name: str,
    pr_draft: str,
    validate_result: str = "",
    validate_head_sha: str = "",
    pr_head_sha: str = "",
) -> tuple[bool, str]:
    """Resolve authority for the existing terminal-status publisher.

    NC19 proved that a skipped validate job loses its authority and SHA
    outputs, leaving the required status absent instead of red. Only the
    explicit GitHub job result 'skipped', an empty authority output, and a
    non-Draft pull_request event permit recovery from GitHub's event PR
    head SHA. An empty output is not, by itself, proof of a skipped job.

    When validate explicitly returns 'true', its validated SHA must be
    present. For pull_request it must also agree with the event PR head;
    an admitted workflow_dispatch uses its own validated SHA instead.
    Missing/mismatched identity must never be replaced with the event SHA:
    doing so could publish success without validated execution identity.
    An explicit 'false' always denies authority.

    This resolver does not decide success or write status; the existing
    disposition function and publisher retain those responsibilities.
    """
    for value in (
        validate_authoritative, validate_result, event_name, pr_draft,
        validate_head_sha, pr_head_sha,
    ):
        if type(value) is not str:
            raise TypeError("authority inputs must be strings")
    if validate_authoritative == "true":
        if not SHA.fullmatch(validate_head_sha):
            return False, ""
        if event_name == "pull_request":
            if pr_draft != "false" or pr_head_sha != validate_head_sha:
                return False, ""
        elif event_name != "workflow_dispatch":
            return False, ""
        return True, validate_head_sha
    if validate_authoritative == "false":
        return False, ""
    if validate_authoritative == "":
        if validate_result == "skipped" and event_name == "pull_request" and pr_draft == "false":
            if SHA.fullmatch(pr_head_sha):
                return True, pr_head_sha
        return False, ""
    return False, ""


def _required_from_env(env_get, name: str) -> bool:
    """A bound job verdict is required unless the workflow says ``false`` explicitly.

    The workflow passes ``false`` only for ``push`` events, where neither the
    frontend nor the duplicate-code job runs. A dropped, renamed, or mistyped variable therefore fails closed instead
    of silently making a verdict optional.
    """
    return env_get(name, "") != "false"


def resolve_authority_main() -> int:
    """Print terminal-publication authority as ``GITHUB_OUTPUT`` lines.

    Reads the workflow-provided environment (never candidate code): the
    validate job's outputs, the event name, the PR draft flag, and the
    event's PR head SHA. Prints ``authoritative=true|false`` and
    ``head_sha=<sha or empty>``. Always exits 0 for handled inputs — a
    failure to establish authority is itself the ``false`` outcome, not a
    reason to fail the gate job; unexpected exceptions still fail closed
    by propagating a non-zero exit.
    """
    env = os.environ.get
    authoritative, head_sha = resolve_terminal_authority(
        validate_authoritative=env("VALIDATE_AUTHORITATIVE", ""),
        validate_result=env("VALIDATE_JOB_RESULT", ""),
        event_name=env("EVENT_NAME", ""),
        pr_draft=env("PR_DRAFT", ""),
        validate_head_sha=env("VALIDATE_HEAD_SHA", ""),
        pr_head_sha=env("PR_HEAD_SHA", ""),
    )
    print(f"authoritative={'true' if authoritative else 'false'}")
    print(f"head_sha={head_sha}")
    return 0


def _ckr6_state_from_env(env_get) -> str:
    """Fail closed when autonomy is enabled and the resolved state is missing."""
    if env_get("CKR6_AUTONOMY", "") != "enabled":
        return "not-applicable"
    return env_get("CKR6_RESULT", "") or "blocked"


def ckr6_main() -> int:
    """Read the SHA's status list on stdin; print ``GITHUB_OUTPUT`` line."""
    env = os.environ.get
    try:
        statuses = json.load(sys.stdin)
    except (ValueError, RecursionError):
        statuses = None
    state = ckr6_evidence_state(
        statuses, writer=env("CKR6_STATUS_WRITER", ""),
        writer_id=env("CKR6_STATUS_WRITER_ID", ""),
        enabled=env("CKR6_AUTONOMY", "") == "enabled")
    print(f"ckr6_result={state}")
    return 0


def status_main() -> int:
    """Print the terminal status as JSON, or nothing when none may be published."""
    env = os.environ.get
    decision = decide_terminal_status(
        authoritative=env("AUTHORITATIVE", "") == "true",
        reused=env("REUSED", "") == "true",
        validate_result=env("VALIDATE_RESULT", ""),
        aggregate_outcome=env("AGGREGATE_OUTCOME", ""),
        main_health_outcome=env("MAIN_HEALTH_OUTCOME", ""),
        main_recovery_stop_outcome=env("MAIN_RECOVERY_STOP_OUTCOME", ""),
        plan_result=env("PLAN_RESULT", ""),
        frontend_result=env("FRONTEND_RESULT", ""),
        frontend_required=_required_from_env(env, "FRONTEND_REQUIRED"),
        frontend_tested_sha=env("FRONTEND_TESTED_SHA", ""),
        frontend_expected_sha=env("FRONTEND_EXPECTED_SHA", ""),
        ckr6_state=_ckr6_state_from_env(env),
        aggregate_reused_from_run=env("AGGREGATE_REUSED_FROM_RUN", ""),
        duplicate=_duplicate_from_env(env),
        linkage_outcome=env("LINKAGE_OUTCOME", ""),
    )
    if decision is not None:
        print(json.dumps(decision._asdict()))
    return 0


def main() -> int:
    """Workflow entry point: reads ``VALIDATE_RESULT`` and exits 0/1."""
    validate_result = os.environ.get("VALIDATE_RESULT", "")
    plan_result = os.environ.get("PLAN_RESULT", "")
    frontend_result = os.environ.get("FRONTEND_RESULT", "")
    frontend_required = _required_from_env(os.environ.get, "FRONTEND_REQUIRED")
    tested_sha = os.environ.get("FRONTEND_TESTED_SHA", "")
    expected_sha = os.environ.get("FRONTEND_EXPECTED_SHA", "")
    ckr6_state = _ckr6_state_from_env(os.environ.get)
    duplicate = _duplicate_from_env(os.environ.get)
    gate_open, message = evaluate_aggregate_gate(
        validate_result, plan_result, frontend_result, frontend_required, tested_sha, expected_sha,
        ckr6_state, duplicate,
    )
    print(f"CKR6 direct evidence: {ckr6_state}")
    print(f"plan job result: {plan_result or 'unreported'}")
    print(
        f"frontend job result: {frontend_result or 'unreported'} (required: {frontend_required}); "
        f"tested SHA: {tested_sha or 'none'}; verdict SHA: {expected_sha or 'none'}"
    )
    print(
        f"duplicate-code job result: {duplicate.result or 'unreported'} (required: {duplicate.required}); "
        f"tested SHA: {duplicate.tested_sha or 'none'}"
    )
    print(f"aggregate job result: {validate_result or 'unreported'}")
    print(message, file=sys.stderr if not gate_open else sys.stdout)
    return 0 if gate_open else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["ckr6"]:
        sys.exit(ckr6_main())
    if sys.argv[1:] == ["status"]:
        sys.exit(status_main())
    if sys.argv[1:] == ["resolve-authority"]:
        sys.exit(resolve_authority_main())
    sys.exit(main())
