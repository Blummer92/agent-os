"""Public, advisory code anchors for the CKR6 presentation path."""

from __future__ import annotations

import base64
import binascii
import hmac
import re
from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha1, sha256
from urllib.parse import quote

from agent_memory_context_manager.coding_knowledge_selection import (
    _APPLICABILITY_REASON,
    _applicability_tokens,
    _definition_case_satisfied,
    _parse_definition_case,
    _APPLICABILITY_MAX_CASES,
    _CONTEXT_TOKEN,
    evaluate_applicability,
)
from agent_memory_context_manager.lesson_preflight import _as_selection_candidate
from agent_memory_context_manager.structural_context import structural_findings_from_report

from .issue_start_lesson_preflight import guidance_digest
from .ckr_guidance_delivery import DeliveryRefused, resolve_guidance, selection_from_verified_result
from .lesson_reader_composition import (
    LessonReadUnavailableError, bind_selected_lesson_row_reader, validate_selected_lesson_rows,
)

# Only public diagnostic vocabulary can cross from the selection trace.
# A match is the intersection with the public request, not copied lesson text.
_PUBLIC_MATCH_TERMS = frozenset({
    "artifact", "authenticity", "baseline", "bounded", "catalogue", "completeness",
    "cursor", "digest", "evidence", "github", "identity", "notion", "pagination",
    "provenance", "receipt", "retry", "revision", "timeout", "validation",
})
_MAX_ANCHORS = 4
_MAX_SOURCE_LESSONS = 4
_MAX_REVIEW_TARGETS = 6
# Presentation-only, typed task-signal evidence for the signed v6 PR card.
# Private Notion prose is never part of this representation.
_MATCH_TOKEN = re.compile(r"[a-z0-9_-]{3,40}")
_MAX_MATCH_TERMS = 5
_MAX_V7_MATCH_TERMS = 6
_MAX_MATCH_CASES = 3
_PUBLIC_PATH = re.compile(r"[A-Za-z0-9_./-]{1,240}\.py")
_SHA = re.compile(r"[0-9a-f]{40}")
_LESSON = re.compile(r"LL-[1-9][0-9]{0,9}")
_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_KINDS = {"function_definition": "Function", "class_definition": "Class"}
_PUBLIC_SOURCE = re.compile(r"https://github\.com/Blummer92/agent-os/(?:issues|pull)/[1-9][0-9]{0,9}")
_PUBLIC_NOTION = re.compile(r"https://www\.notion\.so/[0-9a-f]{32}")
_NOTION_PAGE_URL = re.compile(
    r"https://(?:www\.)?notion\.so/(?:[A-Za-z0-9_-]{1,100}/)?"
    r"(?:[A-Za-z0-9_-]{1,100}-)?([0-9a-fA-F]{32})"
)
# Notion switched its API page.url to app.notion.com/p/<id> in June 2026.
# Do not trust the domain alone: the page ID must still match the selected row.
_NOTION_APP_PAGE_URL = re.compile(
    r"https://app\.notion\.com/p/(?:[A-Za-z0-9_-]{1,100}-)?"
    r"([0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
_NOTION_PAGE_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32}")
_ISSUE_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_ISSUE_FILE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
_MAX_ISSUE_BODY_BYTES = 32 * 1024
_MAX_ISSUE_REQUIRED_FILES = 8
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$")


