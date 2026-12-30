"""Related-history review of a normal pull request.

For the files a pull request changes, this finds earlier merged pull requests and
compares their real code with the current change: lines this change removes or
rewrites that an earlier one added, and Python definitions that both changed. It
is advisory: it selects no lesson, no gate reads it, and a match is not proof
that anything applies.

    python -m agent_os_execution_service.pr_history_review --pr N --head SHA [--publish]
"""
from __future__ import annotations

import argparse
import ast
import base64
import json
import os
import re
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import replace
from itertools import zip_longest
from urllib.parse import quote

from agent_memory_context_manager.pr_history_index import (
    _NAME,
    HistoricalPrEvidence,
    _path as _indexable,
    evidence_digest,
)
from agent_memory_context_manager.pr_history_phase3 import (
    HistoricalPage,
    discover_history,
    stage_history_pages,
)
from agent_memory_context_manager.pr_history_resumable import (
    BatchBudget,
    collect_history_batch,
    start_history,
)

from .ckr6_card_evidence import github_reader, observe_exact_head_technical_ci
from .ckr6_github_bridge import _technical_ci_lines
from .ckr6_production.config import GITHUB_REPOSITORY
from .ckr6_repair_review import (
    _AGGREGATE_JOB, _API, _CODE_SUFFIXES, _SHA, _SUITE_JOBS, _WEB,
    ReviewRefused, _all_observed, _change_lines, _code, _compare, _current_pull, _excerpt,
    _fence, _hunks, _is_path, _is_test_path, _job_lines, _literal, _public, _review_line,
    _reviewed_catalog, _reviewed_lesson, _test_jobs,
)

MARKER = "<!-- agent-os-pr-history:v1 head={head} -->"
_MARKER_PREFIX = "<!-- agent-os-pr-history:v1 "
_BOT = "github-actions[bot]"
# Bounds for one review. Candidates are pull requests that changed the same files.
_MAX_PATHS, _COMMITS_PER_PATH, _MAX_LOOKUPS, _MAX_CANDIDATES = 4, 15, 20, 8
_MAX_SHOWN, _MAX_EARLIER_LINES, _MAX_SYMBOLS = 3, 8, 8
_SINCE = "2000-01-01T00:00:00Z"


def _walk(patch: object):
    """(marker, new-side line number, text) for every row of a unified diff."""
    for index, (_, number, rows) in enumerate(_hunks(patch)):
        for row in rows:
            yield index, row[0], number, row[1:]
            number += row[0] != "-"


def _distinct(line: str) -> bool:
    """Whether a shared line says something: not an import, comment or short idiom."""
    text = line.strip()
    return (len(text) >= 24 and any(c.isalpha() for c in text)
            and not text.startswith(("import ", "from ", "#", "//", "@", '"""')))


def _edits(patch: object) -> tuple[dict[str, int], set[str], set[int]]:
    """Distinct removed lines, distinct added lines and touched new-side lines."""
    removed: dict[str, int] = {}
    added: set[str] = set()
    touched: set[int] = set()
    for _, marker, number, text in _walk(patch):
        if marker == "-":
            touched.add(max(number - 1, 1))
            if _distinct(text):
                removed.setdefault(text, max(number, 1))
        elif marker == "+":
            touched.add(number)
            if _distinct(text):
                added.add(text)
    return removed, added, touched


def _added_block(patch: object, wanted: set[str]) -> tuple[int, int, str] | None:
    """The run of added lines starting at a shared line, with its line numbers."""
    block: list[tuple[int, str]] = []
    hunk = None
    for index, marker, number, text in _walk(patch):
        if marker == "-":
            continue
        if block and (marker != "+" or index != hunk or len(block) == _MAX_EARLIER_LINES):
            break
        if block or (marker == "+" and text in wanted):
            hunk = index
            block.append((number, "+" + text))
    if not block:
        return None
    return block[0][0], block[-1][0], "\n".join(row for _, row in block)


