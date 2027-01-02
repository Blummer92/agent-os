"""Re-export shim; the canonical adapter lives in ``ckr6_production``.

The installed execution service cannot import this ``scripts.*`` package
(no distribution ships it), so the implementation moved to
``agent_os_execution_service.ckr6_production.qa_assignment_readback``.
Repository-checkout callers (the readiness ingress and its tests) keep
importing it from here. Default verdicts stay pass-only.
"""
from __future__ import annotations

from agent_os_execution_service.ckr6_production.qa_assignment_readback import (
    resolve_verified_qa_for_pr,
)

__all__ = ["resolve_verified_qa_for_pr"]
