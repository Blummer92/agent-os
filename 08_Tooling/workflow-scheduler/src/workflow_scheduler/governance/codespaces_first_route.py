"""Resolve governed invocation without a GCE execution route (#3101).

Existing Codespaces consumers own discovery, developer validation, and fixed
diagnostics. The #3333 fixed implementation probe is admitted separately and
is not a generic Scheduler resume or PPUX projection executor.

Legacy VM-only envelopes remain recognizable but explicitly unavailable:
selecting Codespaces without a qualified consumer would fabricate execution.
There is no GCE fallback or automatic migration of host-local authority.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"

CODESPACES_PREFERRED_REASONS = frozenset(
    {
        "accepted-discovery-envelope",
        "accepted-dev-validation-envelope",
        "accepted-codespaces-diagnostic-envelope",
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
    "accepted-envelope": "governed-resume-codespaces-unqualified",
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", type=Path, required=True)
    parser.add_argument("--route-output", type=Path, required=True)
    args = parser.parse_args(argv)
    transport = json.loads(args.transport.read_text(encoding="utf-8"))
    route = resolve_ingress_route(transport)
    args.route_output.parent.mkdir(parents=True, exist_ok=True)
    args.route_output.write_text(
        json.dumps(route, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(route, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
