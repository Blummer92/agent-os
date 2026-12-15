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

from datetime import datetime
import json
import os
import re
import sys
from typing import Iterable, Mapping, NamedTuple

AGGREGATE_JOB_NAME = "Run aggregate validation"

# Canonical future server-required identity (#2589). It is a *commit status*
# published only by authoritative (non-Draft / admitted final-candidate) runs
# of the Agent OS Validation Gate. Ordinary Draft runs never publish it, so
# deferred Draft validation can never satisfy it.
AUTHORITATIVE_STATUS_CONTEXT = "agent-os/authoritative-aggregate"


# ---------------------------------------------------------------------------
# Required-check publisher identity contract (single source of truth).
#
# Every authoritative consumer (Ready admission, merge authorization and
# applicability, the protected lesson publisher, the ruleset admin adapter,
# the trusted publisher itself) derives the accepted publisher from here.
# Nothing else may restate these identities; tests check every boundary.
# ---------------------------------------------------------------------------
class StatusPublisher(NamedTuple):
    """One commit-status publisher, as each GitHub surface names it."""

    login: str  # commit status ``creator.login`` (the App's bot account)
    user_id: int  # commit status ``creator.id``
    app_slug: str  # check run ``app.slug``
    integration_id: int  # ruleset ``required_status_checks[].integration_id``


GITHUB_ACTIONS_PUBLISHER = StatusPublisher(
    login="github-actions[bot]", user_id=41898282,
    app_slug="github-actions", integration_id=15368,
)
# OWNER FILL-IN (phase 2, before the candidate check is required): the
# dedicated status-publisher App as GitHub reports it. Blank means "not
# configured", which trusts nothing and keeps the App publisher inert.
STATUS_APP_PUBLISHER = StatusPublisher(login="", user_id=0, app_slug="", integration_id=0)

# Phase marker. Phase 1-2: GitHub Actions stays the bound source of the
# required context. The phase 3 PR flips this one line to STATUS_APP_PUBLISHER.
AUTHORITATIVE_PUBLISHER = GITHUB_ACTIONS_PUBLISHER

# Shadow context the App publishes while Actions is still the bound source.
# GitHub blocks a merge when a source other than the bound one posts a
# required context, so the App never posts the bound context before the
# rebind; it proves itself on this context instead.
CANDIDATE_STATUS_CONTEXT = "agent-os/authoritative-aggregate-candidate"

# Contexts the App publisher posts, in this phase.
APP_PUBLISHED_CONTEXTS: tuple[str, ...] = (CANDIDATE_STATUS_CONTEXT,)


def publisher_is_configured(publisher: StatusPublisher) -> bool:
    """A publisher whose four GitHub names are present and agree."""
    return (
        isinstance(publisher.login, str) and publisher.login.endswith("[bot]")
        and isinstance(publisher.app_slug, str) and bool(publisher.app_slug)
        and publisher.login == f"{publisher.app_slug}[bot]"
        and type(publisher.user_id) is int and publisher.user_id > 0
        and type(publisher.integration_id) is int and publisher.integration_id > 0
    )


def trusted_publisher_for(context: str) -> StatusPublisher | None:
    """The only source allowed to satisfy ``context``; None if unconfigured."""
    if context == AUTHORITATIVE_STATUS_CONTEXT:
        publisher = AUTHORITATIVE_PUBLISHER
    elif context == CANDIDATE_STATUS_CONTEXT:
        publisher = STATUS_APP_PUBLISHER
    else:
        return None
    return publisher if publisher_is_configured(publisher) else None


def consumer_identity(publisher: StatusPublisher) -> str:
    """Name merge records use for a publisher (``github-actions`` is legacy)."""
    if publisher == GITHUB_ACTIONS_PUBLISHER:
        return "github-actions"
    return publisher.login


