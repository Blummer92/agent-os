"""Transport an admitted validation-only governed resume to the current Codespace.

Reuses the existing #2931 unique owner/repository Codespace selection and the
#1218/#1253 production governed-resume entrypoint. The host (not this low-trust
issue-comment transport) reacquires authorization, validates the source,
claims the durable completion record and Scheduler lease, and dispatches
validation-only work. CKR6 coding remains protected by the host entrypoint.

No arbitrary commands, target, credentials, or paths come from the comment.
An uncertain remote execution is never automatically retried. This module
grants no GitHub, publication, merge, or cloud authority.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
from dataclasses import fields
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .codespaces_first_route import write_codespaces_json
from .dev_validation_codespaces import (
    _run,
    resolve_current_codespace,
)
from .github_issue_comment_ingress import (
    IssueCommentIngressResult,
    ingress_result_from_file,
    _logical_trigger_id,
)
from .governed_resume_evidence_contract import (
    HOST_EVIDENCE_SCHEMA,
    MAX_HOST_EVIDENCE_IDENTIFIER_LENGTH,
)

REPOSITORY = "Blummer92/agent-os"
OWNER = "Blummer92"
ROOT = "/workspaces/agent-os"
HOST_SCHEMA = HOST_EVIDENCE_SCHEMA
HANDOFF = re.compile(r"executor-handoff:[0-9a-f]{64}", re.ASCII)
SHA40 = re.compile(r"[0-9a-f]{40}", re.ASCII)
MAX_HOST_STDOUT = 65536
SSH_TIMEOUT = 900
Run = Callable[..., subprocess.CompletedProcess[str]]
HOST_VARIABLES = (
    "AGENT_OS_CHECKPOINT_STORE_ROOT",
    "AGENT_OS_REPOSITORY_ROOT",
    "AGENT_OS_WORKSPACE_PARENT",
    "AGENT_OS_LEASE_DIRECTORY",
)
PYTHONPATH = ":".join(
    (ROOT, ROOT + "/08_Tooling/workflow-scheduler/src",
     ROOT + "/08_Tooling/agent-os-execution-service/src")
)


def _result(
    ingress: IssueCommentIngressResult, status: str, reason: str, *,
    host: dict[str, object] | None = None,
    uncertain: bool = False,
    codespace_name: str | None = None,
) -> dict[str, object]:
    dispatched = host is not None and host["scheduler_dispatch_count"] == 1
    return {
        "schema_version": "1.0",
        "repository": REPOSITORY,
        "issue_number": ingress.issue_number,
        "handoff_id": ingress.handoff_id_or_none,
        "logical_trigger_id": ingress.logical_trigger_id_or_none,
        "codespace_name": codespace_name,
        "dispatch_status": status,
        "dispatch_reason": reason,
        "governed_resume": host,
        "host_status": host["status"] if host is not None else None,
        "host_terminal_status": host.get("terminal_status") if host is not None else None,
        "completion_receipt_status": (
            "unrecorded" if host is not None
            and "completion-receipt-unrecorded" in host["reason_codes"]
            else "not-independently-verified"
        ),
        "execution_authorized": False,
        "github_writes_authorized": False,
        "publication_authorized": False,
        "merge_authorized": False,
        # After a remote dispatch failure these are unknown, NOT false.
        "scheduler_invoked": None if uncertain else dispatched,
        "side_effects_performed": None if uncertain else dispatched,
        "outcome_uncertain": uncertain,
    }


def _valid_ingress(ingress: IssueCommentIngressResult) -> bool:
    return (
        ingress.schema_version == "1.0"
        and ingress.status == "accepted"
        and ingress.reason == "accepted-envelope"
        and ingress.repository == REPOSITORY
        and ingress.actor == OWNER
        and type(ingress.issue_number) is int and ingress.issue_number > 0
        and type(ingress.comment_id) is int and ingress.comment_id > 0
        and type(ingress.run_attempt) is int and ingress.run_attempt == 1
        and type(ingress.handoff_id_or_none) is str
        and HANDOFF.fullmatch(ingress.handoff_id_or_none) is not None
        and type(ingress.logical_trigger_id_or_none) is str
        and ingress.logical_trigger_id_or_none == _logical_trigger_id(
            ingress.repository, ingress.issue_number, ingress.handoff_id_or_none
        )
        and all(
            getattr(ingress, item.name) is None
            for item in fields(ingress)
            if item.init and (
                (item.name.endswith("_or_none") and item.name not in (
                    "handoff_id_or_none", "logical_trigger_id_or_none"
                ))
                or item.name.startswith((
                    "ready_admission_", "merge_admission_", "draft_validation_",
                    "ready_recovery_",
                ))
            )
        )
    )


def _trusted_host_bindings(environ: Mapping[str, str]) -> dict[str, str] | None:
    values = {key: environ.get(key, "") for key in HOST_VARIABLES}
    if values["AGENT_OS_REPOSITORY_ROOT"] != ROOT:
        return None
    for value in values.values():
        if (
            type(value) is not str or not value.startswith("/")
            or ".." in Path(value).parts or any(ord(char) < 32 for char in value)
        ):
            return None
    if values["AGENT_OS_CHECKPOINT_STORE_ROOT"] == ROOT:
        return None
    return values


def _verify_host_evidence(payload: object, handoff_id: str) -> dict[str, object] | None:
    if type(payload) is not dict:
        return None
    fixed = {
        "schema": HOST_SCHEMA,
        "handoff_id": handoff_id,
    }
    if any(payload.get(key) != value for key, value in fixed.items()):
        return None
    count = payload.get("scheduler_dispatch_count")
    accepted = payload.get("accepted")
    if type(count) is not int or count not in (0, 1) or type(accepted) is not bool:
        return None
    if accepted is not (count == 1):
        return None
    if (
        type(payload.get("status")) is not str
        or not 0 < len(payload["status"]) <= 80
        or type(payload.get("reason_codes")) is not list
        or len(payload["reason_codes"]) > 32
        or any(type(x) is not str or not 0 < len(x) <= 160 for x in payload["reason_codes"])
    ):
        return None
    for key in ("termination_confirmed", "lease_released", "cleanup_complete", "retained_lease", "quarantined"):
        if type(payload.get(key)) is not bool:
            return None
    refs = payload.get("evidence_refs")
    if type(refs) is not list or len(refs) > 32 or any(type(x) is not str or len(x) > MAX_HOST_EVIDENCE_IDENTIFIER_LENGTH for x in refs):
        return None
    for key in ("scheduler_invocation_id", "execution_id", "terminal_status"):
        if payload.get(key) is not None and (
            type(payload[key]) is not str or len(payload[key]) > MAX_HOST_EVIDENCE_IDENTIFIER_LENGTH
        ):
            return None
    if count == 0 and (payload.get("scheduler_invocation_id") or payload.get("execution_id")):
        return None
    if count == 0 and (
        payload.get("retained_lease") is True or payload.get("quarantined") is True
    ):
        return None
    return payload


def _receipt_requires_reconciliation(host: dict[str, object]) -> bool:
    """Dispatch evidence is not proof of coherent identity or a recorded receipt."""
    if "completion-receipt-unrecorded" in host["reason_codes"]:
        return True
    if host["scheduler_dispatch_count"] != 1 or host["status"] == "needs-decision":
        return False
    if not host.get("scheduler_invocation_id") or not host.get("execution_id"):
        return True
    if host["status"] not in ("completed", "failed", "cancelled", "timed-out", "quarantined"):
        return True
    return host["status"] == "completed" and host["terminal_status"] != "succeeded"


def execute_governed_resume(
    ingress: IssueCommentIngressResult, *,
    run: Run = _run,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Dispatch the fixed, validated handoff once; fail closed on uncertainty."""
    if not _valid_ingress(ingress):
        return _result(ingress, "blocked", "invalid-governed-resume-envelope")
    values = _trusted_host_bindings(os.environ if environ is None else environ)
    if values is None:
        return _result(ingress, "blocked", "governed-resume-host-bindings-unavailable")
    # A read-only credential is required for the canonical host's GitHub
    # authorization readback. Never put it in argv, the remote command, or
    # the published result. The host must receive it through its own
    # qualified credential channel; absence here is a pre-dispatch blocker.
    if not (os.environ if environ is None else environ).get("GH_TOKEN"):
        return _result(ingress, "blocked", "governed-resume-host-credential-unavailable")
    selection = resolve_current_codespace(run)
    name = selection.codespace_name
    if selection.selected is not True or selection.state != "Available" or type(name) is not str:
        return _result(ingress, "blocked", "governed-resume-codespace-unavailable")
    assert name is not None
    try:
        main = run(
            ["gh", "api", f"repos/{REPOSITORY}/commits/main", "--jq", ".sha"],
            timeout=60,
        )
        if main.returncode != 0 or SHA40.fullmatch(main.stdout.strip()) is None:
            return _result(ingress, "blocked", "governed-resume-main-unavailable", codespace_name=name)
        remote = run(
            ["gh", "codespace", "ssh", "-c", name, "--",
             f"git -C {ROOT} rev-parse HEAD"],
            timeout=120,
        )
        if remote.returncode != 0 or remote.stdout.strip() != main.stdout.strip():
            return _result(ingress, "blocked", "governed-resume-remote-head-stale", codespace_name=name)
        # The local Actions GH_TOKEN cannot authenticate a remote process.
        # Check the Codespace's own credential before starting the host;
        # never print, forward or substitute the local token.
        identity = run(
            ["gh", "codespace", "ssh", "-c", name, "--",
             'if [ -z "$GH_TOKEN" ] && [ -z "$GITHUB_TOKEN" ]; '
             'then printf missing-host-credential; '
             'elif ! gh auth status >/dev/null 2>&1; '
             'then printf invalid-host-credential; '
             'else printf %s "${CODESPACE_NAME:-}"; fi'],
            timeout=120,
        )
        if identity.stdout in ("missing-host-credential", "invalid-host-credential"):
            return _result(ingress, "blocked", "governed-resume-remote-credential-unavailable", codespace_name=name)
        # Noninteractive SSH may omit CODESPACE_NAME. The selected SSH
        # target and exact remote HEAD were already verified; reject a
        # conflicting explicit name while accepting an absent one.
        if identity.returncode != 0 or identity.stdout not in ("", name):
            return _result(ingress, "blocked", "governed-resume-codespace-identity-mismatch", codespace_name=name)
    except (OSError, subprocess.SubprocessError):
        return _result(ingress, "blocked", "governed-resume-preflight-unavailable", codespace_name=name)

    assignments = " ".join(
        f"{key}={shlex.quote(value)}" for key, value in values.items()
    )
    command = (
        f"cd {shlex.quote(ROOT)} && "
        f"{assignments} PYTHONPATH={shlex.quote(PYTHONPATH)} "
        "python3 -m agent_os_execution_service.governed_resume_entrypoint "
        f"--handoff-id {shlex.quote(ingress.handoff_id_or_none)}"
    )
    try:
        completed = run(
            ["gh", "codespace", "ssh", "-c", name, "--", command],
            timeout=SSH_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return _result(ingress, "needs-decision", "governed-resume-outcome-uncertain",
                       uncertain=True, codespace_name=name)
    if completed.returncode != 0 or len(completed.stdout.encode("utf-8")) > MAX_HOST_STDOUT:
        return _result(ingress, "needs-decision", "governed-resume-outcome-uncertain",
                       uncertain=True, codespace_name=name)
    try:
        payload = json.loads(completed.stdout)
    except (ValueError, TypeError):
        payload = None
    host = _verify_host_evidence(payload, ingress.handoff_id_or_none)
    if host is None:
        return _result(ingress, "needs-decision", "governed-resume-evidence-invalid",
                       uncertain=True, codespace_name=name)
    # The remote host may have dispatched and then lost the ability to bind
    # its outcome to an acceptable identifier. Never flatten its explicit
    # needs-decision into a green dispatch merely because count == 1.
    if host["status"] == "needs-decision":
        return _result(ingress, "needs-decision", "governed-resume-host-needs-decision",
                       host=host, uncertain=True, codespace_name=name)
    if host["scheduler_dispatch_count"] == 1:
        if (
            _receipt_requires_reconciliation(host)
            or host["retained_lease"] or not host["cleanup_complete"]
            or not host["lease_released"] or not host["termination_confirmed"]
            or host["quarantined"]
        ):
            return _result(ingress, "needs-decision", "governed-resume-reconciliation-required",
                           host=host, uncertain=True, codespace_name=name)
        return _result(ingress, "dispatched", "governed-resume-host-evidence-received",
                       host=host, codespace_name=name)
    return _result(ingress, "blocked", "governed-resume-host-blocked",
                   host=host, codespace_name=name)


def _execute_resume_cli(args: argparse.Namespace) -> None:
    result = execute_governed_resume(ingress_result_from_file(args.transport))
    write_codespaces_json(args.result_output, result)
    print(json.dumps({"dispatch_status": result["dispatch_status"],
                      "dispatch_reason": result["dispatch_reason"]}))
