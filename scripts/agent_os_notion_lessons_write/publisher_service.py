"""Make the protected learning publisher's status visible to its supervisor.

``run_protected_publisher`` returns its status only to the in-process caller.
This module turns that status into the two signals a ``Type=oneshot`` systemd
supervisor already understands: one JSON log line on standard output (which
journald keeps) and a process exit status (which ``OnFailure=`` acts on).

Exit statuses, by publisher status:

* ``0``: ``learning-recovery-scan-complete`` or ``learning-recovery-window-complete``
* ``3``: ``learning-publication-disabled`` (same code as the CKR6 autonomous CLI)
* ``5``: ``learning-recovery-budget-exhausted``: listing alone used the whole
  cooperative budget and no event was attempted; a repeat is a stall
* ``1``: every other status (unconfirmed, blocked, independent reader or
  reservation credential unavailable) and anything unexpected

Only the status name is logged. No key, page, payload, token or grant leaves
the publisher through this line. Nothing here enables publication: the
publishing switches are read, unchanged, by ``run_protected_publisher``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from . import protected_publisher

COMPONENT = "learning-publisher"

# Managed by the owner of the protected publisher host, never by a checkout.
PROVIDERS_FILE = Path("/opt/agent-os/learning_publisher_bindings.py")
_PORTS = {"policy_is_current", "novel_policy_is_current", "novel_grant_is_current",
          "read_novel_qualification"}

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_DISABLED = 3
EXIT_BUDGET_EXHAUSTED = 5

_EXIT_STATUS = {
    "learning-recovery-scan-complete": EXIT_OK,
    "learning-recovery-window-complete": EXIT_OK,
    "learning-publication-disabled": EXIT_DISABLED,
    "learning-recovery-budget-exhausted": EXIT_BUDGET_EXHAUSTED,
}

_INVALID_STATUS = "learning-publisher-invalid-status"
_UNCONFIRMED = "learning-publication-unconfirmed"


def exit_code_for(status):
    """Return the supervisor exit status for one publisher status."""
    if type(status) is not str:
        return EXIT_FAILED
    return _EXIT_STATUS.get(status, EXIT_FAILED)


def report(status, stream=None):
    """Write one JSON status line and return the matching exit status.

    A failed write never changes the exit status, so the supervisor still sees
    a budget stall through its exit code even when logging is broken.
    """
    state = status if type(status) is str else _INVALID_STATUS
    line = json.dumps({"component": COMPONENT, "state": state}, sort_keys=True)
    try:
        print(line, file=sys.stdout if stream is None else stream, flush=True)
    except (OSError, ValueError):
        pass
    return exit_code_for(status)


def run_and_report(*, stream=None, **ports):
    """Run one publisher wake with the supervisor's ports and report it.

    The protected supervisor passes its independently authenticated providers
    (``policy_is_current`` and the exact-content qualification, policy and
    grant ports) and
    exits with the returned value: ``sys.exit(run_and_report(...))``.
    """
    try:
        status = protected_publisher.run_protected_publisher(**ports)
    except Exception:
        status = _UNCONFIRMED
    return report(status, stream)


def _installed_ports():
    """The owner-installed providers, or none.

    ``PROVIDERS_FILE`` must pass the generic owner-installed ownership and
    mode checks (not the stricter CKR6 bindings contract), and its
    ``load_publication_ports()`` must return exactly the
    four callables. It is not read while publishing is switched off.
    """
    none = {"policy_is_current": None}
    if os.environ.get("AGENT_OS_LEARNING_PUBLISH_ENABLED") != "true":
        return none
    try:
        from agent_os_execution_service.ckr6_actions_protected_host import (
            load_owner_service_module,
        )

        ports = load_owner_service_module(PROVIDERS_FILE).load_publication_ports()
        if (type(ports) is dict and set(ports) == _PORTS
                and all(callable(port) for port in ports.values())):
            return ports
    except Exception:
        pass
    return none


def main(argv=None):
    """Entry point for the default-off service template.

    The repository holds no authenticated policy or grant provider. With the
    shipped switch this reports ``learning-publication-disabled`` (exit 3).
    With the switch on it uses the four providers the owner installed at
    ``PROVIDERS_FILE``; if any is missing or untrusted it passes none and
    reports ``learning-publication-blocked`` (exit 1).
    """
    if argv:
        return report(_INVALID_STATUS)
    return run_and_report(**_installed_ports())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