def created_by(entry: Mapping[str, object], publisher: StatusPublisher | None) -> bool:
    """True only when a commit status's creator is exactly ``publisher``."""
    if publisher is None:
        return False
    creator = entry.get("creator")
    if not isinstance(creator, Mapping):
        return False
    user_id = creator.get("id")
    return (
        creator.get("login") == publisher.login
        and type(user_id) is int and user_id == publisher.user_id
    )


def select_trusted_status(
    statuses: Iterable[Mapping[str, object]], context: str,
) -> Mapping[str, object] | None:
    """Newest status for ``context`` among those its trusted source created.

    Source filtering happens BEFORE newest-status selection, so a later status
    from any other source (same context, any state) can neither mask nor
    stand in for the trusted verdict. A trusted entry without a usable id
    makes the order unknowable, which fails closed (None).
    """
    publisher = trusted_publisher_for(context)
    newest = None
    for entry in statuses:
        if entry.get("context") != context or not created_by(entry, publisher):
            continue
        status_id = entry.get("id")
        if type(status_id) is not int or status_id <= 0:
            return None
        if newest is None or status_id > newest["id"]:
            newest = entry
    return newest


# Trusted statuses name the exact validation attempt they certify.
VALIDATION_WORKFLOW_PATH = ".github/workflows/agent-os-validation.yml"
_ATTEMPT_URL = re.compile(
    r"https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
    r"/actions/runs/(?P<run>[1-9][0-9]{0,18})/attempts/(?P<attempt>[1-9][0-9]{0,5})\Z"
)


def attempt_url(repository: str, run_id: int, attempt: int) -> str:
    return f"https://github.com/{repository}/actions/runs/{run_id}/attempts/{attempt}"


def certified_attempt(entry: Mapping[str, object], repository: str) -> tuple[int, int] | None:
    """(run id, attempt) a trusted status certifies, or None if unbound."""
    url = entry.get("target_url")
    match = _ATTEMPT_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None or match["repo"] != repository:
        return None
    return int(match["run"]), int(match["attempt"])


_CREATED_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


def newest_validation_run(
    runs: Iterable[Mapping[str, object]], sha: str,
) -> Mapping[str, object] | None:
    """Newest Validation Gate pull_request run attempt on exact head ``sha``.

    Shared by the trusted publisher (before it publishes) and the merge
    consumer (before it accepts), so both apply one ordering. Every matching
    row is validated before one is chosen; malformed provider data raises.

    The head belongs to the newest-created run, then its newest attempt. A
    re-run keeps its run id and created_at, and GitHub re-runs keep the
    original event's GITHUB_SHA, which for pull_request is the merge commit
    made when that run was triggered. So a re-run of an older run re-tests an
    older base and never replaces a newer run's verdict, whenever it starts.
    """
    rows = [
        run for run in runs
        if run.get("head_sha") == sha and run.get("event") == "pull_request"
        and run.get("path") == VALIDATION_WORKFLOW_PATH
    ]
    keyed = []
    for run in rows:
        created_at, run_id, attempt = run.get("created_at"), run.get("id"), run.get("run_attempt")
        if not isinstance(created_at, str) or not _CREATED_AT.fullmatch(created_at):
            raise ValueError("validation run created_at is malformed")
        try:
            datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError as exc:
            raise ValueError("validation run created_at is malformed") from exc
        if type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0:
            raise ValueError("validation run identity is malformed")
        keyed.append(((created_at, run_id, attempt), run))
    if not keyed:
        return None
    return max(keyed, key=lambda row: row[0])[1]


