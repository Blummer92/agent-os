"""Read-only, non-blocking CKR6 lesson-lifecycle observation for one PR head.

This is an adapter, not a classifier or a gate. It reuses:

* ``ckr6_mutation_gate.run_gate`` for the exact admission semantics
  (newest trusted owner request naming this head, postdating the head's
  Actions observation, answered by one trusted CKR6 result);
* the gate's own request parser and ``consume_ckr6_result_comment`` to
  recover that exact result and its comment id;
* ``lesson_learning_metrics._trusted_record`` for owner receipt authorship;
* ``ckr6_application_review.review_lesson_application`` for every decision.

It never supplies launch, provider, worker or QA evidence: none is
observable from GitHub comments, so delivery stays ``not-observed`` and
``independent`` stays ``not-verified``. Output is a bounded JSON record and
a step-summary table without lesson text. The exit status is always 0.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Mapping, Sequence

from .ckr6_application_review import review_lesson_application
from .ckr6_github_bridge import CKR6_RESULT_MARKER, consume_ckr6_result_comment
from .ckr6_lesson_fulfillment import LandingSubject, LookupEvidence
from .ckr6_model_gateway.contract import canonical_json, sha256_text
from .ckr6_mutation_gate import (
    DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID, GitHubIssueCommentReadUnavailable,
    PaginatedIssueCommentReader, _EnvTokenProvider, _load_event, _pr_parent_issue,
    _trusted_boundary_requests, run_gate,
)
from .ckr_guidance_delivery import DeliveryRefused, selection_from_verified_result
from .lesson_learning_loop import TRUSTED_RECEIPT_AUTHOR, parse_receipt_comment
from .lesson_learning_metrics import TRUSTED_RECEIPT_AUTHOR_ACCOUNT_ID, _trusted_record

NOTICE = (
    "Observation only: not a gate, not delivery evidence and not lesson compliance. "
    "Launch, provider and independent QA evidence are not readable from GitHub comments."
)


class _MemoReader:
    """Serve the gate and this observation from one bounded read per thread."""

    def __init__(self, reader: Any) -> None:
        self._reader = reader
        self._comments: dict[tuple[str, int], Sequence[Mapping[str, object]]] = {}

    def read_head_observed_at(self, *args: object) -> object:
        return self._reader.read_head_observed_at(*args)

    def read_issue_comments(self, repository: str, number: int) -> Sequence[Mapping[str, object]]:
        key = (repository, number)
        if key not in self._comments:
            self._comments[key] = tuple(self._reader.read_issue_comments(repository, number))
        return self._comments[key]


def _receipt_bodies(comments: Sequence[Mapping[str, object]]) -> dict[str, str | None]:
    """Owner-authored, unedited receipts by lesson; None means conflicting copies."""
    found: dict[str, set[str]] = {}
    for comment in comments:
        if not isinstance(comment, Mapping) or not _trusted_record(comment, login=TRUSTED_RECEIPT_AUTHOR,
                               account_id=TRUSTED_RECEIPT_AUTHOR_ACCOUNT_ID):
            continue
        body = comment.get("body")
        try:
            lesson = parse_receipt_comment(body)["lesson_id"]
        except (TypeError, ValueError):
            continue
        found.setdefault(lesson, set()).add(body)
    # An explicit None is a conflict, not a malformed string masquerading as a
    # receipt. Keep the lesson key so review_lesson_application marks it invalid
    # rather than silently treating conflicting owner receipts as absent.
    return {lesson: (next(iter(bodies)) if len(bodies) == 1 else None)
            for lesson, bodies in found.items()}


def observe_pull_request(
    *, reader: Any, repository: str, issue_number: int, pr_number: int,
    head_repository: str, head_branch: str, head_sha: str,
) -> dict[str, object]:
    """Return a bounded observation record; never raises for evidence gaps."""
    memo = _MemoReader(reader)
    record: dict[str, object] = {
        "observation_only": True, "pr_number": pr_number, "head_sha": head_sha,
        "admission": None, "selection_refusal": None, "review": None,
    }
    decision = run_gate(
        reader=memo, repository=repository, issue_number=issue_number, pr_number=pr_number,
        head_repository=head_repository, head_branch=head_branch, head_sha=head_sha,
    )
    record["admission"] = decision.reason_code
    if not decision.admitted:
        return record
    try:
        threads = ([("pr", pr_number)] if issue_number == pr_number
                   else [("issue", issue_number), ("pr", pr_number)])
        comments = {number: memo.read_issue_comments(repository, number) for _, number in threads}
    except GitHubIssueCommentReadUnavailable as exc:
        record["selection_refusal"] = exc.reason_code
        return record
    request = next(
        (item for kind, number in threads
         for item in _trusted_boundary_requests(
             comments[number], repository=repository, thread_number=number, target_kind=kind,
             allowed_actor=DEFAULT_ALLOWED_ACTOR, allowed_actor_id=DEFAULT_ALLOWED_ACTOR_ID)
         if item.comment_id == decision.request_comment_id),
        None,
    )
    if request is None:
        record["selection_refusal"] = "admitted-request-not-reread"
        return record
    answers: dict[int, dict[str, object]] = {}
    for comment in request.thread_comments:
        body = comment.get("body") if isinstance(comment, Mapping) else None
        if type(body) is not str or not body.startswith(CKR6_RESULT_MARKER + "\n"):
            continue
        try:
            answers[comment["id"]] = consume_ckr6_result_comment(
                comment,
                expected_request_comment_id=request.comment_id,
                expected_request_created_at=request.created_at,
                expected_issue_number=request.envelope.issue_number,
                expected_repository=repository,
                expected_operation=request.envelope.operation,
                expected_attempt_id=(request.envelope.attempt_id
                                     if request.envelope.operation == "failed-repair" else None),
                expected_target_kind=request.target_kind,
            )
        except (TypeError, ValueError, KeyError):
            continue
    if len(answers) != 1:
        # Receipts name one result comment; duplicates cannot be bound.
        record["selection_refusal"] = "result-comment-not-unique"
        return record
    ((result_comment_id, result),) = answers.items()
    try:
        selected = selection_from_verified_result(result)
    except DeliveryRefused as exc:
        record["selection_refusal"] = str(exc)
        record["selected_lesson_ids"] = [
            item for item in result.get("selected_lesson_ids", ()) if type(item) is str
        ] if isinstance(result.get("selected_lesson_ids"), list) else []
        return record
    linked = () if issue_number == pr_number else (issue_number,)
    subject = LandingSubject(repository, linked, pr_number, head_sha,
                             f"ckr6-observation:{pr_number}", pr_thread_only=not linked)
    lookup = LookupEvidence(subject, request.comment_id, sha256_text(canonical_json(result)), selected)
    receipts = _receipt_bodies([comment for _, number in threads for comment in comments[number]])
    review = review_lesson_application(
        lookup=lookup, result=result, result_comment_id=result_comment_id,
        receipt_comments=receipts,
    )
    record["result_comment_id"] = result_comment_id
    record["review"] = review.as_dict()
    return record


def _cell(value: object) -> str:
    """One inert inline-code table cell: result text can never add rows or markup."""
    text = " ".join(str(value).split()).replace("`", "'").replace("|", "/")
    return f"`{text[:120]}`"


def render_summary(record: Mapping[str, object]) -> str:
    lines = ["### CKR6 lesson lifecycle (observation)", "", NOTICE, "",
             f"- PR #{record['pr_number']} head {_cell(str(record['head_sha'])[:12])}",
             f"- Manual owner-request admission (gate's run_gate): {_cell(record['admission'])}"]
    if record.get("selection_refusal"):
        lines.append(f"- Selection not reviewable: {_cell(record['selection_refusal'])}")
    review = record.get("review")
    if isinstance(review, Mapping):
        lines += [f"- Review: {_cell(review['reason'])}", "",
                  "| Lesson | Revision | Delivery | Reviewed | Disposition | Independent QA |",
                  "|---|---|---|---|---|---|"]
        for row in review["lessons"]:
            disposition = row["disposition"] + (f" ({row['reason_code']})" if row["reason_code"] else "")
            lines.append("| " + " | ".join(_cell(value) for value in (
                row["lesson_id"], row["source_revision"], row["delivery"], row["review"],
                disposition, row["independent"])) + " |")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None,
         reader: Any = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--event", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--issue-number", type=int, default=None)
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        print(json.dumps({"observation_only": True, "error": "ArgumentError"}, sort_keys=True))
        return 0
    try:
        event = _load_event(args.event)
        pull = event["pull_request"]
        pr_number, head = pull["number"], pull["head"]
        issue_number = args.issue_number
        if issue_number is None:
            issue_number = _pr_parent_issue(pull, pr_number)
            if issue_number is None:
                raise ValueError("issue-link-missing")
        elif issue_number == pr_number and (
                pull.get("draft") is not True or _pr_parent_issue(pull, pr_number) is not None):
            # Same PR-thread override preconditions as the gate's main().
            raise ValueError("pr-thread-override-refused")
        record = observe_pull_request(
            reader=reader or PaginatedIssueCommentReader(token_provider=_EnvTokenProvider(env)),
            repository=args.repository, issue_number=issue_number, pr_number=pr_number,
            head_repository=head["repo"]["full_name"], head_branch=head["ref"], head_sha=head["sha"],
        )
    except Exception as exc:  # noqa: BLE001 - observation must never block or leak bodies
        record = {"observation_only": True, "error": type(exc).__name__}
    print(json.dumps(record, sort_keys=True))
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary and "pr_number" in record:
        try:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(render_summary(record))
        except OSError:
            pass  # the JSON record above is already the observation
    return 0


if __name__ == "__main__":
    sys.exit(main())
