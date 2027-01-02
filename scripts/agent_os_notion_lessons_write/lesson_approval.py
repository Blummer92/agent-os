"""Propose a lesson on a PR, then let the existing writer publish only what the owner approved.

``draft`` and ``revise`` print a PR comment and write nothing. ``approved_lesson``
is called by the owner-command runner. It returns the exact text only when the PR
is merged at the reviewed revision and the owner's newest decision on that text is
an unedited approval. The digest covers the revision, evidence and text, so a
change to any of them needs a new approval.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
import textwrap

from .admission import (
    COMMAND_PREFIX, PR_LESSON_REQUEST, REPOSITORY, REPOSITORY_ID, WriteBlocked, _get, is_owner,
)
from .catalog import SUPPORTING_SOURCE_LINKS, WRITABLE_TYPES, entry_values, validate_entry

MARKER = "<!-- agent-os-lesson-proposal:v1 -->"
MAX_COMMENT_PAGES = 10
_EVIDENCE = ("finding", "finding_url", "fix", "fix_commit", "verification", "verification_url")
_SHA = re.compile(r"[a-f0-9]{40}")
_LINK = re.compile(r"https://github\.com/Blummer92/agent-os/"
                   r"(?:(?:pull|issues)/[1-9][0-9]{0,6}(?:#[A-Za-z0-9_-]{1,64})?|actions/runs/[1-9][0-9]{0,19})")
_RECORD = re.compile(r"~~~~json\n(\{[^\n]*\})\n~~~~")
_DECISION = re.compile(r"/agent-os lesson-(approve|reject|edit) ([a-f0-9]{40}) ([a-f0-9]{64})(\n.*)?", re.DOTALL)


@dataclass(frozen=True)
class Proposal:
    pr: int
    head: str
    evidence: dict
    properties: dict
    automatic: bool = False

    @property
    def record(self) -> str:
        record = {"pr": self.pr, "head_sha": self.head, "evidence": self.evidence,
                  "properties": self.properties}
        if self.automatic:
            record["automatic"] = True
        return json.dumps(record, sort_keys=True, separators=(",", ":"))

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.record.encode("ascii")).hexdigest()

    @property
    def request_id(self) -> str:
        return f"pr-lesson-{self.pr}-{self.digest}"


def _build(pr, head, evidence, properties, *, automatic=False) -> Proposal:
    """Validate once for both a new proposal and one read back from GitHub."""
    if (type(automatic) is not bool or type(pr) is not int or not 0 < pr < 100_000 or type(head) is not str or not _SHA.fullmatch(head)
            or type(evidence) is not dict or set(evidence) != set(_EVIDENCE)
            or any(type(v) is not str or not v.strip() or len(v) > 512 or not v.isprintable() or "~~~~" in v
                   for v in evidence.values())
            or not _SHA.fullmatch(evidence["fix_commit"])
            or not _LINK.fullmatch(evidence["finding_url"]) or not _LINK.fullmatch(evidence["verification_url"])):
        raise WriteBlocked("lesson-evidence-invalid")
    if type(properties) is not dict:
        raise WriteBlocked("lesson-proposal-invalid")
    values = entry_values(properties)
    try:
        validate_entry({"target_lesson_id": None, "properties": values})
    except (ValueError, TypeError):
        raise WriteBlocked("lesson-proposal-invalid") from None
    shown = [item for value in values.values() for item in (value if type(value) is tuple else (value,))]
    if (values.get("Source Link") != f"https://github.com/{REPOSITORY}/pull/{pr}"
            or any(not item.isprintable() or "~~~~" in item for item in shown)):
        raise WriteBlocked("lesson-proposal-invalid")
    return Proposal(pr, head, dict(evidence), values, automatic)


def render(proposal: Proposal) -> str:
    """Exact text in literal blocks, so nothing the owner approves can be hidden."""
    def block(pairs):
        lines = []
        for name, value in pairs:
            text = ", ".join(value) if type(value) is tuple else value
            lines += [name + ":", textwrap.fill(text, 88, initial_indent="  ", subsequent_indent="  ",
                                               break_long_words=False, break_on_hyphens=False)]
        return "~~~~text\n" + "\n".join(lines) + "\n~~~~"

    e, bound = proposal.evidence, f"{proposal.head} {proposal.digest}"
    return "\n".join((
        MARKER, "### Proposed lesson: needs your decision", "",
        f"PR #{proposal.pr} at revision `{proposal.head}`. Passing QA or merging does not approve this.", "",
        "**Evidence**", "",
        block((("QA finding", e["finding"]), ("Verified fix", e["fix"]), ("Proof the fix works", e["verification"]))),
        "", f"Finding: {e['finding_url']}", "", f"Fix commit: {e['fix_commit']}", "",
        f"Proof: {e['verification_url']}", "",
        "**Exact text that would be published**", "", block(proposal.properties.items()), "",
        "**Decide** by posting one of these as a new comment on this PR:", "",
        "Approve:", "~~~~text", "/agent-os lesson-approve " + bound, "~~~~",
        "Reject:", "~~~~text", "/agent-os lesson-reject " + bound, "~~~~",
        "Edit, with one line for each changed field (the edited text then needs its own approval):",
        "~~~~text", "/agent-os lesson-edit " + bound, "Guardrail: your replacement text", "~~~~",
        *((("Approve before or after merge; publication follows both approval and merge automatically.", "")
           if proposal.automatic else
           ("After approval and merge, publish by posting this on any ordinary issue:",
            "~~~~text", COMMAND_PREFIX + proposal.request_id, "~~~~", ""))),
        "<details><summary>Bound record</summary>", "", "~~~~json", proposal.record, "~~~~", "", "</details>",
    ))


def read_proposal(body: object) -> Proposal | None:
    """Return a proposal only if its visible text is exactly what its record renders."""
    if type(body) is not str or not body.startswith(MARKER):
        return None
    body = body.replace("\r\n", "\n").strip()
    match = _RECORD.search(body)
    try:
        raw = json.loads(match.group(1))
        if set(raw) not in ({"pr", "head_sha", "evidence", "properties"},
                            {"pr", "head_sha", "evidence", "properties", "automatic"}):
            return None
        proposal = _build(raw["pr"], raw["head_sha"], raw["evidence"],
                          raw["properties"], automatic=raw.get("automatic", False))
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        # Anyone can comment, so a malformed record is skipped, never fatal.
        return None
    # Property order is presentation only; the record itself is sorted.
    return proposal if render(_sorted(proposal)) == body else None


def _sorted(proposal: Proposal) -> Proposal:
    return Proposal(proposal.pr, proposal.head, proposal.evidence,
                    dict(sorted(proposal.properties.items())), proposal.automatic)


def _pages(path: str) -> list:
    rows = []
    for page in range(1, MAX_COMMENT_PAGES + 1):
        batch = _get(f"{path}?per_page=100&page={page}", max_bytes=8 * 1024 * 1024, expect=list)
        rows += batch
        if len(batch) < 100:
            return rows
    raise WriteBlocked("canonical-owner-request-unavailable")


def _pull(pr: int) -> dict:
    pull = _get(f"/pulls/{pr}", max_bytes=256 * 1024)
    if pull["number"] != pr or pull["base"]["repo"]["id"] != REPOSITORY_ID:
        raise WriteBlocked("canonical-owner-request-unavailable")
    return pull


def _find(comments: list, pr: int, digest: str) -> Proposal | None:
    for comment in comments:
        proposal = read_proposal(comment["body"])
        if proposal is not None and (proposal.pr, proposal.digest) == (pr, digest):
            return proposal
    return None


def _latest_decision(comments: list, proposal: Proposal) -> tuple[str, str] | None:
    """The owner's newest decision on this text. An edited comment never approves."""
    latest = None
    for comment in sorted(comments, key=lambda row: row["id"]):
        # GitHub sends no user once an account is deleted.
        if not is_owner(comment["user"] or {}):
            continue
        match = _DECISION.fullmatch((comment["body"] or "").replace("\r\n", "\n").strip())
        if match is None or match.group(3) != proposal.digest:
            continue
        verb, head, rest = match.group(1), match.group(2), match.group(4) or ""
        valid = comment["created_at"] == comment["updated_at"] and head == proposal.head
        if verb == "approve" and not valid:
            verb = "invalid"
        latest = (verb, rest)
    return latest