def _issue_metadata_keys_unique(scan) -> bool:
    """Do not trust YAML duplicate keys silently overwritten by safe_load.

    Inspect the canonical scanner's one discovered metadata candidate rather
    than interpreting the surrounding issue Markdown as YAML.
    """
    import yaml
    from yaml.nodes import MappingNode, ScalarNode

    if len(scan.candidates) != 1:
        return False
    try:
        top = yaml.compose(scan.candidates[0].raw, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return False
    if not isinstance(top, MappingNode):
        return False
    root_keys = [key.value for key, _ in top.value if isinstance(key, ScalarNode)]
    if len(root_keys) != len(top.value) or len(root_keys) != len(set(root_keys)):
        return False
    blocks = [value for key, value in top.value if key.value == "agent_os_issue_acceptance"]
    if len(blocks) != 1 or not isinstance(blocks[0], MappingNode):
        return False
    keys = [key.value for key, _ in blocks[0].value if isinstance(key, ScalarNode)]
    return len(keys) == len(blocks[0].value) and len(keys) == len(set(keys))


def _issue_revision(value: object) -> bool:
    from .ckr6_github_bridge import _utc

    if type(value) is not str or _ISSUE_TIMESTAMP.fullmatch(value) is None:
        return False
    try:
        _utc(value, "issue updated_at")
    except ValueError:
        return False
    return True


def _issue_required_files(paths: object) -> bool:
    return (
        type(paths) is list and 1 <= len(paths) <= _MAX_ISSUE_REQUIRED_FILES
        and all(type(path) is str and len(path) <= 240 and _ISSUE_FILE.fullmatch(path)
                and not ({"..", "."} & set(path.split("/"))) for path in paths)
        and len(set(paths)) == len(paths)
    )


def _verified_issue_scope(repository: str, number: int, record: object) -> dict | None:
    """Return bounded, public issue metadata, never a selection input.

    GitHub's updated_at and body digest describe one observed snapshot,
    not an immutable Git revision. Re-read both immediately before postback.
    """
    from scripts.agent_os_issue_acceptance.parse_issue import (
        project_issue_metadata, scan_issue_metadata,
    )

    if (
        not isinstance(record, Mapping)
        or type(record.get("number")) is not int
        or record["number"] != number
        or "pull_request" in record
        or not _issue_revision(record.get("updated_at"))
    ):
        return None
    url = f"https://github.com/{repository}/issues/{number}"
    if record.get("html_url") != url:
        return None
    body = record.get("body")
    if type(body) is not str or not body or len(body.encode("utf-8")) > _MAX_ISSUE_BODY_BYTES:
        return None
    revision = record["updated_at"]
    scan = scan_issue_metadata(
        body, source_locator=url, source_revision=revision,
        expected_revision=revision, retrieval_complete=True,
        pagination_complete=True, accessible=True,
    )
    metadata = project_issue_metadata(scan)
    if not metadata.present or metadata.manual_review or not _issue_metadata_keys_unique(scan):
        return None
    raw_files = metadata.raw.get("required_files")
    if not _issue_required_files(raw_files):
        return None
    return {
        "issue": number,
        "updated_at": revision,
        "body_sha256": sha256(body.encode("utf-8")).hexdigest(),
        "required_files": list(raw_files),
    }


def render_issue_scope(repository: str, projection: dict) -> list[str]:
    """Explain related issue scope separately from the actual selection reason."""
    scope = projection.get("issue_scope")
    if scope is None:
        return []
    number, required = scope["issue"], scope["required_files"]
    files = ", ".join(f"`{path}`" for path in required)
    lines = [
        f"**Linked issue scope (context, not a selection reason):** "
        f"[Issue #{number}](https://github.com/{repository}/issues/{number}) "
        f"lists these required files: {files}.",
    ]
    lines.append("This context does not establish whether a lesson applies to the change.")
    matched = dict.fromkeys(
        anchor["path"] for anchor in projection["anchors"]
        if anchor["path"] in required
    )
    if matched:
        lines.append(
            "**Issue-to-code overlap:** Verified changed-code evidence also touches "
            + ", ".join(f"`{path}`" for path in matched)
            + ". This does not mean the issue metadata caused CKR6 to select the lesson."
        )
    return lines


def _original_notion_link(rows: object) -> str | None:
    """Link only a canonical Notion page URL whose ID matches the selected row.

    The public card never includes the page's private title or guidance.
    Access to the source page still requires the viewer's Notion permission.
    """
    if type(rows) not in (list, tuple) or len(rows) != 1:
        return None
    row = rows[0]
    if (
        not isinstance(row, Mapping) or row.get("object") != "page"
        or row.get("archived", False) is not False
        or row.get("in_trash", False) is not False
    ):
        return None
    page_id, url = row.get("id"), row.get("url")
    if type(page_id) is not str or _NOTION_PAGE_ID.fullmatch(page_id) is None or type(url) is not str:
        return None
    match = _NOTION_PAGE_URL.fullmatch(url) or _NOTION_APP_PAGE_URL.fullmatch(url)
    if match is None or match.group(1).replace("-", "").lower() != page_id.replace("-", "").lower():
        return None
    # Retain the allowlisted historical card URL: Notion still redirects it.
    # No unverified provider URL or extra query fragment reaches the card.
    return f"https://www.notion.so/{page_id.replace('-', '').lower()}"


def _added_lines(patch: object) -> frozenset[int]:
    """Return only new-side '+' lines from a complete, bounded unified diff.

    No patch, deletions without added lines, truncated/malformed hunks or
    GitHub compare omissions never establish a modified definition.
    """
    if type(patch) is not str or not patch or len(patch) > 200_000:
        return frozenset()
    changed: set[int] = set()
    in_hunk = False
    new_line = old_seen = new_seen = old_count = new_count = 0
    for line in patch.replace("\r\n", "\n").removesuffix("\n").split("\n"):
        if line.startswith("@@"):
            if in_hunk and (old_seen != old_count or new_seen != new_count):
                return frozenset()
            m = _HUNK.fullmatch(line)
            if m is None:
                return frozenset()
            old_count = int(m.group(2) or "1")
            new_count = int(m.group(4) or "1")
            new_line = int(m.group(3))
            old_seen = new_seen = 0
            in_hunk = True
        elif not in_hunk:
            return frozenset()
        elif line.startswith("+"):
            changed.add(new_line)
            new_line += 1
            new_seen += 1
        elif line.startswith("-"):
            old_seen += 1
        elif line.startswith(" "):
            new_line += 1
            old_seen += 1
            new_seen += 1
        elif line == r"\ No newline at end of file":
            continue
        else:
            return frozenset()
        if old_seen > old_count or new_seen > new_count:
            return frozenset()
    if not in_hunk or old_seen != old_count or new_seen != new_count:
        return frozenset()
    return frozenset(changed)


def _is_path(value: object) -> bool:
    return (
        type(value) is str
        and _PUBLIC_PATH.fullmatch(value) is not None
        and not {"", ".", ".."}.intersection(value.split("/"))
    )


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value <= 999_999_999_999


def _valid_anchor(anchor: object) -> bool:
    return not (
        type(anchor) is not dict
        or anchor.keys() != {"lesson", "path", "kind", "name", "start", "end", "blob", "changed_line"}
        or type(anchor["lesson"]) is not str
        or _LESSON.fullmatch(anchor["lesson"]) is None
        or not _is_path(anchor["path"])
        or type(anchor["kind"]) is not str
        or anchor["kind"] not in _KINDS
        or type(anchor["name"]) is not str
        or _SYMBOL.fullmatch(anchor["name"]) is None
        or not _positive(anchor["start"])
        or not _positive(anchor["end"])
        or anchor["end"] < anchor["start"]
        or type(anchor["blob"]) is not str
        or _SHA.fullmatch(anchor["blob"]) is None
        or not _positive(anchor["changed_line"])
        or not anchor["start"] <= anchor["changed_line"] <= anchor["end"]
    )


_SOURCE_STATUS = frozenset({
    "verified", "url-unavailable", "reader-unavailable", "read-failed",
    "revision-mismatch", "digest-mismatch", "record-invalid",
    "lesson-not-eligible",
})



def _task_match_terms(hints) -> set[str]:
    return {term for hint in hints for term in _CONTEXT_TOKEN.findall(hint.casefold())}


def selection_match_provenance(request, item) -> dict:
    """Copy the original selection's bounded positive-case trace, never re-evaluate."""
    candidate = item.candidate
    public_terms = _task_match_terms(request.capability_keywords)
    cases, terms = [], set()
    for index, shared in sorted(item.applicability_trace):
        words = {term for term in shared if term in public_terms and _MATCH_TOKEN.fullmatch(term)}
        if 0 <= index < len(candidate.applicability_cases) and len(words) >= 2:
            cases.append({"case_index": index, "source_revision": candidate.source_revision})
            terms.update(words)
        if len(cases) == _MAX_MATCH_CASES:
            break
    return {"matched_cases": cases, "matched_terms": sorted(terms)[:_MAX_MATCH_TERMS]} if cases else {}


def _public_selection_match(request, record, case_count) -> dict | None:
    """Project the captured fields only against the verified source revision."""
    if not isinstance(record, Mapping):
        return None
    info = {
        "matched_cases": record.get("matched_cases"),
        "matched_terms": record.get("matched_terms"),
        "case_count": case_count,
    }
    if not _valid_match_fields(info, record):
        return None
    if not set(info["matched_terms"]) <= _task_match_terms(request.capability_keywords):
        return None
    return info


def _valid_match_fields(info: object, record: Mapping) -> bool:
    if type(info) is not dict or set(info) != {"matched_cases", "matched_terms", "case_count"}:
        return False
    cases, count, terms = info["matched_cases"], info["case_count"], info["matched_terms"]
    revision = record.get("source_revision")
    if (
        type(revision) is not str or not revision or len(revision) > 128
        or type(count) is not int or not 1 <= count <= _APPLICABILITY_MAX_CASES
        or type(cases) is not list or not 1 <= len(cases) <= _MAX_MATCH_CASES
        or type(terms) is not list or not 2 <= len(terms) <= _MAX_MATCH_TERMS
        or any(type(term) is not str or _MATCH_TOKEN.fullmatch(term) is None for term in terms)
        or terms != sorted(set(terms))
    ):
        return False
    indexes = []
    for case in cases:
        if (
            type(case) is not dict or set(case) != {"case_index", "source_revision"}
            or case["source_revision"] != revision
            or type(case["case_index"]) is not int
            or not 0 <= case["case_index"] < count
        ):
            return False
        indexes.append(case["case_index"])
    return indexes == sorted(set(indexes))


def _validate_match_basis(basis: object, payload: Mapping[str, object], readback: dict) -> None:
    """Validate the receipt fields and the signed source-side bounds."""
    selected = payload.get("selected_lessons")
    records = {
        row["lesson_id"]: row for row in selected
        if type(row) is dict and type(row.get("lesson_id")) is str
        and type(row.get("selection_reason_codes")) is list
        and "applicability-evidence-text-match" in row["selection_reason_codes"]
    } if type(selected) is list else {}
    if type(basis) is not dict or not 1 <= len(basis) <= _MAX_SOURCE_LESSONS:
        raise ValueError("CKR6 selection match evidence invalid")
    if any(
        lesson not in records or readback.get(lesson) != "verified"
        or not _valid_match_fields(item, records[lesson])
        for lesson, item in basis.items()
    ):
        raise ValueError("CKR6 selection match evidence invalid")


def _is_review_path(path: object) -> bool:
    return (
        type(path) is str and len(path) <= 240
        and _ISSUE_FILE.fullmatch(path) is not None
        and all(part not in {".", ".."} for part in path.split("/"))
    )


def _validate_review_targets(targets: object) -> None:
    if (
        type(targets) is not list or not 1 <= len(targets) <= _MAX_REVIEW_TARGETS
        or any(not _is_review_path(path) for path in targets)
        or targets != sorted(set(targets))
    ):
        raise ValueError("CKR6 review targets are invalid")


def _changed_review_targets(github, base: str, head: str, hints) -> list[str]:
    """Only complete exact-head comparisons yield advisory changed-file links."""
    wanted = {path for path in hints if _is_review_path(path)}
    if not wanted:
        return []
    try:
        comparison = github.read_base_comparison(base, head)
    except (RuntimeError, OSError):
        return []
    if (
        not isinstance(comparison, Mapping)
        or comparison.get("truncated", False) is not False
        or type(comparison.get("files")) is not list
        or len(comparison["files"]) >= 300
    ):
        return []
    changed, seen = set(), set()
    for file in comparison["files"]:
        if not isinstance(file, Mapping):
            return []
        name, status = file.get("filename"), file.get("status")
        if type(name) is not str or not name or name in seen or type(status) is not str:
            return []
        seen.add(name)
        if name in wanted and status in {"added", "modified", "renamed", "copied"}:
            changed.add(name)
    return sorted(changed)[:_MAX_REVIEW_TARGETS]


# The two canonical MANUAL_REVIEW reasons produced only when the parse found
# no GitHub-effective closing reference and no Non-closing directive
# (scripts/agent_os_issue_acceptance/parse_pr.py, bare-reference branch).
_INFORMATIONAL_ONLY_REASONS = (
    "Only non-authoritative issue references were detected:",
    "Unsupported or non-authoritative closing-looking issue references were detected:",
)


def _report_only_parent_context(
    pr_link, issue: int | None, body: object, title: object = "",
) -> int | None:
    """Non-closing references support display, never closure or gate authority.

    Both producers classify plain issue mentions as informational: the
    canonical parser reports them as non-authoritative and the gate's parent
    parser ignores them. The card may therefore display the gate's single
    line-anchored ``Part of`` parent (which also enforces the gate's
    ``closing_looking <= linked`` body rule) when the canonical parse found
    only informational references. Every GitHub-effective closing reference
    (title or body, including code, quotes, comments and other repositories,
    which the gate parser does not see) must name this same parent, so the
    card never shows a parent while GitHub would close a different issue.
    Run 49385929970 lost PR
    #4352's verified scope because every informational mention was treated
    as a competing parent (#4310).
    """
    from scripts.agent_os_issue_acceptance.parse_pr import (
        detect_github_effective_closing_references, report_only_issue_number,
    )
    from .ckr6_mutation_gate import _linked_issue_from_pr_body

    canonical = report_only_issue_number(pr_link)
    if canonical is not None:
        return canonical if canonical == issue else None
    if (type(body) is not str or type(title) is not str or not pr_link.reasons
            or not pr_link.reasons[0].startswith(_INFORMATIONAL_ONLY_REASONS)
            or any(ref.target != f"#{issue}"
                   for ref in detect_github_effective_closing_references(body, title))):
        return None
    try:
        # Raises for non-text, missing or ambiguous linkage; None stays denied.
        return issue if _linked_issue_from_pr_body(body) == issue else None
    except ValueError:
        return None


def source_projection_diagnostic(projection: object) -> str:
    """A finite status-only observation; never expose rows, URLs or lesson IDs.

    This is diagnostics, not evidence of Notion viewer access or a trusted
    result. Producer and postback must still seal and validate v5 evidence.
    """
    pr_keys = {"pr", "issue", "head", "base", "request", "anchors", "sources", "readback"}
    if type(projection) is not dict or not (
        set(projection) == {"issue", "request", "sources", "readback"}
        or pr_keys <= (set(projection) - {"matches"}) <= (
            pr_keys | {"issue_scope", "match_basis", "review_targets"}
        )
    ):
        return "source-diagnostic-unavailable"
    statuses = projection["readback"]
    if (
        type(statuses) is not dict
        or not 1 <= len(statuses) <= 20
        or any(
            type(lesson) is not str or _LESSON.fullmatch(lesson) is None
            or type(status) is not str or status not in _SOURCE_STATUS
            for lesson, status in statuses.items()
        )
    ):
        return "source-diagnostic-unavailable"
    return "source-readback:" + ",".join(sorted(set(statuses.values())))


def source_only_allowed(event, envelope) -> bool:
    """Only a genuine issue without an asserted PR/head admits this fallback."""
    from .ckr6_mutation_gate import _HEAD_REFERENCE_RE, _target_pr_numbers

    issue = event.get("issue") if isinstance(event, Mapping) else None
    task = getattr(envelope, "task_reference", None)
    return (
        isinstance(issue, Mapping)
        and type(issue.get("number")) is int
        and issue["number"] == getattr(envelope, "issue_number", None)
        and "pull_request" not in issue
        and getattr(envelope, "target_kind", None) == "issue"
        and type(task) is str
        and not _target_pr_numbers(task)
        and _HEAD_REFERENCE_RE.search(task) is None
    )


def _result_identity_hash(payload: Mapping[str, object]) -> str:
    from .ckr6_github_bridge import _canonical_result_json

    canonical = _canonical_result_json({
        k: v for k, v in payload.items() if k != "request_comment_id"
    })
    return sha256(canonical.encode("utf-8")).hexdigest()


def _source_message(projection: dict) -> bytes:
    from .ckr6_github_bridge import _canonical_result_json

    return _canonical_result_json({
        k: v for k, v in projection.items() if k != "producer_mac"
    }).encode("utf-8")


PUBLIC_GUIDANCE_FIELDS = ("what_to_do_next_time", "guardrail")


def public_guidance_approvals(value: str) -> frozenset[str]:
    """An approval binds the exact public text, selected lesson and revision."""
    parts = value.split() if len(value) <= 4096 else []
    return frozenset(parts) if all(re.fullmatch(r"[0-9a-f]{64}", p) for p in parts) else frozenset()


def _guidance_fields(value: object) -> bool:
    return (
        type(value) is dict and set(value) == set(PUBLIC_GUIDANCE_FIELDS)
        # The UTF-8 byte bound subsumes a character-count bound (bytes >= characters).
        and all(type(v) is str and bool(v.strip())
                and all(c.isprintable() or c == "\n" for c in v)
                and len(v.encode()) <= 512 for v in value.values())
    )


def _validate_public_guidance(value: dict, payload: Mapping[str, object]) -> None:
    fields_by_lesson = value["public_guidance"]
    if type(fields_by_lesson) is not dict or not 1 <= len(fields_by_lesson) <= _MAX_SOURCE_LESSONS:
        raise ValueError("CKR6 public guidance is invalid")
    try:
        selected = {s.lesson_id: s for s in selection_from_verified_result(payload)}
    except DeliveryRefused as exc:
        raise ValueError("CKR6 public guidance lacks selection provenance") from exc
    for lesson_id, fields in fields_by_lesson.items():
        item = selected.get(lesson_id)
        if (
            item is None or value["readback"].get(lesson_id) != "verified"
            or not _guidance_fields(fields)
            or guidance_digest(lesson_id, item.source_revision, **fields) != item.guidance_sha256
        ):
            raise ValueError("CKR6 public guidance does not match verified selection")


def public_guidance_is_approved(
    value: dict, payload: Mapping[str, object], approvals: frozenset[str],
) -> bool:
    if "public_guidance" not in value:
        return True
    return all(s.guidance_sha256 in approvals for s in selection_from_verified_result(payload)
               if s.lesson_id in value["public_guidance"])


def _notion_source_link(projection: dict, lesson_id: str) -> str | None:
    url = next((url for url in projection["sources"].get(lesson_id, ())
                if _PUBLIC_NOTION.fullmatch(url)), None)
    return f"[Lesson {lesson_id} · Notion]({url}) (access required)" if url else None


def render_public_verification(projection: dict, lesson_id: str, *, has_changed_line: bool) -> str:
    source = _notion_source_link(projection, lesson_id)
    original = f"Original lesson source verified: {source}." if source else "Original lesson source not verified."
    changed = "Changed-code link verified." if has_changed_line else "Changed-code link not verified."
    return f"**Verified so far:** {original} {changed} Independent QA not verified."


def render_public_guidance(projection: dict, lesson_id: str) -> list[str]:
    fields = projection.get("public_guidance", {}).get(lesson_id)
    if fields is None:
        return []

    def literal(text: str) -> str:
        # Preserve visible text without activating Markdown, HTML or mentions.
        return "".join(c if c.isalnum() or c == " " else f"&#{ord(c)};" for c in text)

    return [
        f"**What to check:** {literal(fields['what_to_do_next_time'])}", "",
        f"**Guardrail:** {literal(fields['guardrail'])}", "",
    ]


def seal_source_projection(projection: dict, payload: Mapping[str, object], token: str) -> dict:
    """Bind the protected producer's selected-row observations to one result.

    A token MAC is a same-job handoff check, not proof of Notion viewer access
    or a substitute for a trusted GitHub producer and workflow.
    """
    if type(token) is not str or not token:
        raise ValueError("CKR6 source evidence signer is unavailable")
    source_keys = {"issue", "request", "sources", "readback"}
    pr_keys = {"pr", "issue", "head", "base", "request", "anchors", "sources", "readback"}
    if type(projection) is not dict or not (
        
        (set(projection) - {"public_guidance"}) == source_keys
        or pr_keys <= (set(projection) - {"matches", "public_guidance"}) <= (
            pr_keys | {"issue_scope", "match_basis", "review_targets"}
        )
    ):
        raise ValueError("CKR6 source evidence cannot be sealed")
    # Reject non-JSON and mixed-type match evidence before signing/serialization.
    # Otherwise an untrusted bytes/object token escapes as TypeError from json.dumps.
    if "match_basis" in projection:
        _validate_match_basis(projection["match_basis"], payload, projection["readback"])
    if "review_targets" in projection:
        _validate_review_targets(projection["review_targets"])
    value = {**projection, "result_sha256": _result_identity_hash(payload)}
    value["producer_mac"] = hmac.new(
        token.encode(), _source_message(value), sha256,
    ).hexdigest()
    validate_projection(value, payload)
    return value


def verify_source_projection(
    projection: dict, payload: Mapping[str, object], token: str,
) -> bool:
    """Verify same-job origin and exact machine-result byte identity."""
    if type(token) is not str or not token:
        return False
    try:
        validate_projection(projection, payload)
    except (TypeError, ValueError, KeyError):
        return False
    expected = hmac.new(
        token.encode(), _source_message(projection), sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, projection["producer_mac"])


def _validate_source_only(
    value: dict, payload: Mapping[str, object], *, expected_issue: int | None = None,
) -> dict:
    selected = payload.get("selected_lesson_ids")
    rows = payload.get("selected_lessons")
    statuses = value["readback"]
    sources = value["sources"]
    if (
        payload.get("operation") not in ("issue-start", "failed-repair")
        or payload.get("status") != "sufficient"
        or not isinstance(selected, list) or not 1 <= len(selected) <= 20
        or any(type(lesson) is not str or _LESSON.fullmatch(lesson) is None for lesson in selected)
        or len(set(selected)) != len(selected)
        or not isinstance(rows, list)
        or tuple(x.get("lesson_id") if type(x) is dict else None for x in rows) != tuple(selected)
        or type(statuses) is not dict or set(statuses) != set(selected)
        or type(sources) is not dict or len(sources) > _MAX_SOURCE_LESSONS
        or not set(sources).issubset(set(selected))
        or not _positive(value["issue"])
        or value["issue"] != (payload.get("issue_number") if expected_issue is None else expected_issue)
        or not _positive(value["request"])
        or value["request"] != payload.get("request_comment_id")
        or type(value["result_sha256"]) is not str
        or re.fullmatch(r"[0-9a-f]{64}", value["result_sha256"]) is None
        or value["result_sha256"] != _result_identity_hash(payload)
        or type(value["producer_mac"]) is not str
        or re.fullmatch(r"[0-9a-f]{64}", value["producer_mac"]) is None
    ):
        raise ValueError("CKR6 source-only evidence is invalid")
    # Keys already equal the bounded, regex-validated selected ID set above.
    # Rechecking lesson IDs here adds no defense after exact set equality.
    for lesson, status in statuses.items():
        if type(status) is not str or status not in _SOURCE_STATUS:
            raise ValueError("CKR6 source-only readback status is invalid")
        urls = sources.get(lesson, [])
        if (
            type(urls) is not list or len(urls) > 3
            or any(type(url) is not str for url in urls)
            or len(urls) != len(set(urls))
            or any(
                _PUBLIC_NOTION.fullmatch(url) is None
                and _PUBLIC_SOURCE.fullmatch(url) is None
                for url in urls
            )
        ):
            raise ValueError("CKR6 source-only link is invalid")
        notion_count = sum(bool(_PUBLIC_NOTION.fullmatch(url)) for url in urls)
        if (status == "verified" and notion_count != 1) or (status != "verified" and notion_count):
            raise ValueError("CKR6 source-only verification contradicts its links")
    return value


def public_selection_matches(
    request, evaluated: Mapping[str, tuple[tuple[str, ...], ...]], payload: Mapping[str, object],
) -> dict[str, list[str]]:
    """Project only safe terms the original selection matched in public hints."""
    public_terms = _PUBLIC_MATCH_TERMS.intersection(
        token for hint in request.capability_keywords for token in _applicability_tokens(hint)
    )
    matches = {}
    for row in payload.get("selected_lessons", ()):
        if _APPLICABILITY_REASON not in row["selection_reason_codes"]:
            continue
        lesson = row["lesson_id"]
        # A pair must come from one original case/hint match, not two
        # independently insufficient fragments after public filtering.
        strongest = max(
            (sorted(public_terms.intersection(case)) for case in evaluated.get(lesson, ())),
            key=lambda terms: (len(terms), terms),
            default=[],
        )
        terms = strongest[:_MAX_V7_MATCH_TERMS]
        if len(terms) >= 2:
            matches[lesson] = terms
    return matches


def _validate_selection_matches(value: dict, payload: Mapping[str, object]) -> None:
    matches = value["matches"]
    eligible = {
        row["lesson_id"] for row in payload["selected_lessons"]
        if isinstance(row.get("selection_reason_codes"), list)
        and _APPLICABILITY_REASON in row["selection_reason_codes"]
    }
    if type(matches) is not dict or not set(matches).issubset(eligible):
        raise ValueError("CKR6 match evidence lacks a selected applicability reason")
    for terms in matches.values():
        if (type(terms) is not list or not 2 <= len(terms) <= _MAX_V7_MATCH_TERMS
                or any(type(term) is not str or term not in _PUBLIC_MATCH_TERMS for term in terms)
                or sorted(set(terms)) != terms):
            raise ValueError("CKR6 match evidence terms are invalid")


def validate_projection(value: object, payload: Mapping[str, object]) -> dict:
    """Require the finite public schema before encoding or displaying it."""
    if type(value) is dict and "public_guidance" in value:
        validate_projection({key: item for key, item in value.items() if key != "public_guidance"}, payload)
        if "readback" not in value:
            raise ValueError("CKR6 public guidance requires verified readback")
        _validate_public_guidance(value, payload)
        return value
    # v5 source-only and v6 exact-PR + source evidence are separately
    # authenticated; historical v4 PR bytes and keys remain unchanged.
    proof = {"readback", "result_sha256", "producer_mac"}
    pr_keys = {"pr", "issue", "head", "base", "request", "anchors", "sources"}
    if type(value) is dict and set(value) == {
        "issue", "request", "sources", "readback", "result_sha256", "producer_mac",
    }:
        return _validate_source_only(value, payload)
    if type(value) is dict and (
        (pr_keys | proof) <= set(value)
        and set(value) <= (pr_keys | proof | {"issue_scope", "match_basis", "review_targets", "matches"})
    ):
        # Both contracts must pass independently. The PR scope is bound to
        # the exact head and issue by the v4 validator; the v5 source contract
        # binds every selected lesson to one status and a signed result.
        legacy = {key: item for key, item in value.items()
                  if key not in proof and key not in {"match_basis", "review_targets", "matches"}}
        validate_projection(legacy, payload)
        source = {key: value[key] for key in (
            "issue", "request", "sources", "readback", "result_sha256", "producer_mac"
        )}
        _validate_source_only(source, payload, expected_issue=value["issue"])
        if "match_basis" in value:
            # _validate_source_only above already requires status == "sufficient".
            _validate_match_basis(value["match_basis"], payload, value["readback"])
        if "review_targets" in value:
            _validate_review_targets(value["review_targets"])
        if "matches" in value:
            _validate_selection_matches(value, payload)
        return value
    if (
        type(value) is not dict
        or set(value) not in (
            {"pr", "issue", "head", "base", "request", "anchors", "sources"},
            {"pr", "issue", "head", "base", "request", "anchors", "sources", "issue_scope"},
        )
        or any(not _positive(value[key]) for key in ("pr", "issue", "request"))
        or value["request"] != payload.get("request_comment_id")
        or payload.get("issue_number") not in (value["pr"], value["issue"])
        or any(type(value[key]) is not str or _SHA.fullmatch(value[key]) is None for key in ("head", "base"))
        or type(value["anchors"]) is not list
        or len(value["anchors"]) > _MAX_ANCHORS
        or type(value["sources"]) is not dict
        or len(value["sources"]) > _MAX_SOURCE_LESSONS
    ):
        raise ValueError("CKR6 card evidence is invalid")
    selected = payload.get("selected_lesson_ids")
    if type(selected) is not list:
        raise ValueError("CKR6 card selection is invalid")
    for lesson, sources in value["sources"].items():
        if (
            type(lesson) is not str
            or _LESSON.fullmatch(lesson) is None
            or lesson not in selected
            or type(sources) is not list
            or not 1 <= len(sources) <= 3
            or any(type(url) is not str or (_PUBLIC_SOURCE.fullmatch(url) is None and _PUBLIC_NOTION.fullmatch(url) is None) for url in sources)
            or len(set(sources)) != len(sources)
        ):
            raise ValueError("CKR6 card lesson source is invalid")
    seen = set()
    for anchor in value["anchors"]:
        if not _valid_anchor(anchor) or anchor["lesson"] not in selected:
            raise ValueError("CKR6 card anchor is invalid")
        key = tuple(sorted(anchor.items()))
        if key in seen:
            raise ValueError("CKR6 card anchor is duplicated")
        seen.add(key)
    if "issue_scope" in value:
        scope = value["issue_scope"]
        paths = scope.get("required_files") if type(scope) is dict else None
        if (
            type(scope) is not dict
            or set(scope) != {"issue", "updated_at", "body_sha256", "required_files"}
            or type(scope["issue"]) is not int or scope["issue"] != value["issue"]
            or not _issue_revision(scope["updated_at"])
            or type(scope["body_sha256"]) is not str
            or re.fullmatch(r"[0-9a-f]{64}", scope["body_sha256"]) is None
            or not _issue_required_files(paths)
        ):
            raise ValueError("CKR6 issue scope evidence is invalid")
    if (value["anchors"] or value["sources"]) and payload.get("status") != "sufficient":
        raise ValueError("CKR6 card anchors require a selection")
    return value


def render_locations(repository: str, projection: dict, lesson_ids: list[str]) -> list[str]:
    """Show original sources and changed code, never claim the lesson was used."""
    base = f"https://github.com/{repository}"
    issue = projection["issue"]
    issue_url = f"{base}/issues/{issue}"
    if "pr" not in projection:
        lines = ["**Lesson sources:** Verified links are shown only where the selected-row check succeeded. "
                 "No PR/head or changed-code match was verified by this projection."]
        rendered = {issue_url}
        lines.append(f"[Issue #{issue}]({issue_url})")
    else:
        head = projection["head"]
        pr = projection["pr"]
        lines = [f"**Current change:** [PR #{pr}]({base}/pull/{pr}) · [Commit `{head[:12]}`]({base}/commit/{head})"]
        if "issue_scope" not in projection:
            lines.append(f"[Issue #{issue}]({issue_url})")
        rendered = {f"{base}/pull/{pr}", issue_url}
    for lesson in lesson_ids:
        sources = projection["sources"].get(lesson, [])
        notion = [url for url in sources if _PUBLIC_NOTION.fullmatch(url)]
        github = [url for url in sources if url not in rendered and _PUBLIC_SOURCE.fullmatch(url)]
        rendered.update(github)
        if notion:
            # The approved guidance section already links this particular lesson.
            if lesson not in projection.get("public_guidance", {}):
                lines.append(f"- `{lesson}` · [Lesson {lesson} · Notion]({notion[0]}) (access required).")
        else:
            status = projection.get("readback", {}).get(lesson)
            descriptions = {
                "url-unavailable": "The original Notion URL was not verified.",
                "reader-unavailable": "The trusted selected-row reader was unavailable.",
                "read-failed": "The selected-row read failed or was incomplete.",
                "revision-mismatch": "The lesson revision changed since selection.",
                "digest-mismatch": "The selected lesson guidance digest changed.",
                "record-invalid": "The selected lesson record was missing or invalid.",
                "lesson-not-eligible": "The selected lesson is no longer eligible.",
            }
            lines.append(f"- `{lesson}` · {descriptions.get(status, 'Original lesson link was not verified.')}")
        if github:
            links = []
            for url in github:
                kind, number = url.rsplit("/")[-2:]
                label = "Issue" if kind == "issues" else "PR"
                links.append(f"[{label} #{number}]({url})")
            lines.append(f"- `{lesson}` · Related GitHub records: {', '.join(links)}.")
        matches = [anchor for anchor in projection.get("anchors", ()) if anchor["lesson"] == lesson]
        for anchor in matches:
            path, start, end = anchor["path"], anchor["start"], anchor["end"]
            line = anchor["changed_line"]
            link = f"{base}/blob/{head}/{quote(path)}#L{start}-L{end}"
            changed_link = f"{base}/blob/{head}/{quote(path)}#L{line}"
            kind = _KINDS[anchor["kind"]].lower()
            lines.append(
                f"- `{lesson}` · **Possible code match:** The PR changes"
                f" [Code line {line}]({changed_link}) inside the {kind} `{anchor['name']}`"
                f" ([Code definition · {start}–{end}]({link}))."
                " That matches a reviewed code-structure condition."
                " **Review:** Compare this change with the lesson's guidance."
            )
    if "pr" in projection and projection.get("review_targets"):
        lines.append("**Exact-head changed-file review targets (not proven lesson matches):**")
        for path in projection["review_targets"]:
            lines.append(f"- [{path}]({base}/blob/{projection['head']}/{quote(path)})")
    return lines


def build_issue_scope_projection(event, envelope, github) -> dict | None:
    """Read a verified current PR, linked issue, and optional public scope."""
    from .ckr6_mutation_gate import _HEAD_REFERENCE_RE, _pr_parent_issue, _target_pr_numbers
    from scripts.agent_os_issue_acceptance.parse_pr import parse_linked_issue_result
    from .ckr6_production.github_transport import bind_live_pull_request

    prs = _target_pr_numbers(envelope.task_reference)
    heads = {match[0].lower() for match in _HEAD_REFERENCE_RE.finditer(envelope.task_reference)}
    if len(prs) != 1 or len(heads) != 1:
        return None
    pr, head = next(iter(prs)), next(iter(heads))
    pr_thread = "pull_request" in event["issue"]
    if pr_thread and envelope.issue_number != pr:
        return None

    pull = github.read_pull(pr)
    # Keep the gate's parent claim and the canonical PR parser independent.
    issue = _pr_parent_issue(pull, pr)
    pr_link = parse_linked_issue_result(pull.get("body") or "", pull.get("title") or "")
    if (issue is None or _report_only_parent_context(
                pr_link, issue, pull.get("body"), pull.get("title") or "") != issue
            or (not pr_thread and envelope.issue_number != issue)):
        return None
    # The existing transport verifies repository, refs, issue and exact SHA.
    binding = bind_live_pull_request(
        pull, repository=envelope.repository, pr_number=pr, head_sha=head, issue_number=issue,
    )
    linked_issue = github.read_issue(issue)
    if linked_issue.get("number") != issue or "pull_request" in linked_issue:
        return None
    subject = {
        "pr": pr, "issue": issue, "head": head, "base": binding.base_sha,
        "request": event["comment"]["id"], "anchors": [], "sources": {},
    }
    scope = _verified_issue_scope(envelope.repository, issue, linked_issue)
    if scope is not None:
        subject["issue_scope"] = scope
    return subject


def _changed_definitions(github, repository, projection, base_sha, paths):
    from importlib.metadata import version

    from scripts.agent_os_ast_grep_advisory import (
        ENGINE_PACKAGE, ENGINE_VERSION, MAX_BYTES, SCHEMA, inspect_python,
    )

    try:
        if version(ENGINE_PACKAGE) != ENGINE_VERSION:
            return (), {}
        from ast_grep_py import SgRoot
    except ImportError:
        return (), {}
    head = projection["head"]
    comparison = github.read_base_comparison(base_sha, head)
    if not isinstance(comparison, Mapping) or comparison.get("truncated", False) is not False:
        return (), {}
    files = comparison.get("files")
    # GitHub caps the first-page file list at 300 with no completeness receipt.
    if type(files) is not list or len(files) >= 300:
        return (), {}
    reports = []
    changed_by_path = {}
    seen = set()
    for file in files:
        if not isinstance(file, Mapping):
            return (), {}
        path = file.get("filename")
        if not _is_path(path) or path not in paths or file.get("status") not in {"added", "modified", "renamed", "copied"}:
            continue
        if path in seen:
            return (), {}
        seen.add(path)
        touched = _added_lines(file.get("patch"))
        if not touched:
            continue
        blob = file.get("sha")
        if type(blob) is not str or _SHA.fullmatch(blob) is None or blob not in paths[path]:
            continue
        entry = github.read_json(f"/repos/{repository}/contents/{quote(path, safe='/')}", {"ref": head})
        if (
            not isinstance(entry, Mapping)
            or entry.get("type") != "file"
            or entry.get("path") != path
            or entry.get("sha") != blob
            or entry.get("encoding") != "base64"
            or type(entry.get("content")) is not str
            or entry.get("target") is not None
        ):
            continue
        try:
            source = base64.b64decode(entry["content"].replace("\n", ""), validate=True)
            if len(source) > MAX_BYTES:
                continue
            git_blob = sha1(f"blob {len(source)}\0".encode("ascii") + source, usedforsecurity=False).hexdigest()
            if git_blob != blob:
                continue
            reports.append(inspect_python(
                source.decode("utf-8"), path=path, blob=blob, root_factory=SgRoot,
                allowed_roots=(path.rsplit("/", 1)[0],) if "/" in path else (),
            ))
            changed_by_path[path] = touched
        except (ValueError, binascii.Error, RuntimeError):
            continue
        if len(reports) == _MAX_ANCHORS:
            break
    return structural_findings_from_report({
        "schema": SCHEMA, "status": "observed", "operation": "definitions",
        "advisory_only": True, "merge_authority": False, "ckr_integration": False,
        "engine": {"name": ENGINE_PACKAGE, "version": ENGINE_VERSION},
        "head_sha": head, "files": reports,
    }), changed_by_path


def build_projection(
    event, envelope, request, result, github, reader, *, combined_sources=False, selection_matches=None,
    approved_public_guidance=frozenset(),
):
    """Read selected sources through CKR11; add code evidence only when verified.

    The opt-in v6 PR projection binds verified source status to an exact PR
    and head without changing canonical selection or the historical v4 path.
    """
    subject = build_issue_scope_projection(event, envelope, github)
    if result.get("status") != "sufficient":
        return subject
    # Only a request with no PR/head claim may use source-only evidence.
    # A claimed PR that cannot be verified is not permission to bypass the
    # existing exact-head provenance boundary.
    if subject is None and not source_only_allowed(event, envelope):
        return None
    projection = subject if subject is not None else {
        "issue": envelope.issue_number,
        "request": event["comment"]["id"],
        "sources": {},
        "readback": {item.lesson_id: "reader-unavailable"
                     for item in selection_from_verified_result(result)},
    }
    if subject is not None and combined_sources:
        projection["readback"] = {
            item.lesson_id: "reader-unavailable"
            for item in selection_from_verified_result(result)
        }
        targets = _changed_review_targets(
            github, projection["base"], projection["head"],
            getattr(request, "target_path_hints", ()),
        )
        if targets:
            projection["review_targets"] = targets
    if reader is None:
        return projection

    selection = selection_from_verified_result(result)
    fetch = bind_selected_lesson_row_reader(reader)
    lessons = {}
    for item in selection:
        try:
            rows = fetch(item.lesson_id)
            # Exact selection identity, source revision and guidance digest.
            resolved_rows = resolve_guidance((item,), lambda _: rows)
            lesson = validate_selected_lesson_rows(item.lesson_id, rows)
        except (DeliveryRefused, LessonReadUnavailableError) as exc:
            if subject is not None and not combined_sources:
                # Historical v4 refuses instead of making a source claim.
                raise
            reason = str(exc)
            projection["readback"][item.lesson_id] = {
                "stale-lesson-revision": "revision-mismatch",
                "guidance-digest-mismatch": "digest-mismatch",
                "lesson-not-eligible": "lesson-not-eligible",
                "unverifiable-lesson-source": "lesson-not-eligible",
                "guidance-missing": "record-invalid",
                "selected-lesson-nonunique": "record-invalid",
                "conflicting-lesson-records": "record-invalid",
            }.get(reason, "read-failed")
            continue
        if lesson is None:
            if "readback" in projection:
                projection["readback"][item.lesson_id] = "record-invalid"
            continue
        lessons[item.lesson_id] = lesson
        original = _original_notion_link(rows)
        # A source-only v5 card may display at most four source-bearing
        # lessons. Never claim a fifth link is verified when its source
        # cannot be included: that would contradict the sealed schema and
        # drop the entire advisory card at postback.
        source_slot_available = len(projection["sources"]) < _MAX_SOURCE_LESSONS
        if "readback" in projection:
            projection["readback"][item.lesson_id] = (
                "verified" if original and source_slot_available else "url-unavailable"
            )
        sources = ([original] if original else []) + list(dict.fromkeys(
            url for url in lesson.canonical_github_refs if _PUBLIC_SOURCE.fullmatch(url)
        ))[:2]
        if sources and source_slot_available:
            projection["sources"][item.lesson_id] = sources
        if (approved_public_guidance and original and source_slot_available
                and "readback" in projection
                and item.guidance_sha256 in approved_public_guidance
                and type(resolved_rows) is tuple and len(resolved_rows) == 1):
            fields = {key: getattr(resolved_rows[0], key) for key in PUBLIC_GUIDANCE_FIELDS}
            if _guidance_fields(fields):
                projection.setdefault("public_guidance", {})[item.lesson_id] = fields
        if subject is not None and combined_sources and original and source_slot_available and selection_matches:
            record = next((
                row for row in result["selected_lessons"]
                if type(row) is dict and row.get("lesson_id") == item.lesson_id
                and type(row.get("selection_reason_codes")) is list
                and "applicability-evidence-text-match" in row["selection_reason_codes"]
            ), None)
            if record is None:
                continue
            captured = selection_matches.get(item.lesson_id)
            if not isinstance(captured, Mapping):
                continue
            basis = _public_selection_match(
                request, {**captured, "source_revision": record.get("source_revision")},
                len(lesson.applicability_cases),
            )
            if basis is not None:
                projection.setdefault("match_basis", {})[item.lesson_id] = basis

    # A source-only projection cannot claim code overlap or PR currentness.
    if subject is None:
        return projection

    paths = {}
    candidates = [_as_selection_candidate(lesson) for lesson in lessons.values()]
    for candidate in candidates:
        for case in candidate.applicability_cases:
            parsed = _parse_definition_case(case)
            if parsed is not None and _is_path(parsed[0]):
                paths.setdefault(parsed[0], set()).add(parsed[-1])
    if not paths:
        return projection

    findings, touched = _changed_definitions(
        github, envelope.repository, projection, projection["base"], paths
    )
    # Structural anchor checks are separate from selection explanation.
    observed = replace(request, structural_findings=findings)
    for candidate in candidates:
        evaluation = evaluate_applicability(observed, candidate)
        if not evaluation.matched:
            continue
        cases = [_parse_definition_case(candidate.applicability_cases[index])
                 for index in evaluation.satisfied]
        for finding in findings:
            one = replace(request, structural_findings=(finding,))
            if not any(case is not None and _definition_case_satisfied(case, one) for case in cases):
                continue
            changed_lines = sorted(
                line for line in touched.get(finding.source_path, ())
                if finding.line_start <= line <= finding.line_end
            )
            if not changed_lines:
                continue
            projection["anchors"].append({
                "lesson": candidate.knowledge_id, "path": finding.source_path,
                "kind": finding.kind, "name": finding.name, "start": finding.line_start,
                "end": finding.line_end, "blob": finding.blob_sha1,
                "changed_line": changed_lines[0],
            })
            if len(projection["anchors"]) == _MAX_ANCHORS:
                return projection
    return projection



# GitHub Actions metadata is technical CI, not a guidance or QA attestation.
# Only the authenticated postback calls this after checking the exact PR/head.
_CI_WORKFLOWS = (
    ("agent-os-validation.yml", "Agent OS validation"),
    ("agent-os-ckr6-mutation-gate.yml", "CKR6 mutation gate"),
)
_CI_JOB_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _./():+-]{0,95}")
_CI_CONCLUSIONS = frozenset({
    "success", "failure", "cancelled", "skipped", "neutral",
    "timed_out", "action_required", "startup_failure", "stale",
})
_CI_STATUSES = frozenset({"queued", "in_progress", "waiting", "pending", "requested", "completed"})
_CI_FAILURES = frozenset({"failure", "cancelled", "timed_out", "action_required", "startup_failure"})


