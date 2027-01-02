"""Resolve governed invocation without a GCE execution route (#3101).

Existing Codespaces consumers own discovery, developer validation, validation-only
Scheduler resume, and fixed
diagnostics. The #3333 fixed implementation probe is admitted separately and
is not a generic Scheduler resume or PPUX projection executor.

Other legacy VM-only envelopes remain recognizable but explicitly unavailable:
selecting Codespaces without a qualified consumer would fabricate execution.
There is no GCE fallback or automatic migration of host-local authority.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

from ._json_evidence import write_json as write_codespaces_json
from importlib import import_module
import sys


SCHEMA_VERSION = "1.0"

# Non-authorizing selection; every selected operation verifies its own policy.
_OPERATION_BY_REASON = {
    "accepted-discovery-envelope": "discovery",
    "accepted-dev-validation-envelope": "dev-validation",
    "accepted-codespaces-diagnostic-envelope": "diagnostic",
    "accepted-envelope": "resume",
}

CODESPACES_PREFERRED_REASONS = frozenset(
    {
        "accepted-discovery-envelope",
        "accepted-dev-validation-envelope",
        "accepted-codespaces-diagnostic-envelope",
    "accepted-envelope",
    }
)

# These accepted ingress identities previously selected GCE. None has a
# qualified drop-in Codespaces consumer. Fail closed with a specific reason,
# retaining the public route/result schema until the ingress is retired.
RETIRED_GCE_REASONS = {
    "accepted-runtime-inspection-envelope": "vm-runtime-inspection-retired",
    "accepted-ruleset-admin-envelope": "ruleset-admin-gce-route-retired",
    "accepted-first-publication-activation-envelope": "publication-activation-gce-route-retired",
    "accepted-ppux-projection-envelope": "ppux-projection-codespaces-unqualified",
    "accepted-notion-read-envelope": "notion-read-separate-hosted-workflow",
}


def resolve_ingress_route(transport: dict[str, Any]) -> dict[str, Any]:
    """Choose a qualified Codespaces consumer or refuse execution.

    The returned route is non-authorizing; all consumers retain their own
    identity, currentness, and capability checks. The false fallback field is
    preserved for existing evidence readers.
    """
    reason = transport.get("reason")
    status = transport.get("status")

    if status != "accepted" or not isinstance(reason, str):
        preferred, code = "none", "route-no-accepted-envelope"
    elif reason in CODESPACES_PREFERRED_REASONS:
        preferred, code = "codespaces", "codespaces-first-ordinary-operation"
    else:
        preferred = "none"
        code = RETIRED_GCE_REASONS.get(reason, "route-unknown-envelope")

    return {
        "schema_version": SCHEMA_VERSION,
        "preferred": preferred,
        "gce_fallback_allowed": False,
        "reason_codes": [code],
        "operation": transport.get("operation"),
        "selected_operation": _OPERATION_BY_REASON.get(reason) if preferred == "codespaces" else None,
    }


def _execute_route_cli(args: argparse.Namespace) -> None:
    transport = json.loads(args.transport.read_text(encoding="utf-8"))
    if type(transport) is not dict:
        raise ValueError("transport-not-object")
    route = resolve_ingress_route(transport)
    write_codespaces_json(args.route_output, route)
    print(json.dumps(route, sort_keys=True))


# Fixed names only; no caller-defined imports or commands.
OPERATIONS = {
    "route": ("", "_execute_route_cli", ("route-output",)),
    "diagnostic": ("codespaces_diagnostic", "_execute_diagnostic_cli", ("route-output", "result-output")),
    "dev-validation": ("dev_validation_codespaces", "_execute_dev_validation_cli", ("route-output", "result-output")),
    "discovery": ("discovery_codespaces", "_execute_discovery_cli", ("route-output", "result-output")),
    "resume": ("governed_resume_codespaces", "_execute_resume_cli", ("result-output",)),
}


def main(argv: Sequence[str] | None = None) -> int:
    """One executable entrypoint for the existing Codespaces operations."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for name, (_, _, outputs) in OPERATIONS.items():
        child = commands.add_parser(name)
        child.add_argument("--transport", type=Path, required=True)
        for output in outputs:
            child.add_argument(f"--{output}", type=Path, required=True)
    args = parser.parse_args(argv)
    module, handler, outputs = OPERATIONS[args.operation]
    target = import_module(f".{module}", __package__) if module else sys.modules[__name__]
    try:
        getattr(target, handler)(args)
    except (OSError, ValueError, TypeError, UnicodeError):
        # The operation may already have started. Do not assert no effects.
        failure = {
            "schema_version": SCHEMA_VERSION,
            "dispatch_status": "needs-decision",
            "dispatch_reason": "codespaces-cli-operation-failed",
            "outcome_uncertain": True,
            "scheduler_invoked": None,
            "execution_authorized": False,
            "github_writes_authorized": False,
        }
        # Every operation declares at least one output; the last one is the
        # result evidence when present, otherwise the route evidence.
        output = getattr(args, outputs[-1].replace("-", "_"))
        try:
            write_codespaces_json(output, failure)
        except OSError:
            pass
        print(json.dumps(failure, sort_keys=True))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