def latest_approved_automatic(pr: int, head: str) -> tuple[int, Proposal] | None:
    """Find the latest exact-head automatic proposal with a live owner approval."""
    comments = _pages(f"/issues/{pr}/comments")
    proposals = []
    for comment in comments:
        proposal = read_proposal(comment.get("body"))
        if proposal is not None and proposal.automatic and proposal.pr == pr and proposal.head == head:
            proposals.append((comment["id"], proposal))
    if not proposals:
        return None
    _, proposal = max(proposals, key=lambda item: item[0])
    if _latest_decision(comments, proposal) != ("approve", ""):
        return None
    command = f"/agent-os lesson-approve {head} {proposal.digest}"
    for comment in sorted(comments, key=lambda row: row["id"], reverse=True):
        if (is_owner(comment.get("user") or {})
                and comment.get("body") == command
                and comment.get("created_at") == comment.get("updated_at")):
            return comment["id"], proposal
    return None


def approved_lesson(request_id: str) -> dict | None:
    """Exact approved text for a PR lesson request, None for a catalog request, or refuse."""
    match = PR_LESSON_REQUEST.fullmatch(request_id)
    if match is None:
        return None
    pr, digest = int(match.group(1)), match.group(2)
    try:
        pull = _pull(pr)
        if pull["merged"] is not True or pull["base"]["ref"] != "main":
            raise WriteBlocked("lesson-pr-not-merged")
        comments = _pages(f"/issues/{pr}/comments")
        proposal = _find(comments, pr, digest)
        if proposal is None or pull["head"]["sha"] != proposal.head:
            raise WriteBlocked("lesson-approval-stale")
        if _latest_decision(comments, proposal) != ("approve", ""):
            raise WriteBlocked("lesson-approval-missing")
        return dict(proposal.properties)
    except WriteBlocked:
        raise
    except Exception:
        raise WriteBlocked("canonical-owner-request-unavailable") from None