def observe_exact_head_technical_ci(github, repository: str, pr: int, head: str) -> dict:
    """Read allowlisted GitHub workflow and job results, never infer lesson QA.

    Exact PR/head, source repository and run attempt are rechecked against live
    GitHub metadata. A failed/malformed/unavailable read cannot count as green.
    """
    if (repository != "Blummer92/agent-os" or type(pr) is not int or pr < 1
            or type(head) is not str or _SHA.fullmatch(head) is None):
        raise ValueError("CKR6 CI identity invalid")
    observed = []
    for filename, label in _CI_WORKFLOWS:
        path = ".github/workflows/" + filename
        try:
            listing = github.list_workflow_runs(
                filename, {"head_sha": head, "event": "pull_request", "per_page": "10"},
            )
            candidates = [
                run for run in listing["workflow_runs"]
                if type(run) is dict and type(run.get("id")) is int
                and run["id"] > 0 and run.get("path") == path
                and run.get("head_sha") == head and run.get("event") == "pull_request"
            ]
            if not candidates:
                continue
            newest = max(candidates, key=lambda run: run["id"])
            run = github.read_workflow_run(str(newest["id"]))
            pulls = run.get("pull_requests")
            if not (
                type(run) is dict and type(run.get("id")) is int
                and run["id"] == newest["id"]
                and run.get("path") == path and run.get("head_sha") == head
                and run.get("event") == "pull_request"
                and run.get("id") == newest["id"]
                and run.get("workflow_id") == newest.get("workflow_id")
                and type(run.get("repository")) is dict
                and run["repository"].get("full_name") == repository
                and type(run.get("run_attempt")) is int and run["run_attempt"] > 0
                and run.get("status") in _CI_STATUSES
                and ((run["status"] == "completed" and run.get("conclusion") in _CI_CONCLUSIONS)
                     or (run["status"] != "completed" and run.get("conclusion") is None))
                and type(pulls) is list
                and any(
                    type(item) is dict and type(item.get("number")) is int
                    and item["number"] == pr
                    and type(item.get("head")) is dict and item["head"].get("sha") == head
                    for item in pulls
                )
            ):
                continue
            if type(listing.get("workflow_runs")) is not list or len(listing["workflow_runs"]) > 10:
                continue
            jobs = github.list_run_jobs(str(run["id"]))
            if type(jobs) is not list or not 1 <= len(jobs) <= 100:
                continue
            if any(
                type(job) is not dict or type(job.get("id")) is not int or job["id"] < 1
                or type(job.get("run_id")) is not int or job["run_id"] != run["id"]
                or type(job.get("run_attempt")) is not int
                or job["run_attempt"] != run["run_attempt"]
                or job.get("head_sha") != head
                or job.get("status") not in _CI_STATUSES
                or (job.get("conclusion") not in _CI_CONCLUSIONS
                    if job.get("status") == "completed"
                    else job.get("conclusion") is not None)
                or type(job.get("name")) is not str
                # A skipped job can keep its unexpanded ${{ }} expression as its
                # name. Only failed jobs are ever displayed by name.
                or (job.get("conclusion") != "skipped"
                    and _CI_JOB_NAME.fullmatch(job["name"]) is None)
                for job in jobs
            ):
                continue
            observed.append({
                "workflow": label, "run_id": run["id"], "attempt": run["run_attempt"],
                "status": run["status"], "conclusion": run.get("conclusion"),
                "job_count": len(jobs),
                "skipped_jobs": sum(job["conclusion"] == "skipped" for job in jobs),
                "problems": [
                    {"id": job["id"], "name": job["name"], "conclusion": job["conclusion"]}
                    for job in jobs if job["conclusion"] in _CI_FAILURES
                ][:3],
            })
        except (KeyError, TypeError, ValueError, RuntimeError, AttributeError):
            continue
    return {"head": head, "pr": pr, "runs": observed}