def _patch_left_out(entry: Mapping) -> bool:
    """GitHub returns no patch for a large edit; a rename without edits has none."""
    return not entry.get("patch") and entry.get("changes") != 0


def _spans(node: ast.AST, prefix: str = ""):
    """(length, first line, last line, qualified name) of every definition."""
    for child in ast.iter_child_nodes(node):
        inner = prefix
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = child.end_lineno or child.lineno
            yield end - child.lineno, child.lineno, end, prefix + child.name
            inner = f"{prefix}{child.name}."
        yield from _spans(child, inner)


def _definitions(github, entry: Mapping, ref: str,
                 lines: set[int]) -> dict[str, tuple[int, int]] | None:
    """Innermost Python definitions that contain any of these lines.

    None means the file could not be read, which is not the same as no match.
    """
    path = entry["filename"]
    if not lines or not path.endswith(".py") or entry.get("status") == "removed":
        return {}
    try:
        blob = github.read_json(f"{_API}/contents/{quote(path, safe='/')}", {"ref": ref})
        if blob["encoding"] != "base64":  # GitHub leaves out the content of a large file.
            return None
        source = base64.b64decode(blob["content"])
    except (RuntimeError, KeyError, TypeError, ValueError):
        return None
    try:
        spans = list(_spans(ast.parse(source)))
    except (SyntaxError, ValueError, RecursionError):
        return {}
    found = {}
    for line in lines:
        inside = [span for span in spans if span[1] <= line <= span[2]]
        if inside:
            _, start, end, name = min(inside)
            found[name] = (start, end)
    return found


def _code_paths(files: list[dict]) -> list[str]:
    """Changed code files that existed before, the most changed non-test ones first."""
    rows = [row for row in files
            if row.get("status") in ("modified", "renamed", "removed")
            and row["filename"].endswith(_CODE_SUFFIXES)]
    rows.sort(key=lambda row: (_is_test_path(row["filename"]), -row.get("changes", 0),
                               row["filename"]))
    paths = [row.get("previous_filename", row["filename"]) for row in rows]
    return [path for path in paths if _is_path(path)][:_MAX_PATHS]


def _candidates(github, paths: list[str], base: str, pr: int) -> list[dict]:
    """Merged pull requests whose commits changed these files before this change."""
    listings = [github.read_json(f"{_API}/commits", {
        "path": path, "sha": base, "per_page": str(_COMMITS_PER_PATH)}) for path in paths]
    found: dict[int, dict] = {}
    seen: set[str] = set()
    # One commit per file in turn, so a busy first file cannot use every slot.
    for commit in (c for round_ in zip_longest(*listings) for c in round_ if c is not None):
        if len(found) >= _MAX_CANDIDATES or len(seen) >= _MAX_LOOKUPS:
            break
        sha = commit["sha"]
        if sha in seen or not _SHA.fullmatch(sha):
            continue
        seen.add(sha)
        for row in github.read_json(f"{_API}/commits/{sha}/pulls", None):
            if (type(row["number"]) is int and row["number"] != pr and row.get("merged_at")
                    and row["base"]["ref"] == "main" and len(found) < _MAX_CANDIDATES):
                found.setdefault(row["number"], row)
    return list(found.values())


def _collect(github, rows: list[dict], head: str):
    """Read every file of each candidate with the resumable history collector.

    Its pull request listing is answered with the candidates; its file requests
    go to GitHub, and their entries are kept for comparison. A pull request the
    request budget does not reach has no record.
    """
    keys = ("number", "updated_at", "merged_at", "merge_commit_sha")
    listing = sorted(({key: row[key] for key in keys} for row in rows),
                     key=lambda row: row["updated_at"], reverse=True)
    entries: dict[int, dict[str, dict]] = {}

    def get_json(url: str) -> object:
        if url.startswith(f"{_API}/pulls?"):
            return listing
        page = github.read_json(url, None)
        number = int(url[len(f"{_API}/pulls/"):].split("/", 1)[0])
        for entry in page:
            entries.setdefault(number, {})[entry["filename"]] = entry
        return page

    budget = BatchBudget(max_requests=64, pr_page_size=50, file_page_size=30)
    batch = collect_history_batch(
        get_json, budget=budget,
        checkpoint=start_history(GITHUB_REPOSITORY, head, _SINCE, budget=budget))
    return batch.records, entries