def _require_ready(pr: int, head: str) -> None:
    pull = _pull(pr)
    if (pull["state"] != "open" or pull["draft"] is not False or pull["base"]["ref"] != "main"
            or pull["head"]["sha"] != head
            or pull["mergeable_state"] not in ("clean", "unstable", "has_hooks")):
        raise WriteBlocked("lesson-pr-not-ready")


def _checked(proposal: Proposal) -> str:
    from .relevance_qualification import reviewed_reader_contract

    if not reviewed_reader_contract(proposal.properties):
        raise WriteBlocked("lesson-proposal-invalid")
    return render(_sorted(proposal))


def draft(pr: int, value: dict) -> str | None:
    """Comment text for one finding, or None when CKR5 finds nothing reusable."""
    _require_shape(value)
    _require_ready(pr, value["head_sha"])
    proposal = candidate_proposal(pr, value)
    return None if proposal is None else _checked(proposal)


def _require_shape(value: object) -> None:
    if type(value) is not dict or set(value) != {"head_sha", "candidate", "metadata", "evidence"}:
        raise WriteBlocked("lesson-evidence-invalid")


def candidate_proposal(pr: int, value: dict) -> Proposal | None:
    """Validate one finding without asking the owner anything.

    This works on a Draft PR so a candidate can be shown before it is Ready. It
    renders no decision commands and posts nothing; ``draft`` remains the only
    way to ask for approval.
    """
    _require_shape(value)
    from agent_os_execution_service.lesson_learning_loop import capture_lesson_candidate

    lesson = capture_lesson_candidate(value["candidate"])["lesson_proposal"]
    if lesson is None:
        return None
    entry = lesson["catalog_entry_draft"]
    if (lesson["operation"] != "create" or lesson["catalog_ready"] is not True
            or type(value["metadata"]) is not dict or set(value["metadata"]) & set(entry["properties"])):
        raise WriteBlocked("lesson-proposal-invalid")
    proposal = _build(pr, value["head_sha"], value["evidence"], {**entry["properties"], **value["metadata"]})
    if proposal.evidence["fix_commit"] not in {row["sha"] for row in _pages(f"/pulls/{pr}/commits")}:
        raise WriteBlocked("lesson-evidence-invalid")
    _checked(proposal)
    return proposal


def revise(pr: int, digest: str) -> str:
    """Apply the owner's newest edit comment; the result is a new, unapproved proposal."""
    comments = _pages(f"/issues/{pr}/comments")
    proposal = _find(comments, pr, digest)
    decision = None if proposal is None else _latest_decision(comments, proposal)
    if decision is None or decision[0] != "edit":
        raise WriteBlocked("lesson-edit-missing")
    _require_ready(pr, proposal.head)
    changes = {}
    for line in decision[1].strip().splitlines():
        name, separator, text = line.partition(":")
        if (not separator or name in changes
                or WRITABLE_TYPES.get(name) not in ("title", "rich_text", "select")
                or name == SUPPORTING_SOURCE_LINKS):
            raise WriteBlocked("lesson-edit-invalid")
        changes[name] = text.strip()
    if not changes:
        raise WriteBlocked("lesson-edit-invalid")
    return _checked(_build(pr, proposal.head, proposal.evidence, {**proposal.properties, **changes}))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print a lesson proposal for a PR. Posts and publishes nothing.")
    parser.add_argument("--pr", type=int, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--finding", type=Path, help="JSON with head_sha, candidate, metadata and evidence")
    source.add_argument("--revise", metavar="DIGEST", help="apply the owner's edit to this proposal")
    args = parser.parse_args(argv)
    for name in ("agent-os-execution-service", "agent-memory-context-manager"):
        sys.path.append(str(Path(__file__).resolve().parents[2] / "08_Tooling" / name / "src"))
    try:
        body = (draft(args.pr, json.loads(args.finding.read_text(encoding="utf-8")))
                if args.finding else revise(args.pr, args.revise))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"No proposal: {exc}\n")
    if body is None:
        parser.exit(0, "No lesson: nothing reusable in this finding.\n")
    print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