def github_reader(repository: str, token: str):
    from .ckr6_production.github_transport import GitHubRestTransport
    from .ckr6_production.http import UrllibHttpClient

    return GitHubRestTransport(
        UrllibHttpClient(timeout=12, max_response_bytes=2 * 1024 * 1024),
        repository=repository, token_source=lambda: token,
    )


def projection_is_current(event, envelope, projection, github) -> bool:
    # Source-only evidence has no PR/head claim to revalidate. Its request
    # identity is checked again after parsing the trusted owner-authored event;
    # the links themselves are selection-time observations, not live proof.
    if type(projection) is dict and "readback" in projection and "pr" not in projection:
        return (source_only_allowed(event, envelope)
                and projection.get("issue") == envelope.issue_number
                and projection.get("request") == event["comment"]["id"])
    # Re-check the exact head and the complete GitHub blob/compare proof just
    # before posting. The ephemeral presentation file is never an authority.
    if type(projection) is not dict or type(projection.get("anchors")) is not list:
        return False
    anchors = projection["anchors"]
    if len(anchors) > _MAX_ANCHORS or not all(_valid_anchor(anchor) for anchor in anchors):
        return False
    subject = build_issue_scope_projection(event, envelope, github)
    if subject is None or not all(
        subject[key] == projection.get(key) for key in ("pr", "issue", "head", "base", "request")
    ):
        return False
    if projection.get("issue_scope") != subject.get("issue_scope"):
        return False
    if "review_targets" in projection:
        # An explicitly claimed review-target field is not an optional hint:
        # fail closed on missing/empty evidence instead of treating it as absent.
        targets = projection["review_targets"]
        try:
            # Reuse the same validator used before sealing: nonempty list,
            # valid paths and exact uniqueness are all checked here.
            _validate_review_targets(targets)
            owner_hints = envelope.target_path_hints
        except (AttributeError, ValueError):
            return False
        if type(owner_hints) not in (tuple, list) or any(type(path) is not str for path in owner_hints):
            return False
        if not set(targets).issubset(owner_hints):
            return False
        if _changed_review_targets(github, subject["base"], subject["head"], targets) != targets:
            return False
    # Postback has no private lesson access: recheck task ownership of the
    # signed public terms against the original owner-authored request.
    if "match_basis" in projection:
        public_terms = _task_match_terms(envelope.capability_keywords)
        for info in projection["match_basis"].values():
            if (type(info) is not dict or type(info.get("matched_terms")) is not list
                    or not all(type(term) is str and term in public_terms for term in info["matched_terms"])):
                return False
    # Source links are observed at selection time, not proof of freshness.
    # Postback intentionally has no separate lesson credential or read route.
    if not anchors:
        return True
    paths = {}
    for anchor in anchors:
        paths.setdefault(anchor["path"], set()).add(anchor["blob"])
    findings, touched = _changed_definitions(github, envelope.repository, subject, subject["base"], paths)
    observed = {
        (finding.source_path, finding.kind, finding.name, finding.line_start,
         finding.line_end, finding.blob_sha1)
        for finding in findings
    }
    return all(
        (anchor["path"], anchor["kind"], anchor["name"], anchor["start"],
         anchor["end"], anchor["blob"]) in observed
        and anchor["changed_line"] in touched.get(anchor["path"], ())
        and anchor["start"] <= anchor["changed_line"] <= anchor["end"]
        for anchor in anchors
    )
