"""Protected QA-to-CKR5 handoff; no publication or activation authority.

The trusted host supplies an original assignment metadata lookup and a
configured independently authenticated QA reader. A GitHub CI job must not
construct or supply either source from PR-controlled material.
"""
from __future__ import annotations

from typing import Callable

from .host import TrustedCoderHost, TrustedTaskMetadata
from .qa_attestation import AuthenticatedQAOutcomeReader
from .learning import VerifiedEngineeringOutcome


def stage_verified_qa_learning(
    *, pr_number: int, head_sha: str,
    read_assignment_for_pr: Callable[[int, str], str],
    read_metadata: Callable[[str], TrustedTaskMetadata],
    qa_reader: AuthenticatedQAOutcomeReader,
    host: TrustedCoderHost,
) -> str:
    """Reuse the existing signed QA reader and host learning journal."""
    from scripts.agent_os_notion_lessons_write.qa_v2_assignment_readback import (
        resolve_verified_qa_for_pr,
    )
    if type(host) is not TrustedCoderHost:
        return "learning-host-unavailable"
    outcome = resolve_verified_qa_for_pr(
        pr_number, head_sha, read_assignment_for_pr=read_assignment_for_pr,
        qa_reader=qa_reader,
    )
    if type(outcome) is not VerifiedEngineeringOutcome:
        return "learning-qa-evidence-unverified"
    try:
        metadata = read_metadata(outcome.assignment_id)
        if (type(metadata) is not TrustedTaskMetadata
                or metadata.task_id != outcome.assignment_id
                or metadata.repository != outcome.repository
                or metadata.linked_issue_numbers != (outcome.issue_number,)):
            return "learning-assignment-mismatch"
        # The host and intake re-read the signed outcome before staging.
        return host.after_verified_qa(metadata, expected_outcome=outcome)
    except Exception:
        return "learning-handoff-unavailable"