def certification_is_current(
    certified: tuple[int, int] | None, newest_attempt: tuple[int, int] | None,
    newest_conclusion: object,
) -> bool:
    """Fail-closed freshness invariant for a trusted success.

    A success counts only while the attempt it names is still the newest
    validation attempt on the exact head and that attempt concluded success.
    A newer attempt (re-run, cancelled, failed or still running) voids it,
    whatever the status itself still says.
    """
    return (
        certified is not None and newest_attempt is not None
        and certified == newest_attempt and newest_conclusion == "success"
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


def _frontend_message(block: FrontendBlock) -> str:
    return (
        f"{block.reason}; only an exact success of the frontend job, tested on the SHA "
        "this verdict covers, proves the applicable frontend checks executed and passed; "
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
) -> tuple[bool, str]:
    """Decide the gate disposition from the authoritative aggregate job result.

    ``frontend_required`` defaults to ``False`` only so pre-frontend callers keep their
    meaning; the sole production callers are :func:`main` and :func:`status_main`, whose
    environment parsing fails closed (see :func:`_frontend_required_from_env`), and a
    test pins that no other production caller exists.

    Returns ``(gate_open, message)``. The gate opens only for an exact
    ``success`` aggregate disposition, a plan job that did not fail, and a
    frontend job that satisfies :func:`frontend_blocker`.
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


class TerminalStatus(NamedTuple):
    state: str
    description: str


def latest_authoritative_state(statuses: Iterable[Mapping[str, object]]) -> str:
    """Return the state of the newest *trusted* status for the canonical context.

    ``statuses`` is the GitHub commit-status list for one exact SHA. Only
    statuses created by the contract's authoritative publisher count, and of
    those the newest (highest status ``id``) governs, so an older ``success``
    can never mask a newer contradictory ``failure``/``error``/``pending``
    (#2761) and no other source can mask or replace it. ``missing`` means no
    trusted status.
    """
    newest = select_trusted_status(statuses, AUTHORITATIVE_STATUS_CONTEXT)
    state = newest.get("state") if newest else None
    return state if state in ("success", "failure", "error", "pending") else "missing"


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
    block = frontend_blocker(frontend_result, frontend_required, frontend_tested_sha, frontend_expected_sha)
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
        if aggregate_outcome == "success":
            return TerminalStatus("success", "Authoritative aggregate validation passed on this exact head")
        return TerminalStatus("error", "Aggregate job reported success without a successful aggregate step")
    if validate_result == "failure":
        if main_health_outcome == "failure" or main_recovery_stop_outcome == "failure":
            return TerminalStatus(
                "pending",
                "Authority not established: exact-current main health withheld candidate aggregate",
            )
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


def _frontend_required_from_env(env_get) -> bool:
    """The frontend verdict is required unless the workflow says ``false`` explicitly.

    The workflow passes ``false`` only for ``push`` events, where no frontend job
    exists. A dropped, renamed, or mistyped variable therefore fails closed instead
    of silently making the frontend verdict optional.
    """
    return env_get("FRONTEND_REQUIRED", "") != "false"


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
        frontend_required=_frontend_required_from_env(env),
        frontend_tested_sha=env("FRONTEND_TESTED_SHA", ""),
        frontend_expected_sha=env("FRONTEND_EXPECTED_SHA", ""),
        ckr6_state=_ckr6_state_from_env(env),
    )
    if decision is not None:
        print(json.dumps(decision._asdict()))
    return 0


def main() -> int:
    """Workflow entry point: reads ``VALIDATE_RESULT`` and exits 0/1."""
    validate_result = os.environ.get("VALIDATE_RESULT", "")
    plan_result = os.environ.get("PLAN_RESULT", "")
    frontend_result = os.environ.get("FRONTEND_RESULT", "")
    frontend_required = _frontend_required_from_env(os.environ.get)
    tested_sha = os.environ.get("FRONTEND_TESTED_SHA", "")
    expected_sha = os.environ.get("FRONTEND_EXPECTED_SHA", "")
    ckr6_state = _ckr6_state_from_env(os.environ.get)
    gate_open, message = evaluate_aggregate_gate(
        validate_result, plan_result, frontend_result, frontend_required, tested_sha, expected_sha,
        ckr6_state,
    )
    print(f"CKR6 direct evidence: {ckr6_state}")
    print(f"plan job result: {plan_result or 'unreported'}")
    print(
        f"frontend job result: {frontend_result or 'unreported'} (required: {frontend_required}); "
        f"tested SHA: {tested_sha or 'none'}; verdict SHA: {expected_sha or 'none'}"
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