def _ranked(records, head: str, paths: tuple[str, ...], symbols: Mapping[int, tuple]) -> list[int]:
    """Order the pull requests with the history index, which requires exact overlap."""
    if not all(map(_indexable, paths)):  # The index refuses long paths: newest first.
        return sorted((record.pr_number for record in records if set(record.paths) & set(paths)),
                      reverse=True)
    rows = []
    for record in records:
        overlap = tuple(path for path in record.paths if path in paths)
        if not overlap:
            continue
        row = HistoricalPrEvidence(
            repository=GITHUB_REPOSITORY, pr_number=record.pr_number,
            merge_commit_sha=record.merge_commit_sha, outcome="merged",
            matched_paths=overlap, matched_symbols=symbols.get(record.pr_number, ()),
            finding_disposition="none", canonical_url=f"{_WEB}/pull/{record.pr_number}",
            observed_at=record.updated_at, source_digest="")
        rows.append(replace(row, source_digest=evidence_digest(row)))
    if not rows:
        return []
    rows.sort(key=lambda row: row.pr_number)
    stage = stage_history_pages(
        [HistoricalPage(repository=GITHUB_REPOSITORY, task_head_sha=head, number=1,
                        records=tuple(rows), has_more=False)],
        repository=GITHUB_REPOSITORY, task_head_sha=head)
    shared = tuple(sorted({name for names in symbols.values() for name in names}))[:_MAX_SYMBOLS]
    probe = discover_history(
        stage, repository=GITHUB_REPOSITORY, task_head_sha=head, changed_paths=paths,
        changed_symbols=shared, enabled=True)
    if probe.state != "scored":  # No full-text index here: newest first.
        return [row.pr_number for row in reversed(rows)]
    return [lead.pr_number for lead in probe.leads]


