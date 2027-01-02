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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence


@dataclass(frozen=True, slots=True)
class CodespacesOperation:
    """One CLI adapter shared by the existing distinct Codespaces consumers.

    This only parses the fixed workflow arguments. Each operation retains its
    original ingress, authorization, remote transport and result ownership.
    """

    description: str | None
    outputs: tuple[str, ...]
    execute: Callable[[argparse.Namespace], None]

    def run(self, argv: Sequence[str] | None = None) -> int:
        parser = argparse.ArgumentParser(description=self.description)
        parser.add_argument("--transport", type=Path, required=True)
        for option in self.outputs:
            parser.add_argument(f"--{option}", type=Path, required=True)
        self.execute(parser.parse_args(argv))
        return 0


def write_codespaces_json(path: Path, payload: object) -> None:
    """Use the same durable CLI evidence encoding for all Codespaces operations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


SCHEMA_VERSION = "1.0"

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
    }


def _execute_route_cli(args: argparse.Namespace) -> None:
    transport = json.loads(args.transport.read_text(encoding="utf-8"))
    route = resolve_ingress_route(transport)
    write_codespaces_json(args.route_output, route)
    print(json.dumps(route, sort_keys=True))


# The workflow-visible main is the same bound CodespacesOperation.main used
# by the other Codespaces transports, not a second CLI implementation.
ROUTE_OPERATION = CodespacesOperation(__doc__, ("route-output",), _execute_route_cli)


def main(
    argv: Sequence[str] | None = None, *,
    operation: CodespacesOperation | None = None,
) -> int:
    """The sole CLI main for all fixed Codespaces operations.

    Individual modules expose their existing python -m entry, passing a
    fixed operation object; no operation creates a second main or dispatcher.
    """
    return (ROUTE_OPERATION if operation is None else operation).run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
