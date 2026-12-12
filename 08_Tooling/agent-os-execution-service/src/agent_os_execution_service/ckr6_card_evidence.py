"""Public, advisory code anchors for the CKR6 presentation path."""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha1
from urllib.parse import quote

from agent_memory_context_manager.coding_knowledge_selection import (
    _definition_case_satisfied,
    _parse_definition_case,
    evaluate_applicability,
)
from agent_memory_context_manager.lesson_preflight import _as_selection_candidate
from agent_memory_context_manager.structural_context import structural_findings_from_report

from .ckr_guidance_delivery import resolve_guidance, selection_from_verified_result
from .lesson_reader_composition import bind_selected_lesson_row_reader, validate_selected_lesson_rows

_MAX_ANCHORS = 4
_PUBLIC_PATH = re.compile(r"[A-Za-z0-9_./-]{1,240}\.py")
_SHA = re.compile(r"[0-9a-f]{40}")
_LESSON = re.compile(r"LL-[1-9][0-9]{0,9}")
_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_KINDS = {"function_definition": "Function", "class_definition": "Class"}
_PUBLIC_SOURCE = re.compile(r"https://github\.com/Blummer92/agent-os/(?:issues|pull)/[1-9][0-9]{0,9}")


def _is_path(value: object) -> bool:
    return (
        type(value) is str
        and _PUBLIC_PATH.fullmatch(value) is not None
        and not {"", ".", ".."}.intersection(value.split("/"))
    )


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value <= 999_999_999_999


def validate_projection(value: object, payload: Mapping[str, object]) -> dict:
    """Require the finite public schema before encoding or displaying it."""
    if (
        type(value) is not dict
        or value.keys() != {"pr", "issue", "head", "base", "request", "anchors", "sources"}
        or any(not _positive(value[key]) for key in ("pr", "issue", "request"))
        or value["request"] != payload.get("request_comment_id")
        or payload.get("issue_number") not in (value["pr"], value["issue"])
        or any(type(value[key]) is not str or _SHA.fullmatch(value[key]) is None for key in ("head", "base"))
        or type(value["anchors"]) is not list
        or len(value["anchors"]) > _MAX_ANCHORS
        or type(value["sources"]) is not dict
        or len(value["sources"]) > _MAX_ANCHORS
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
            or not 1 <= len(sources) <= 2
            or any(type(url) is not str or _PUBLIC_SOURCE.fullmatch(url) is None for url in sources)
        ):
            raise ValueError("CKR6 card lesson source is invalid")
    for anchor in value["anchors"]:
        if (
            type(anchor) is not dict
            or anchor.keys() != {"lesson", "path", "kind", "name", "start", "end", "blob"}
            or type(anchor["lesson"]) is not str
            or _LESSON.fullmatch(anchor["lesson"]) is None
            or anchor["lesson"] not in selected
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
        ):
            raise ValueError("CKR6 card anchor is invalid")
    if (value["anchors"] or value["sources"]) and payload.get("status") != "sufficient":
        raise ValueError("CKR6 card anchors require a selection")
    return value


def render_locations(repository: str, projection: dict, lesson_ids: list[str]) -> list[str]:
    head = projection["head"]
    pr = projection["pr"]
    base = f"https://github.com/{repository}"
    lines = [f"[PR #{pr} at commit `{head[:12]}`]({base}/pull/{pr}/commits/{head})."]
    for lesson in lesson_ids:
        sources = projection["sources"].get(lesson, [])
        if sources:
            links = ", ".join(f"[{url.rsplit('/', 1)[-1]}]({url})" for url in sources)
            lines.append(f"- `{lesson}` · Lesson source {links}.")
        matches = [anchor for anchor in projection["anchors"] if anchor["lesson"] == lesson]
        if not matches:
            lines.append(f"- `{lesson}` · Relevant to this task · no lines verified.")
        for anchor in matches:
            path, start, end = anchor["path"], anchor["start"], anchor["end"]
            link = f"{base}/blob/{head}/{quote(path, safe='/')}#L{start}-L{end}"
            kind = _KINDS[anchor["kind"]]
            lines.append(
                f"- `{lesson}` · **Potentially applies** → [`{path}:{start}–{end}`]({link})"
                f" → **Condition:** a reviewed {kind.lower()} definition case matches `{anchor['name']}`"
                " in the exact-head blob. **Check:** inspect the linked implementation"
                " against the selected lesson guidance; this anchor alone does not prove application."
            )
    return lines