def find_history(github, *, pr: int, base: str, head: str, files: list[dict]) -> dict:
    """Code-level evidence from earlier pull requests, or "unavailable".

    ``uncompared`` lists candidates whose code could not all be read and that show
    no evidence, so they are never described as unrelated.
    """
    result = {"state": "read", "findings": [], "file_only": [], "uncompared": [], "examined": 0}
    paths = _code_paths(files)
    if not paths:
        return result
    try:
        rows = _candidates(github, paths, base, pr)
        records, entries = _collect(github, rows, head) if rows else ((), {})
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        # Finite reader and collector codes; never file or comment content.
        print(f"pr-history: read failed ({type(exc).__name__}: {str(exc)[:80]})", file=sys.stderr)
        return {**result, "state": "unavailable"}
    current = {}
    # A line this change also adds, here or in another file, was moved and not removed.
    readded = {line for row in files for line in _edits(row.get("patch"))[1]}
    for row in files:
        old = row.get("previous_filename", row["filename"])
        if old in paths:
            removed, _, touched = _edits(row.get("patch"))
            current[old] = (
                row["filename"],
                {line: number for line, number in removed.items() if line not in readded},
                touched,
                None if _patch_left_out(row) else _definitions(github, row, head, touched))
    by_number = {row["number"]: row for row in rows}
    unread = by_number.keys() - {record.pr_number for record in records}
    evidence, symbols = {}, {}
    for record in records:
        item = by_number[record.pr_number]
        theirs_head = item["head"]["sha"]
        found = {"number": record.pr_number, "title": str(item.get("title", "")),
                 "merged_at": str(item["merged_at"]), "lines": [], "definitions": [],
                 "links": {}, "excerpt": None, "focus": None}
        for path, (filename, removed, touched, definitions) in current.items():
            entry = entries.get(record.pr_number, {}).get(path)
            if entry is None:
                continue
            if definitions is None or _patch_left_out(entry):
                unread.add(record.pr_number)
            patch = entry.get("patch")
            _, added, their_touched = _edits(patch)
            shared = [line for line in removed if line in added]
            if shared:
                found["lines"] += shared
                block = _added_block(patch, set(shared))
                if block and found["excerpt"] is None:
                    found["excerpt"] = dict(zip(("start", "end", "text"), block),
                                            path=path, sha=theirs_head)
                    found["focus"] = {"path": filename, "line": removed[shared[0]]}
            if definitions:
                theirs = _definitions(github, entry, theirs_head, their_touched)
                if theirs is None:
                    unread.add(record.pr_number)
                    theirs = {}
                for name in sorted(definitions.keys() & theirs.keys()):
                    start, end = theirs[name]
                    found["links"][name] = f"{_WEB}/blob/{theirs_head}/{quote(path)}#L{start}-L{end}"
                    first, last = definitions[name]
                    inside = [line for line in touched if first <= line <= last]
                    found["focus"] = found["focus"] or {"path": filename, "line": min(inside)}
        found["definitions"] = sorted(found["links"])
        evidence[record.pr_number] = found
        # The index holds plain names; the comparison above used qualified ones.
        symbols[record.pr_number] = tuple(dict.fromkeys(
            name for name in (full.rsplit(".", 1)[-1] for full in found["definitions"])
            if _NAME.fullmatch(name)))[:_MAX_SYMBOLS]
    ordered = [evidence[number]
               for number in _ranked(records, head, tuple(sorted(current)), symbols)]
    strong = [row for row in ordered if row["lines"] or row["definitions"]]
    # Stable, so the index order breaks ties.
    strong.sort(key=lambda row: (-len(row["lines"]), -len(row["definitions"])))
    uncompared = sorted(unread - {row["number"] for row in strong}, reverse=True)
    return {**result, "findings": strong, "uncompared": uncompared,
            "examined": len(by_number) - len(uncompared),
            "file_only": [row["number"] for row in ordered
                          if row not in strong and row["number"] not in unread]}


def _title(value: str) -> str:
    try:
        return _code(value[:120])
    except ReviewRefused:
        return "(title withheld)"


def _earlier_lines(excerpt: Mapping) -> list[str]:
    try:
        text = _public(excerpt["text"])
        if re.search(r"\r(?!\n|\Z)", text):  # Markdown ends a line here, leaving the indent.
            raise ReviewRefused("excerpt-line-unsafe")
    except ReviewRefused:
        return ["    (excerpt withheld)"]
    fence = _fence(text)
    return ["", *(f"    {line}" for line in [fence + "diff", *text.split("\n"), fence]), ""]


def _lesson_line(catalog: Mapping, number: int) -> str | None:
    lesson = _reviewed_lesson(catalog, number)
    if not lesson:
        return None
    try:
        return f"Reviewed lesson citing #{number}: {_literal(lesson)}"
    except ReviewRefused:
        return None


