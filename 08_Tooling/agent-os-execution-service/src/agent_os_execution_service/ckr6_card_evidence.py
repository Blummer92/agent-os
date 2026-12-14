"""Public, advisory code anchors for the CKR6 presentation path."""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha1, sha256
from urllib.parse import quote

from agent_memory_context_manager.coding_knowledge_selection import (
    _definition_case_satisfied,
    _parse_definition_case,
    evaluate_applicability,
)
from agent_memory_context_manager.lesson_preflight import _as_selection_candidate
from agent_memory_context_manager.structural_context import structural_findings_from_report

from .ckr_guidance_delivery import DeliveryRefused, resolve_guidance, selection_from_verified_result
from .lesson_reader_composition import (
    LessonReadUnavailableError, bind_selected_lesson_row_reader, validate_selected_lesson_rows,
)

_MAX_ANCHORS = 4
_MAX_SOURCE_LESSONS = 4
_MAX_REVIEW_TARGETS = 6
EXTENDED_PROJECTION_FIELDS = frozenset({"source_status", "match_basis", "review_targets"})
_PUBLIC_TOKEN = re.compile(r"[a-z0-9_-]{3,40}")
_SOURCE_STATUS = frozenset({"verified", "row-unavailable", "row-nonunique", "page-id-unavailable", "url-unavailable", "url-shape-unsupported", "url-id-mismatch", "selection-row-unverified"})
_PUBLIC_PATH = re.compile(r"[A-Za-z0-9_./-]{1,240}\.py")
_SHA = re.compile(r"[0-9a-f]{40}")
_LESSON = re.compile(r"LL-[1-9][0-9]{0,9}")
_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_KINDS = {"function_definition": "Function", "class_definition": "Class"}
_PUBLIC_SOURCE = re.compile(r"https://github\.com/Blummer92/agent-os/(?:issues|pull)/[1-9][0-9]{0,9}")
_PUBLIC_NOTION = re.compile(r"https://www\.notion\.so/[0-9a-f]{32}")
_NOTION_PAGE_URL = re.compile(
    r"https://(?:www\.)?notion\.(?:so|com)/(?:[A-Za-z0-9_-]{1,100}/)?"
    r"(?:[A-Za-z0-9_-]{1,100}-)?([0-9a-fA-F]{32})(?:\?pvs=[1-9][0-9]?)?"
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


def _original_notion_link_status(rows: object) -> tuple[str | None, str]:
    """Explain link abstention with a bounded, content-free reason code."""
    if type(rows) not in (list, tuple) or not rows:
        return None, "row-unavailable"
    if len(rows) != 1 or not isinstance(rows[0], Mapping) or rows[0].get("object") != "page":
        return None, "row-nonunique"
    row = rows[0]
    # Reuse the active-page boundary of the canonical Notion link validator.
    # An archived, trashed or malformed state cannot establish a live source.
    if (row.get("archived", False) is not False
            or row.get("in_trash", False) is not False):
        return None, "selection-row-unverified"
    page_id, url = row.get("id"), row.get("url")
    if type(page_id) is not str or _NOTION_PAGE_ID.fullmatch(page_id) is None:
        return None, "page-id-unavailable"
    if type(url) is not str or not url:
        return None, "url-unavailable"
    match = _NOTION_PAGE_URL.fullmatch(url)
    if match is None:
        return None, "url-shape-unsupported"
    if match.group(1).lower() != page_id.replace("-", "").lower():
        return None, "url-id-mismatch"
    return f"https://www.notion.so/{match.group(1).lower()}", "verified"


def _original_notion_link(rows: object) -> str | None:
    """Keep the historical link-only contract for existing callers."""
    return _original_notion_link_status(rows)[0]


def _hint_tokens(hint: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_-]+", hint.lower()))


def _public_match_basis(request, candidate) -> dict | None:
    """Describe a text hypothesis with only caller-owned hints, not lesson text."""
    observation = evaluate_applicability(request, candidate)
    if not observation.matched:
        return None
    for index, shared in observation.evidence:
        tokens = tuple(sorted(set(shared)))
        if (not 0 <= index < 8 or len(tokens) < 2
                or any(type(token) is not str or _PUBLIC_TOKEN.fullmatch(token) is None
                       for token in tokens)):
            continue
        for hint in request.capability_keywords:
            if type(hint) is not str or not set(tokens) <= _hint_tokens(hint):
                continue
            return {"case": index + 1, "tokens": list(tokens[:4])}
    return None


def _is_review_path(path: object) -> bool:
    return (type(path) is str and len(path) <= 240
            and _ISSUE_FILE.fullmatch(path) is not None
            and all(part not in {".", ".."} for part in path.split("/")))


def _changed_review_targets(github, base: str, head: str, hints) -> list[str]:
    """Bounded changed paths evidenced by the exact-head comparison.

    These are review targets, never evidence that a lesson or definition
    matches. Incomplete comparisons abstain.
    """
    wanted = {path for path in hints if _is_review_path(path)}
    if not wanted:
        return []
    try:
        comparison = github.read_base_comparison(base, head)
    except (RuntimeError, OSError):
        return []
    if (not isinstance(comparison, Mapping)
            or comparison.get("truncated", False) is not False
            or type(comparison.get("files")) is not list
            or len(comparison["files"]) >= 300):
        return []
    changed = set()
    seen = set()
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


def validate_projection(value: object, payload: Mapping[str, object]) -> dict:
    """Require the finite public schema before encoding or displaying it."""
    if (
        type(value) is not dict
        or not ({"pr", "issue", "head", "base", "request", "anchors", "sources"} <= set(value)
                <= {"pr", "issue", "head", "base", "request", "anchors", "sources", "issue_scope"} | EXTENDED_PROJECTION_FIELDS)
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
    if "source_status" in value:
        states = value["source_status"]
        if (type(states) is not dict or len(states) > _MAX_SOURCE_LESSONS
                or any(type(lesson) is not str or lesson not in selected
                       or type(reason) is not str or reason not in _SOURCE_STATUS
                       for lesson, reason in states.items())):
            raise ValueError("CKR6 source diagnostics are invalid")
        for lesson, reason in states.items():
            has_link = any(
                _PUBLIC_NOTION.fullmatch(url) is not None
                for url in value["sources"].get(lesson, ())
            )
            if (reason == "verified") != has_link:
                raise ValueError("CKR6 source diagnostics disagree with verified link")
    if "match_basis" in value:
        evidence = value["match_basis"]
        if type(evidence) is not dict or len(evidence) > _MAX_SOURCE_LESSONS:
            raise ValueError("CKR6 public match context is invalid")
        rows = payload.get("selected_lessons")
        text_matches = {
            row["lesson_id"] for row in rows
            if isinstance(row, Mapping) and type(row.get("lesson_id")) is str
            and isinstance(row.get("selection_reason_codes"), list)
            and "applicability-evidence-text-match" in row["selection_reason_codes"]
        } if isinstance(rows, list) else set()
        for lesson, info in evidence.items():
            if (type(lesson) is not str or lesson not in selected
                    or type(info) is not dict
                    or lesson not in text_matches or set(info) != {"case", "tokens"}
                    or type(info["case"]) is not int or not 1 <= info["case"] <= 8
                    or type(info["tokens"]) is not list or not 2 <= len(info["tokens"]) <= 4
                    or any(type(token) is not str or _PUBLIC_TOKEN.fullmatch(token) is None
                           for token in info["tokens"])
                    or info["tokens"] != sorted(set(info["tokens"]))):
                raise ValueError("CKR6 public match context is invalid")
    if "review_targets" in value:
        targets = value["review_targets"]
        if (type(targets) is not list or len(targets) > _MAX_REVIEW_TARGETS
                or any(not _is_review_path(path) for path in targets)
                or targets != sorted(set(targets))):
            raise ValueError("CKR6 review targets are invalid")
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
    if (value["anchors"] or value["sources"] or value.get("match_basis")
            or value.get("review_targets") or value.get("source_status")) and payload.get("status") != "sufficient":
        raise ValueError("CKR6 card evidence requires a selection")
    return value


def render_locations(
    repository: str, projection: dict, lesson_ids: list[str], *, extended: bool = False,
) -> list[str]:
    """Show original sources and changed code, never claim the lesson was used."""
    head = projection["head"]
    pr = projection["pr"]
    base = f"https://github.com/{repository}"
    lines = [f"**Current change:** [PR #{pr}]({base}/pull/{pr}) · [Commit `{head[:12]}`]({base}/commit/{head})"]
    issue = projection["issue"]
    issue_url = f"{base}/issues/{issue}"
    if "issue_scope" not in projection:
        lines.append(f"[Issue #{issue}]({issue_url})")
    rendered = {f"{base}/pull/{pr}", issue_url}
    for lesson in lesson_ids:
        sources = projection["sources"].get(lesson, [])
        notion = [url for url in sources if _PUBLIC_NOTION.fullmatch(url)]
        github = [url for url in sources if url not in rendered and _PUBLIC_SOURCE.fullmatch(url)]
        rendered.update(github)
        if notion:
            lines.append(f"- `{lesson}` · [Lesson {lesson} · Notion]({notion[0]}) (access required).")
        else:
            reason = projection.get("source_status", {}).get(lesson, "verification-unavailable")
            detail = f" ({reason})" if extended else ""
            lines.append(f"- `{lesson}` · Original lesson link was not verified{detail}.")
        if github:
            links = []
            for url in github:
                kind, number = url.rsplit("/", 2)[-2:]
                label = "Issue" if kind == "issues" else "PR"
                links.append(f"[{label} #{number}]({url})")
            lines.append(f"- `{lesson}` · Related GitHub records: {', '.join(links)}.")
        matches = [anchor for anchor in projection["anchors"] if anchor["lesson"] == lesson]
        for anchor in matches:
            path, start, end = anchor["path"], anchor["start"], anchor["end"]
            line = anchor["changed_line"]
            link = f"{base}/blob/{head}/{quote(path, safe='/')}#L{start}-L{end}"
            changed_link = f"{base}/blob/{head}/{quote(path, safe='/')}#L{line}"
            kind = _KINDS[anchor["kind"]].lower()
            lines.append(
                f"- `{lesson}` · **Possible code match:** The PR changes"
                f" [Code line {line}]({changed_link}) inside the {kind} `{anchor['name']}`"
                f" ([Code definition · {start}–{end}]({link}))."
                " That matches a reviewed code-structure condition."
                " **Review:** Compare this change with the lesson's guidance."
            )
    if extended and projection.get("review_targets"):
        lines.append("**Exact-head changed-file review targets (not proven lesson matches):**")
        for path in projection["review_targets"]:
            lines.append(f"- [{path}]({base}/blob/{head}/{quote(path, safe='/')})")
    return lines


def _report_only_parent_context(pr_link, issue: int | None) -> int | None:
    """Reconcile non-closing linkage for display only, never gate authority."""
    from scripts.agent_os_issue_acceptance.models import LinkedIssueParseStatus
    from scripts.agent_os_issue_acceptance.parse_pr import report_only_issue_number

    canonical = report_only_issue_number(pr_link)
    if canonical is not None:
        return canonical if canonical == issue else None
    if issue is None:
        return None
    bare = pr_link.bare_references
    if (pr_link.status == LinkedIssueParseStatus.MANUAL_REVIEW
            and len(pr_link.reasons) == 1
            and pr_link.reasons[0].startswith("Only non-authoritative issue references were detected:")
            and not pr_link.explicit_candidates and bool(bare)
            and all(ref.issue_number == issue and ref.repository is None
                    and ref.keyword is None for ref in bare)):
        return issue
    return None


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
    canonical = _report_only_parent_context(pr_link, issue)
    if (issue is None or canonical != issue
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


def build_projection(event, envelope, request, result, github, reader, *, allow_unverified_rows=False):
    """Read selected rows and exact code through the existing trusted routes.

    Legacy v4 retains strict selected-row revision/digest refusal. A qualified
    opt-in v5 presentation may abstain on optional source evidence instead.
    """
    subject = build_issue_scope_projection(event, envelope, github)
    if subject is None:
        return None
    projection = subject
    if result.get("status") != "sufficient" or reader is None:
        return projection

    projection["source_status"] = {}
    projection["match_basis"] = {}
    projection["review_targets"] = _changed_review_targets(
        github, projection["base"], projection["head"], request.target_path_hints,
    )
    fetch = bind_selected_lesson_row_reader(reader)
    lessons = {}
    selection = selection_from_verified_result(result)
    for item in selection:
        try:
            rows = fetch(item.lesson_id)
        except (LessonReadUnavailableError, OSError):
            if not allow_unverified_rows:
                raise
            rows = ()
        original, source_status = _original_notion_link_status(rows)
        try:
            resolve_guidance((item,), lambda _: rows)
            lesson = validate_selected_lesson_rows(item.lesson_id, rows)
        except (DeliveryRefused, LessonReadUnavailableError):
            if not allow_unverified_rows:
                raise
            if len(projection["source_status"]) < _MAX_SOURCE_LESSONS:
                projection["source_status"][item.lesson_id] = (
                    source_status if source_status in {"row-unavailable", "row-nonunique"}
                    else "selection-row-unverified"
                )
            continue
        if lesson is None:
            continue
        lessons[item.lesson_id] = lesson
        if len(projection["source_status"]) < _MAX_SOURCE_LESSONS:
            projection["source_status"][item.lesson_id] = source_status
        selected_record = next((
            row for row in result.get("selected_lessons", ())
            if isinstance(row, Mapping) and row.get("lesson_id") == item.lesson_id
        ), None)
        if (selected_record is not None and
                "applicability-evidence-text-match" in selected_record.get("selection_reason_codes", ())):
            basis = _public_match_basis(request, _as_selection_candidate(lesson))
            if basis is not None and len(projection["match_basis"]) < _MAX_SOURCE_LESSONS:
                projection["match_basis"][item.lesson_id] = basis
        sources = ([original] if original else []) + list(dict.fromkeys(
            url for url in lesson.canonical_github_refs if _PUBLIC_SOURCE.fullmatch(url)
        ))[:2]
        if sources and len(projection["sources"]) < _MAX_SOURCE_LESSONS:
            projection["sources"][item.lesson_id] = sources

    paths = {}
    candidates = [_as_selection_candidate(lesson) for lesson in lessons.values()]
    for candidate in candidates:
        for case in candidate.applicability_cases:
            parsed = _parse_definition_case(case)
            if parsed is not None and _is_path(parsed[0]):
                paths.setdefault(parsed[0], set()).add(parsed[-1])
    if not paths:
        return projection

    findings, touched = _changed_definitions(github, envelope.repository, projection, projection["base"], paths)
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


def github_reader(repository: str, token: str):
    from .ckr6_production.github_transport import GitHubRestTransport
    from .ckr6_production.http import UrllibHttpClient

    return GitHubRestTransport(
        UrllibHttpClient(timeout=12, max_response_bytes=2 * 1024 * 1024),
        repository=repository, token_source=lambda: token,
    )


def projection_is_current(event, envelope, projection, github) -> bool:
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
    targets = projection.get("review_targets", [])
    if targets and not set(targets) <= set(envelope.target_path_hints):
        return False
    public_tokens = [_hint_tokens(hint) for hint in getattr(envelope, "capability_keywords", ())]
    for basis in projection.get("match_basis", {}).values():
        if not any(set(basis["tokens"]) <= hint for hint in public_tokens):
            return False
    if targets and _changed_review_targets(
        github, subject["base"], subject["head"], targets,
    ) != targets:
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
