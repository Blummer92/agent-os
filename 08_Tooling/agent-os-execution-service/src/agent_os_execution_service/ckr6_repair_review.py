"""One concise pull request comment after a verified coding repair.

Every code line, link, test result and review state is read from GitHub for one
exact head; the author supplies only the explanation, which change to show, which
tests support it and, optionally, a lesson finding. The comment is advisory: no
gate reads it, it selects no lesson and it asks for no approval.

    python -m agent_os_execution_service.ckr6_repair_review --finding repair.json [--publish]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import quote

from .ckr6_card_evidence import _HUNK, github_reader, observe_exact_head_technical_ci
from .ckr6_github_bridge import _technical_ci_lines
from .ckr6_production.config import DEFAULT_ALLOWED_ACTOR, GITHUB_REPOSITORY

MARKER = "<!-- agent-os-repair-review:v1 head={head} -->"
_WEB = f"https://github.com/{GITHUB_REPOSITORY}"
_API = f"/repos/{GITHUB_REPOSITORY}"
_SHA = re.compile(r"[0-9a-f]{40}")
_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_CODE_SUFFIXES = (".py", ".js", ".ts", ".sh", ".gs", ".yml", ".yaml")
_MAX_EXCERPT_LINES, _MAX_EXCERPT_CHARS = 15, 2000
_MAX_EXPLANATION, _MAX_TESTS = 400, 4

# The aggregate job runs every suite; the comparison runs the execution service's.
_AGGREGATE_JOB = "Run aggregate validation"
_COMPARISON_JOB = "CKR6 exact-ID full-suite baseline comparison"
_COMPARED_SUITE = "08_Tooling/agent-os-execution-service/tests/"
_SUITE_JOBS = (_COMPARISON_JOB, _AGGREGATE_JOB)
_TEST_JOBS = _SUITE_JOBS + (
    "CKR6 focused independent QA (exact head)", "Run validation plan", "Run frontend checks")
_SHARD_JOB = "CKR6 full-suite (candidate shard "
_WORKFLOW_LABELS = ("Agent OS validation", "CKR6 mutation gate")
_CATALOG_PATH = "scripts/agent_os_notion_lessons_write/catalog.py"

# The repository is public: refuse rather than redact, so nothing shown is altered.
_UNSAFE = re.compile(
    # An address, not a decorator: the local part starts a word.
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"|/(?:Users|home)/(?!runner\b)[A-Za-z0-9._-]+"
    r"|[A-Za-z]:\\+Users\\+[A-Za-z0-9._-]+"
    # Workspace pages live on a subdomain, so a leading dot still matches.
    r"|(?<![A-Za-z0-9-])notion\.(?:so|site)/|app\.notion\.com/"
    r"|docs\.google\.com/[a-z]+/(?:u/[0-9]+/)?d/[A-Za-z0-9_-]+"
    r"|drive\.google\.com/(?:file/|drive/|open\?)"
    r"|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}"
    r"|AKIA[0-9A-Z]{16}|AIza[A-Za-z0-9_-]{35}|ntn_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|<!--\s*agent-os"  # machine-readable Agent OS markers
)


class ReviewRefused(ValueError):
    """A finite reason why no comment may be produced."""


def _public(text: str) -> str:
    if _UNSAFE.search(text):
        raise ReviewRefused("unsafe-public-text")
    return text


def _literal(text: str) -> str:
    """Visible text that cannot activate Markdown, HTML or mentions."""
    return "".join(c if c.isalnum() or c in " .,:;'-" else f"&#{ord(c)};" for c in _public(text))


def _code(text: str) -> str:
    return "`" + _public(text).replace("`", "'") + "`"


def _is_path(value: object) -> bool:
    return (type(value) is str and len(value) <= 240 and _PATH.fullmatch(value) is not None
            and not {".", ".."}.intersection(value.split("/")))


def _is_test_path(path: str) -> bool:
    parts = path.split("/")
    return "tests" in parts or parts[-1].startswith("test_")


def _validate(finding: object) -> Mapping[str, object]:
    required = {"pr", "head_sha", "explanation", "tests"}
    if (type(finding) is not dict or not required <= set(finding)
            or not set(finding) <= required | {"focus", "before_sha", "lesson"}):
        raise ReviewRefused("finding-shape-invalid")
    explanation, tests, focus = finding["explanation"], finding["tests"], finding.get("focus")
    before = finding.get("before_sha")
    if (type(finding["pr"]) is not int or finding["pr"] < 1
            or type(finding["head_sha"]) is not str or not _SHA.fullmatch(finding["head_sha"])
            or (before is not None and (type(before) is not str or not _SHA.fullmatch(before)))
            or type(explanation) is not str or not explanation.strip()
            or len(explanation) > _MAX_EXPLANATION or not explanation.isprintable()
            or type(tests) is not list or not 1 <= len(tests) <= _MAX_TESTS
            or any(type(row) is not dict or not {"path"} <= set(row) <= {"path", "name"}
                   or not _is_path(row["path"]) or not _is_test_path(row["path"])
                   or ("name" in row and (type(row["name"]) is not str
                                          or not _NAME.fullmatch(row["name"])))
                   for row in tests)
            or (focus is not None and (type(focus) is not dict or set(focus) != {"path", "line"}
                                       or not _is_path(focus["path"])
                                       or type(focus["line"]) is not int or focus["line"] < 1))):
        raise ReviewRefused("finding-shape-invalid")
    return finding


def _current_pull(github, pr: int, head: str) -> Mapping[str, object]:
    pull = github.read_pull(pr)
    if pull.get("number") != pr or pull["head"]["sha"] != head or pull.get("state") != "open":
        raise ReviewRefused("head-is-stale")
    return pull


def _compare(github, before: str, head: str) -> list[dict]:
    comparison = github.read_base_comparison(before, head)
    files = comparison.get("files") if isinstance(comparison, Mapping) else None
    # GitHub caps the file list at 300 and gives no completeness receipt.
    if (type(files) is not list or not 1 <= len(files) < 300
            or any(type(row) is not dict or not _is_path(row.get("filename")) for row in files)):
        raise ReviewRefused("comparison-unavailable")
    return files


def _test_jobs(github, pr: int, head: str) -> tuple[list, dict]:
    """(run id, job) for every test job of this exact head, finished or not."""
    snapshot = observe_exact_head_technical_ci(github, GITHUB_REPOSITORY, pr, head)
    jobs = []
    for run in snapshot["runs"]:
        if run["workflow"] not in _WORKFLOW_LABELS:
            continue
        for row in github.list_run_jobs(str(run["run_id"])):
            name = row.get("name")
            if row.get("head_sha") == head and type(name) is str and (
                    name in _TEST_JOBS or name.startswith(_SHARD_JOB)):
                if row.get("conclusion") != "skipped":
                    jobs.append((run["run_id"], row))
    return jobs, snapshot


def _all_observed(snapshot: Mapping) -> bool:
    """The observer drops a workflow it cannot read, so absence is never success."""
    return {run["workflow"] for run in snapshot["runs"]} == set(_WORKFLOW_LABELS)


def _job_lines(jobs: list) -> list[str]:
    lines = []
    for run_id, row in jobs:
        if row["name"] in _TEST_JOBS:
            url = f"{_WEB}/actions/runs/{run_id}/job/{int(row['id'])}"
            state = row.get("conclusion") or "running"
            note = (" (automated: execution-service suite, no new failures against the base)"
                    if row["name"] == _COMPARISON_JOB and state == "success" else " (automated)")
            lines.append(f"- [{row['name']}]({url}): {state}{note}")
    shards = [row for _, row in jobs if row["name"].startswith(_SHARD_JOB)]
    if shards:
        # A shard succeeds even with failing tests; the comparison judges them.
        done = sum(row.get("conclusion") == "success" for row in shards)
        lines.append(f"- CKR6 full-suite candidate shards: {done} of {len(shards)} completed")
    return lines


def _verified_tests(github, pr: int, head: str, tests: list[dict]) -> tuple[list[str], dict]:
    """Test jobs that ran on this exact head, or refuse the repair as unverified."""
    jobs, snapshot = _test_jobs(github, pr, head)
    failed = [row for _, row in jobs if row.get("conclusion") != "success"]
    names = {row["name"] for _, row in jobs}
    if failed or not names & set(_SUITE_JOBS) or not _all_observed(snapshot):
        raise ReviewRefused("repair-not-verified")
    lines = _job_lines(jobs)
    if _AGGREGATE_JOB not in names:
        if not all(row["path"].startswith(_COMPARED_SUITE) for row in tests):
            raise ReviewRefused("tests-not-covered-on-this-head")
        # A test that is skipped, or that already fails on the base, is not a new failure.
        lines.append("- The baseline comparison finds new failures only. It does not prove that "
                     "each named test passed.")
    return lines, snapshot


def _hunks(patch: object) -> list[tuple[int, int, list[str]]]:
    """(old line, new line, rows) per hunk, each the number its next line would have."""
    hunks: list[tuple[int, int, list[str]]] = []
    for line in patch.split("\n") if type(patch) is str else ():
        if line.startswith("@@"):
            match = _HUNK.fullmatch(line)
            if match is None:
                raise ReviewRefused("patch-unreadable")
            # An empty side is written as the line before the change.
            hunks.append((int(match.group(1)) + (match.group(2) == "0"),
                          int(match.group(3)) + (match.group(4) == "0"), []))
        elif hunks and line[:1] in (" ", "+", "-"):
            hunks[-1][2].append(line)
    return hunks


def _anchor(hunks, line: int | None) -> tuple[int, int, list[str], int] | None:
    """The hunk and line index to centre on: the focus line, else the first edit."""
    if line is not None:
        for old, new, rows in hunks:
            current = new
            for index, row in enumerate(rows):
                if row[0] != "-":
                    if current == line:
                        return old, new, rows, index
                    current += 1
        return None
    for wanted in ({"+", "-"}, {"+"}, {"-"}):
        for old, new, rows in hunks:
            if wanted <= {row[0] for row in rows}:
                return old, new, rows, next(i for i, r in enumerate(rows) if r[0] != " ")
    return None


def _window(old: int, new: int, rows: list[str], anchor: int) -> tuple[list[str], int, int, int, int]:
    """A contiguous, verbatim slice of one hunk with its true line numbers."""
    start = anchor
    while start > max(0, anchor - 6) and rows[start - 1][0] != " ":
        start -= 1
    context = 0
    while start > 0 and context < 2 and rows[start - 1][0] == " ":
        start, context = start - 1, context + 1
    end = min(start + _MAX_EXCERPT_LINES, len(rows))
    changed = [i for i in range(start, end) if rows[i][0] != " "]
    if not changed or not start <= anchor < end:
        raise ReviewRefused("focus-not-in-diff")
    end = min(end, changed[-1] + 3)
    shown = rows[start:end]
    old += sum(row[0] != "+" for row in rows[:start])
    new += sum(row[0] != "-" for row in rows[:start])
    old_count = sum(row[0] != "+" for row in shown)
    new_count = sum(row[0] != "-" for row in shown)
    # Unified diff convention: an empty side names the line before the change.
    return shown, old - (old_count == 0), old_count, new - (new_count == 0), new_count


def _excerpt(files: list[dict], focus: Mapping | None) -> dict:
    if focus is None:
        candidates = sorted(
            (row for row in files if row.get("patch")),
            key=lambda row: (_is_test_path(row["filename"]),
                             not row["filename"].endswith(_CODE_SUFFIXES),
                             -row.get("changes", 0), row["filename"]),
        )
    else:
        candidates = [row for row in files if row["filename"] == focus["path"]]
    for row in candidates:
        found = _anchor(_hunks(row.get("patch")), focus["line"] if focus else None)
        if found is None:
            continue
        shown, old, old_count, new, new_count = _window(*found)
        text = "\n".join(shown)
        if len(text) > _MAX_EXCERPT_CHARS:
            raise ReviewRefused("excerpt-too-large")
        return {"path": row["filename"], "old_path": row.get("previous_filename", row["filename"]),
                "text": _public(text), "old": old, "old_count": old_count,
                "new": new, "new_count": new_count}
    raise ReviewRefused("focus-not-in-diff")


def _fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"~+", text)), default=0)
    return "~" * max(4, longest + 1)


def _change_lines(excerpt: Mapping, before: str, head: str) -> list[str]:
    if excerpt["new_count"]:
        path, sha, start, count = excerpt["path"], head, excerpt["new"], excerpt["new_count"]
    else:
        path, sha, start, count = excerpt["old_path"], before, excerpt["old"], excerpt["old_count"]
    end = start + count - 1
    url = f"{_WEB}/blob/{sha}/{quote(path)}#L{start}-L{end}"
    header = (f"@@ -{excerpt['old']},{excerpt['old_count']} "
              f"+{excerpt['new']},{excerpt['new_count']} @@")
    fence = _fence(excerpt["text"])
    return [f"**Key change** · [{_code(excerpt['path'])} L{start}–L{end}]({url})", "",
            fence + "diff", header, excerpt["text"], fence]


def _test_links(github, head: str, tests: list[dict]) -> list[str]:
    lines = []
    for row in tests:
        path, name = row["path"], row.get("name")
        try:
            entry = github.read_json(f"{_API}/contents/{quote(path, safe='/')}", {"ref": head})
            if entry.get("type") != "file" or entry.get("path") != path:
                raise ReviewRefused("test-not-found")
            source = base64.b64decode(entry["content"]).decode("utf-8")
        except (RuntimeError, KeyError, ValueError, AttributeError):
            raise ReviewRefused("test-not-found") from None
        url = f"{_WEB}/blob/{head}/{quote(path)}"
        if name is None:
            lines.append(f"- [{_code(path.rsplit('/', 1)[-1])}]({url})")
            continue
        defined = re.compile(rf"\s*(?:async\s+)?(?:def|function)\s+{re.escape(name)}\s*\(")
        number = next((i for i, text in enumerate(source.split("\n"), 1) if defined.match(text)), None)
        if number is None:
            raise ReviewRefused("test-not-found")
        lines.append(f"- [{_code(name)}]({url}#L{number}) in {_code(path.rsplit('/', 1)[-1])}")
    return lines


def _reviewed_catalog(files: list[dict], catalog: Mapping | None) -> Mapping:
    """The lesson catalogue, or nothing when this pull request itself changes it."""
    if any(_CATALOG_PATH in (row["filename"], row.get("previous_filename")) for row in files):
        return {}
    if catalog is None:
        from scripts.agent_os_notion_lessons_write.catalog import LESSONS
        return LESSONS
    return catalog


def _reviewed_lesson(catalog: Mapping, number: int) -> str | None:
    """The next-time text of a reviewed catalogue entry that cites this PR."""
    url = f"{_WEB}/pull/{number}"
    for _, entry in sorted(catalog.items()):
        values = entry["properties"]
        cited = [values.get("Source Link"), *str(values.get("Supporting Source Links", "")).split()]
        if url in (str(ref).rstrip(",;") for ref in cited) and values.get("What To Do Next Time"):
            return values["What To Do Next Time"]
    return None


def _is_independent(row: Mapping, author: str) -> bool:
    """A person with access to this repository, other than the author.

    Anyone can approve a pull request in a public repository, and a bot's
    approval is an automated result.
    """
    user = row.get("user") or {}
    return (bool(user.get("login")) and user["login"] != author and user.get("type") == "User"
            and row.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR"))


def _review_line(github, pull: Mapping, head: str) -> str:
    latest: dict[str, str] = {}
    author = pull["user"]["login"]
    for row in sorted(github.list_pull_reviews(pull["number"]), key=lambda r: r["id"]):
        if _is_independent(row, author) and row.get("commit_id") == head and row.get("state") in (
                "APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[row["user"]["login"]] = row["state"]
    verdicts = [f"{'approved' if state == 'APPROVED' else 'changes requested'} by {_code(login)}"
                for login, state in sorted(latest.items()) if state != "DISMISSED"]
    if not verdicts:
        return ("**Independent QA:** No independent review is recorded for this head. "
                "The automated results above are not a review.")
    return f"**Independent QA:** GitHub review at this head: {', '.join(verdicts)}."


def _lesson_lines(pr: int, head: str, value: dict | None) -> list[str]:
    """Show a candidate only; asking for approval stays with ``lesson_approval``."""
    if value is None:
        return []
    from scripts.agent_os_notion_lessons_write.lesson_approval import candidate_proposal

    try:
        if value.get("head_sha") != head:
            raise ValueError("lesson-head-mismatch")
        proposal = candidate_proposal(pr, value)
        if proposal is None:
            return ["**No lesson candidate:** the finding shows no reusable rule."]
        fields = [f"- **{name}:** {_literal(proposal.properties[name])}" for name in (
            "Lesson Learned", "What Happened", "What To Do Next Time", "Guardrail")]
    except Exception as exc:  # A lesson problem must never withhold the repair.
        reason = re.sub(r"[^a-z0-9-]", "", str(exc).lower())[:60] or "lesson-check-failed"
        return [f"**Lesson candidate:** could not be validated ({reason}), so none is shown."]
    return ["<details>", "<summary>Lesson candidate, for the owner to decide</summary>", "",
            *fields, "",
            "Not approved and not published. It does not block this repair. When the PR is "
            "Ready, the owner is asked separately with "
            f"`python -m scripts.agent_os_notion_lessons_write.lesson_approval --pr {pr} "
            "--finding <file>`.",
            "", "</details>"]


def build_review(github, finding: object, *, catalog: Mapping | None = None) -> str:
    """Render the comment for one exact head, or refuse with a finite reason."""
    finding = _validate(finding)
    pr, head = finding["pr"], finding["head_sha"]
    explanation = _literal(finding["explanation"].strip())
    pull = _current_pull(github, pr, head)
    base = pull["base"]["sha"]
    before = finding.get("before_sha") or base
    if before != base:
        commits = github.read_json(f"{_API}/pulls/{pr}/commits", {"per_page": "100"})
        if before not in {row["sha"] for row in commits} or before == head:
            raise ReviewRefused("before-commit-not-in-pr")
    test_jobs, snapshot = _verified_tests(github, pr, head, finding["tests"])
    files = _compare(github, before, head)
    excerpt = _excerpt(files, finding.get("focus"))
    from .pr_history_review import find_history, history_lines

    catalog = _reviewed_catalog(files if before == base else _compare(github, base, head), catalog)
    added = sum(row.get("additions", 0) for row in files)
    removed = sum(row.get("deletions", 0) for row in files)
    full = f"[Full PR diff at this head]({_WEB}/compare/{base}...{head})"
    if before != base:
        full = f"[This repair only]({_WEB}/compare/{before}...{head}) · {full}"
    return "\n".join([
        MARKER.format(head=head),
        f"### Repair review · `{head[:12]}`", "", explanation, "",
        *_change_lines(excerpt, before, head), "",
        f"{full} · this change: {len(files)} files, +{added} −{removed}", "",
        "**Supporting tests**", *_test_links(github, head, finding["tests"]), "",
        "**Results on this exact head**", *test_jobs, "",
        _review_line(github, pull, head), "",
        "<details>", "<summary>All workflow results</summary>", "",
        *_technical_ci_lines(snapshot, expected_head=head, expected_pr=pr), "", "</details>", "",
        *history_lines(find_history(github, pr=pr, base=before, head=head, files=files),
                       catalog), "",
        *_lesson_lines(pr, head, finding.get("lesson")),
    ]).rstrip() + "\n"


def _posted_ids(github, pr: int, marker: str) -> list[int]:
    return sorted(comment["id"] for comment in github.list_issue_comments(GITHUB_REPOSITORY, pr)
                  if str(comment.get("body", "")).startswith(marker)
                  and (comment.get("user") or {}).get("login") == DEFAULT_ALLOWED_ACTOR)


def publish_review(github, finding: object, *, catalog: Mapping | None = None) -> dict:
    """Post once per verified head. A rerun returns the existing comment.

    GitHub has no conditional create, so two simultaneous runs can both post. The
    later one reports the comment it duplicates.
    """
    body = build_review(github, finding, catalog=catalog)
    pr, head = finding["pr"], finding["head_sha"]
    marker = MARKER.format(head=head)
    existing = _posted_ids(github, pr, marker)
    if existing:
        return {"comment_id": existing[0], "deduplicated": True}
    _current_pull(github, pr, head)
    posted = github.post_issue_comment(GITHUB_REPOSITORY, pr, body)
    result = {"comment_id": posted, "deduplicated": False}
    try:
        first = min(_posted_ids(github, pr, marker), default=posted)
    except RuntimeError:  # The comment exists; only the duplicate check is missing.
        return result
    return result if first >= posted else {**result, "duplicate_of": first}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render or post the post-repair PR comment.")
    parser.add_argument("--finding", type=Path, required=True)
    parser.add_argument("--publish", action="store_true", help="post it; the default only prints")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        parser.exit(1, "No comment: GITHUB_TOKEN is not set.\n")
    github = github_reader(GITHUB_REPOSITORY, token)
    try:
        finding = json.loads(args.finding.read_text(encoding="utf-8"))
        if args.publish:
            print(json.dumps(publish_review(github, finding), sort_keys=True))
        else:
            sys.stdout.write(build_review(github, finding))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"No comment: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
