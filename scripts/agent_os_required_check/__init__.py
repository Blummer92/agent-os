"""Required-check publisher identity contract (#4316), single source of truth.

Stdlib-only. Every authoritative consumer (Ready admission, merge
authorization and applicability, the protected lesson publisher, the ruleset
admin adapter, the aggregate gate and the trusted publisher) derives the
accepted publisher of ``agent-os/authoritative-aggregate`` from here. It is a
package so the workflow-scheduler wheel ships it with those consumers.
"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Iterable, Mapping, NamedTuple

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

# Independent-QA verdict context (F-01 correction, slice 1 report-only).
# The protected host projects the signed QA-v2 verdict onto the exact PR
# head under this context. It is NOT a required context yet: the ruleset
# must not require it until the dedicated App publisher below is filled in,
# canary-proven hosted, and bound by integration id in a separate owner
# ruleset action. Until then these statuses are advisory evidence only and
# a same-named status from any other source proves nothing.
INDEPENDENT_QA_STATUS_CONTEXT = "agent-os/independent-qa-v2"

# OWNER FILL-IN (before the QA context may be required): the dedicated
# independent-QA GitHub App as GitHub reports it. Blank means "not
# configured", which trusts nothing. Distinct from STATUS_APP_PUBLISHER:
# one writer per context is the trust property.
QA_APP_PUBLISHER = StatusPublisher(login="", user_id=0, app_slug="", integration_id=0)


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
    elif context == INDEPENDENT_QA_STATUS_CONTEXT:
        publisher = QA_APP_PUBLISHER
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
