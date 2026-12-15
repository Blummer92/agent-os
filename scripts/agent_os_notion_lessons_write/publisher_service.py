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
import sys

from . import protected_publisher

COMPONENT = "learning-publisher"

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
    (``policy_is_current``, ``grant_is_current`` and any novel-route ports) and
    exits with the returned value: ``sys.exit(run_and_report(...))``.
    """
    try:
        status = protected_publisher.run_protected_publisher(**ports)
    except Exception:
        status = _UNCONFIRMED
    return report(status, stream)


def main(argv=None):
    """Entry point for the default-off service template.

    The repository holds no authenticated policy or grant provider, so this
    entry point passes none. With the shipped switch it reports
    ``learning-publication-disabled`` (exit 3); with the switch on and no
    providers it reports ``learning-publication-blocked`` (exit 1). Before
    enablement the deployment's supervisor must call ``run_and_report`` with
    its providers instead.
    """
    if argv:
        return report(_INVALID_STATUS)
    return run_and_report(policy_is_current=None, grant_is_current=None)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