def history_lines(history: Mapping, catalog: Mapping) -> list[str]:
    """The history section shared with the post-repair comment."""
    if history["state"] != "read":
        return ["**Earlier pull requests:** history could not be read, so none is listed."]
    findings, file_only = history["findings"], history["file_only"]
    uncompared = history["uncompared"]
    if not findings and not file_only and not uncompared:
        return ["**Earlier pull requests:** No earlier merged pull request changed these files."]
    lines = ["**What earlier pull requests show**", ""]
    for position, row in enumerate(findings[:_MAX_SHOWN]):
        number = row["number"]
        lines.append(f"- [#{number}]({_WEB}/pull/{number}) {_title(row['title'])}, "
                     f"merged {row['merged_at'][:10]}")
        excerpt, count = row["excerpt"], len(row["lines"])
        if count and excerpt:
            url = (f"{_WEB}/blob/{excerpt['sha']}/{quote(excerpt['path'])}"
                   f"#L{excerpt['start']}-L{excerpt['end']}")
            lines.append(f"  - This change removes or rewrites {count} "
                         f"line{'' if count == 1 else 's'} that pull request added "
                         f"([its lines]({url})).")
            if position == 0:  # One excerpt keeps the comment short.
                lines += _earlier_lines(excerpt)
        for name, url in sorted(row["links"].items())[:3]:
            lines.append(f"  - Both change {_code(name)} ([its version]({url})).")
        lesson = _lesson_line(catalog, number)
        if lesson:
            lines.append(f"  - {lesson}")
    if file_only:
        links = ", ".join(f"[#{number}]({_WEB}/pull/{number})" for number in file_only)
        lines.append(f"- Also changed these files, with no shared lines or functions: {links}.")
    if uncompared:
        links = ", ".join(f"[#{number}]({_WEB}/pull/{number})" for number in uncompared)
        lines.append("- Also changed these files, but could not be compared because not all "
                     f"of the code was available: {links}.")
    lines += [f"- {lesson}" for lesson in
              (_lesson_line(catalog, number) for number in (*file_only, *uncompared)) if lesson]
    return lines


def _test_headline(jobs: list, snapshot: Mapping) -> str:
    conclusions = [row.get("conclusion") for _, row in jobs]
    if any(value not in (None, "success") for value in conclusions):
        return "A test job failed on this head."
    if None in conclusions:
        return "Tests on this head have not finished."
    if not _all_observed(snapshot):
        return "Not every test workflow could be read for this head."
    names = {row["name"] for _, row in jobs}
    if not names & set(_SUITE_JOBS):
        return "No test suite result is recorded for this head."
    if _AGGREGATE_JOB not in names:
        return ("No new execution-service test failures on this exact head; "
                "the full test suite has not run.")
    return "Tests passed on this exact head."


def _change(files: list[dict], focus: Mapping | None, base: str, head: str) -> list[str]:
    for wanted in (focus, None):
        try:
            return _change_lines(_excerpt(files, wanted), base, head)
        except ReviewRefused:
            continue
    return ["**Key change:** no small excerpt can be shown; see the full diff."]


def _build(github, pr: int, head: str, catalog: Mapping | None) -> tuple[str | None, dict]:
    pull = _current_pull(github, pr, head)
    base = pull["base"]["sha"]
    files = _compare(github, base, head)
    history = find_history(github, pr=pr, base=base, head=head, files=files)
    if not history["findings"]:  # Say nothing rather than list filenames.
        return None, history
    catalog = _reviewed_catalog(files, catalog)
    jobs, snapshot = _test_jobs(github, pr, head)
    added = sum(row.get("additions", 0) for row in files)
    removed = sum(row.get("deletions", 0) for row in files)
    body = "\n".join([
        MARKER.format(head=head),
        f"### Related history · `{head[:12]}`", "",
        *_change(files, history["findings"][0]["focus"], base, head), "",
        f"[Full PR diff at this head]({_WEB}/compare/{base}...{head}) · "
        f"{len(files)} files, +{added} −{removed}", "",
        *history_lines(history, catalog), "",
        f"**{_test_headline(jobs, snapshot)}**", *_job_lines(jobs), "",
        _review_line(github, pull, head), "",
        "<details>", "<summary>All workflow results</summary>", "",
        *_technical_ci_lines(snapshot, expected_head=head, expected_pr=pr), "", "</details>", "",
        f"<sub>Advisory. Compared {history['examined']} recent merged pull requests that "
        "changed these files. A shared line or function does not show that an earlier change "
        "or lesson applies here. It selects no lesson and changes no CKR6 authorization.</sub>",
    ]) + "\n"
    return body, history


def build_history_review(github, *, pr: int, head: str,
                         catalog: Mapping | None = None) -> str | None:
    """The comment for one exact head, or None when there is no code evidence."""
    return _build(github, pr, head, catalog)[0]


def _no_evidence(history: Mapping) -> str:
    if history["uncompared"]:
        return ("No shared line or function was found, but some earlier pull requests that "
                "changed these files could not be compared.")
    return "No earlier pull request that was compared shares a line or function with this change."


