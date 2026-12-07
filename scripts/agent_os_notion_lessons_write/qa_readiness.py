"""Read-only Actions ingress; a CI success is not a verified lesson finding."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
from functools import partial
from typing import TYPE_CHECKING, Callable, ClassVar, Literal

from .admission import REPOSITORY_ID, WORKFLOW_REF, WriteBlocked, _get

if TYPE_CHECKING:
    from .qa_draft import VerifiedQAFinding

VALIDATION_WORKFLOW_ID = 314047915
VALIDATION_PATH = ".github/workflows/agent-os-validation.yml"
_MAX_PAYLOAD = 512 * 1024


def _repo_id(record: dict, key: str) -> object:
    value = record.get(key)
    return value.get("id") if type(value) is dict else None


@dataclass(frozen=True, slots=True)
class CompletedValidationRun:
    run_id: int
    run_attempt: int
    pr_number: int
    head_sha: str


@dataclass(frozen=True, slots=True)
class LessonDraftReadiness:
    reason_code: str
    run: CompletedValidationRun | None = None
    finding_id: str | None = None
    catalog_entry_draft: dict | None = None
    publication_authorized: ClassVar[Literal[False]] = False
    approval_required: ClassVar[Literal[True]] = True


def _read_current_run(event, *, event_name, workflow_ref, read) -> CompletedValidationRun | str:
    if (event_name, workflow_ref) != ("workflow_run", WORKFLOW_REF):
        return "untrusted-workflow-context"
    if (
        type(event) is not dict or event.get("action") != "completed"
        or _repo_id(event, "repository") != REPOSITORY_ID
    ):
        return "untrusted-completion-event"
    notice = event.get("workflow_run")
    if type(notice) is not dict:
        return "untrusted-completion-event"
    run_id = notice.get("id")
    head = notice.get("head_sha")
    attempt = notice.get("run_attempt")
    if (
        type(run_id) is not int or not 0 < run_id < 2**63
        or type(attempt) is not int or not 0 < attempt < 2**31
        or type(head) is not str or re.fullmatch(r"[0-9a-f]{40}", head) is None
    ):
        return "invalid-run-binding"
    try:
        source = read(f"/actions/runs/{run_id}")
        if (
            type(source.get("id")) is not int or source.get("id") != run_id
            or type(source.get("run_attempt")) is not int or source.get("run_attempt") != attempt
            or source.get("head_sha") != head or source.get("status") != "completed"
            or source.get("workflow_id") != VALIDATION_WORKFLOW_ID
            or source.get("path") != VALIDATION_PATH or source.get("event") != "pull_request"
            or _repo_id(source, "repository") != REPOSITORY_ID
            or _repo_id(source, "head_repository") != REPOSITORY_ID
        ):
            return "untrusted-or-stale-source-run"
        associations = source.get("pull_requests")
        if type(associations) is not list or len(associations) != 1:
            return "ambiguous-pr-binding"
        pr_number = associations[0].get("number")
        if type(pr_number) is not int or not 0 < pr_number <= 9_999_999:
            return "ambiguous-pr-binding"
        current = read(f"/pulls/{pr_number}")
        if (
            current.get("number") != pr_number or current.get("state") != "open"
            or current["base"].get("ref") != "main"
            or _repo_id(current["base"], "repo") != REPOSITORY_ID
            or _repo_id(current["head"], "repo") != REPOSITORY_ID
            or current["head"].get("sha") != head
        ):
            return "untrusted-or-stale-pr-head"
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return "github-evidence-unavailable"
    return CompletedValidationRun(run_id, attempt, pr_number, head)


def prepare_completed_run_lesson_draft(
    event, *, event_name, workflow_ref, read,
    read_verified_finding: Callable[[CompletedValidationRun], VerifiedQAFinding | None] | None = None,
) -> LessonDraftReadiness:
    """Prepare a proposal, not a write. The host must authenticate the finding.

    The reader must validate an independent, public-safe QA record against
    this exact validation run/attempt and PR head. No event body, CI status,
    arbitrary artifact, or PR comment is proof of a finding. The hosted probe
    intentionally provides no reader until such a protected source exists.
    """
    run = _read_current_run(event, event_name=event_name, workflow_ref=workflow_ref, read=read)
    if isinstance(run, str):
        return LessonDraftReadiness(run)
    if read_verified_finding is None:
        return LessonDraftReadiness("independent-lesson-finding-unavailable", run)

    # The hosted read-only CLI does not install the Coder package. Keep its
    # import path independent of the optional protected composition.
    from .qa_draft import VerifiedQAFinding, build_qa_draft, require_bound_qa_finding

    try:
        finding = read_verified_finding(run)
    except Exception:
        return LessonDraftReadiness("independent-lesson-finding-unavailable", run)
    if type(finding) is not VerifiedQAFinding:
        return LessonDraftReadiness("independent-lesson-finding-unavailable", run)
    try:
        bound = require_bound_qa_finding(
            finding, pr_number=run.pr_number, expected_head=run.head_sha, finding_id=finding.finding_id,
        )
        if (
            type(bound.validation_run_id) is not int or bound.validation_run_id != run.run_id
            or type(bound.validation_run_attempt) is not int or bound.validation_run_attempt != run.run_attempt
        ):
            return LessonDraftReadiness("qa-draft-evidence-run-mismatch", run)
        properties = build_qa_draft(bound)
    except WriteBlocked as exc:
        return LessonDraftReadiness(str(exc), run)
    except (KeyError, TypeError, ValueError):
        return LessonDraftReadiness("qa-draft-invalid", run)
    # Refuse a draft for a head or attempt that advanced while reading the
    # finding. An old proposal can never become publication authorization.
    current = _read_current_run(event, event_name=event_name, workflow_ref=workflow_ref, read=read)
    if current != run:
        reason = current if isinstance(current, str) else "qa-draft-source-binding-changed"
        return LessonDraftReadiness(reason, run)
    return LessonDraftReadiness(
        "lesson-draft-review-required", run, bound.finding_id,
        {"target_lesson_id": None, "properties": properties},
    )


def inspect_completed_run(event, *, event_name, workflow_ref, read) -> str:
    return prepare_completed_run_lesson_draft(
        event, event_name=event_name, workflow_ref=workflow_ref, read=read,
    ).reason_code


def main() -> None:
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], "rb") as event_file:
            raw = event_file.read(_MAX_PAYLOAD + 1)
        event = json.loads(raw) if len(raw) <= _MAX_PAYLOAD else None
    except (KeyError, OSError, ValueError):
        event = None
    reason = inspect_completed_run(
        event, event_name=os.environ.get("GITHUB_EVENT_NAME"),
        workflow_ref=os.environ.get("GITHUB_WORKFLOW_REF"),
        read=partial(_get, qa_read_token=os.environ.get("GITHUB_TOKEN", "")),
    )
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"### Automatic lesson draft: no write\n\nDisposition: `{reason}`\n")


if __name__ == "__main__":
    main()