def _subject(event, envelope, github):
    from .ckr6_mutation_gate import _HEAD_REFERENCE_RE, _pr_parent_issue, _target_pr_numbers
    from scripts.agent_os_issue_acceptance.parse_pr import parse_linked_issue_result, report_only_issue_number
    from .ckr6_production.github_transport import bind_live_pull_request

    refs = _target_pr_numbers(envelope.task_reference)
    heads = {match[0].lower() for match in _HEAD_REFERENCE_RE.finditer(envelope.task_reference)}
    if len(refs) != 1 or len(heads) != 1:
        return None
    pr, head = next(iter(refs)), next(iter(heads))
    is_pr_thread = "pull_request" in event["issue"]
    if is_pr_thread and envelope.issue_number != pr:
        return None
    pull = github.read_pull(pr)
    issue = _pr_parent_issue(pull, pr)
    if (
        issue is None
        or report_only_issue_number(parse_linked_issue_result(pull.get("body") or "", pull.get("title") or "")) != issue
        or (not is_pr_thread and envelope.issue_number != issue)
    ):
        return None
    binding = bind_live_pull_request(
        pull, repository=envelope.repository, pr_number=pr, head_sha=head, issue_number=issue,
    )
    linked = github.read_issue(issue)
    if linked.get("number") != issue or "pull_request" in linked:
        return None
    return {
        "pr": pr, "issue": issue, "head": head, "base": binding.base_sha,
        "request": event["comment"]["id"], "anchors": [], "sources": {},
    }


def _changed_definitions(github, repository, projection, base_sha, paths):
    from importlib.metadata import version

    from ast_grep_py import SgRoot
    from scripts.agent_os_ast_grep_advisory import (
        ENGINE_PACKAGE, ENGINE_VERSION, MAX_BYTES, SCHEMA, inspect_python,
    )

    if version(ENGINE_PACKAGE) != ENGINE_VERSION:
        return ()
    head = projection["head"]
    comparison = github.read_base_comparison(base_sha, head)
    files = comparison.get("files")
    if type(files) is not list or len(files) > 300:
        return ()
    reports = []
    seen = set()
    for file in files:
        if not isinstance(file, Mapping):
            return ()
        path = file.get("filename")
        if not _is_path(path) or path not in paths or file.get("status") not in {"added", "modified", "renamed", "copied"}:
            continue
        if path in seen:
            return ()
        seen.add(path)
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
        except (ValueError, binascii.Error):
            continue
        if len(reports) == _MAX_ANCHORS:
            break
    return structural_findings_from_report({
        "schema": SCHEMA, "status": "observed", "operation": "definitions",
        "advisory_only": True, "merge_authority": False, "ckr_integration": False,
        "engine": {"name": ENGINE_PACKAGE, "version": ENGINE_VERSION},
        "head_sha": head, "files": reports,
    })


def build_projection(event, envelope, request, result, github, reader):
    """Read selected rows and exact code through the existing trusted routes."""
    subject = _subject(event, envelope, github)
    if subject is None:
        return None
    projection = subject
    if result.get("status") != "sufficient" or reader is None:
        return projection

    fetch = bind_selected_lesson_row_reader(reader)
    lessons = {}
    selection = selection_from_verified_result(result)
    for item in selection:
        rows = fetch(item.lesson_id)
        resolve_guidance((item,), lambda _: rows)
        lesson = validate_selected_lesson_rows(item.lesson_id, rows)
        lessons[item.lesson_id] = lesson
        sources = list(dict.fromkeys(
            url for url in lesson.canonical_github_refs if _PUBLIC_SOURCE.fullmatch(url)
        ))[:2]
        if sources and len(projection["sources"]) < _MAX_ANCHORS:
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

    findings = _changed_definitions(github, envelope.repository, projection, projection["base"], paths)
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
            projection["anchors"].append({
                "lesson": candidate.knowledge_id, "path": finding.source_path,
                "kind": finding.kind, "name": finding.name, "start": finding.line_start,
                "end": finding.line_end, "blob": finding.blob_sha1,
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
    subject = _subject(event, envelope, github)
    if subject is None or not all(
        subject[key] == projection[key] for key in ("pr", "issue", "head", "base", "request")
    ):
        return False
    anchors = projection.get("anchors", ())
    if not anchors:
        return True
    paths = {}
    for anchor in anchors:
        if not isinstance(anchor, Mapping) or not _is_path(anchor.get("path")):
            return False
        paths.setdefault(anchor["path"], set()).add(anchor.get("blob"))
    findings = _changed_definitions(github, envelope.repository, subject, subject["base"], paths)
    observed = {
        (finding.source_path, finding.kind, finding.name, finding.line_start,
         finding.line_end, finding.blob_sha1)
        for finding in findings
    }
    return all(
        (anchor["path"], anchor["kind"], anchor["name"], anchor["start"],
         anchor["end"], anchor["blob"]) in observed for anchor in anchors
    )