def publish_history_review(github, write: Callable[[str, str, str], object], *, pr: int,
                           head: str, catalog: Mapping | None = None) -> dict:
    """Keep one bot comment per pull request current with its head.

    A failed history read writes nothing, so it cannot replace a good comment.
    """
    try:
        body, history = _build(github, pr, head, catalog)
        if history["state"] != "read":
            return {"action": "none", "history": history["state"]}
        existing = next((
            row for row in github.list_issue_comments(GITHUB_REPOSITORY, pr)
            if str(row.get("body", "")).startswith(_MARKER_PREFIX)
            and (row.get("user") or {}).get("login") == _BOT), None)
        if body is None:
            if existing is None:
                return {"action": "none", "history": history["state"],
                        "examined": history["examined"], "uncompared": history["uncompared"]}
            why = _no_evidence(history)
            body = f"{MARKER.format(head=head)}\n### Related history · `{head[:12]}`\n\n{why}\n"
        if existing is not None and existing["body"] == body:
            return {"action": "unchanged", "comment_id": existing["id"]}
        _current_pull(github, pr, head)
    except ReviewRefused as exc:
        if str(exc) == "head-is-stale":
            return {"action": "stale-head"}
        raise
    if existing is None:
        return {"action": "created",
                "comment_id": write("POST", f"{_API}/issues/{pr}/comments", body)}
    write("PATCH", f"{_API}/issues/comments/{existing['id']}", body)
    return {"action": "updated", "comment_id": existing["id"]}


def wait_for_tests(github, pr: int, head: str, *, minutes: int,
                   sleep: Callable[[float], None] = time.sleep,
                   clock: Callable[[], float] = time.monotonic) -> bool:
    """Wait until the test workflows for this head complete, or give up."""
    deadline = clock() + minutes * 60
    while True:
        snapshot = observe_exact_head_technical_ci(github, GITHUB_REPOSITORY, pr, head)
        if _all_observed(snapshot) and all(
                run["status"] == "completed" for run in snapshot["runs"]):
            return True
        if clock() >= deadline:
            return False
        sleep(60)


def _writer(token: str) -> Callable[[str, str, str], object]:
    def write(method: str, path: str, body: str) -> object:
        request = urllib.request.Request(
            "https://api.github.com" + path, method=method,
            data=json.dumps({"body": body}).encode("utf-8"),
            headers={"Accept": "application/vnd.github+json",
                     "Authorization": "Bearer " + token,
                     "Content-Type": "application/json",
                     "User-Agent": "agent-os-pr-history"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))["id"]

    return write


def _require_read(parser: argparse.ArgumentParser, state: str) -> None:
    """A failed read must not look like a pull request with no related history."""
    if state != "read":
        parser.exit(1, f"No review: history could not be read ({state}).\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render or post the related-history comment.")
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--publish", action="store_true", help="post it; the default only prints")
    parser.add_argument("--wait-minutes", type=int, default=0,
                        help="after posting, wait for tests and update the comment")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        parser.exit(1, "No review: GITHUB_TOKEN is not set.\n")
    github = github_reader(GITHUB_REPOSITORY, token)
    try:
        if not args.publish:
            body, history = _build(github, args.pr, args.head, None)
            _require_read(parser, history["state"])
            sys.stdout.write(body or _no_evidence(history) + "\n")
            return 0
        write = _writer(token)
        first = publish_history_review(github, write, pr=args.pr, head=args.head)
        print(json.dumps(first, sort_keys=True), flush=True)
        _require_read(parser, first.get("history", "read"))
        if (args.wait_minutes and first["action"] in ("created", "updated", "unchanged")
                and wait_for_tests(github, args.pr, args.head, minutes=args.wait_minutes)):
            final = publish_history_review(github, write, pr=args.pr, head=args.head)
            print(json.dumps(final, sort_keys=True), flush=True)
            _require_read(parser, final.get("history", "read"))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"No review: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
