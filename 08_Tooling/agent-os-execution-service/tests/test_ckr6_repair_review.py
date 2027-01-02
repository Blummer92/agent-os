"""The post-repair comment shows only what GitHub can prove about one head.

GitHub is an in-memory fake at the transport boundary. Nothing here is evidence
of a hosted run or a posted comment.
"""
import base64
import re

import pytest

from agent_os_execution_service import ckr6_repair_review as review
from scripts.agent_os_notion_lessons_write import lesson_approval as la

REPO = "Blummer92/agent-os"
BASE_URL = f"https://github.com/{REPO}"
PR, OLD_PR = 4600, 4100
HEAD, BASE, EARLIER, FIX = "a" * 40, "b" * 40, "c" * 40, "d" * 40
SOURCE = "pkg/admission.py"
TEST = "08_Tooling/agent-os-execution-service/tests/test_admission.py"
PATCH = """@@ -10,6 +10,8 @@ def admit(result):
     status = result["status"]
     if status == "sufficient":
         return True
-    return False
+    if status == "not-needed":
+        return True
+    return False
     # trailing context
     # more context"""
TEST_SOURCE = "import pytest\n\n\ndef test_not_needed_is_admitted():\n    assert True\n"
EXACT_ID = "CKR6 exact-ID full-suite baseline comparison"
FOCUSED = "CKR6 focused independent QA (exact head)"
PLAN = "Run validation plan"
AGGREGATE = "Run aggregate validation"
GATE_FILE, VALIDATION_FILE = "agent-os-ckr6-mutation-gate.yml", "agent-os-validation.yml"


def old_pull(number, head="1" * 40, title="fix: admit sufficient results",
             merged_at="2026-11-02T10:00:00Z", base="main"):
    """One row of GitHub's commit-to-pull-request listing."""
    return {"number": number, "title": title, "merged_at": merged_at, "updated_at": "2026-11-02T10:00:00Z",
            "merge_commit_sha": "2" * 40, "head": {"sha": head}, "base": {"ref": base}}


def job(number, name, conclusion="success"):
    return {"id": number, "run_id": 81, "run_attempt": 1, "head_sha": HEAD,
            "status": "completed", "conclusion": conclusion, "name": name}


class World:
    def __init__(self):
        self.pull = {"number": PR, "state": "open", "draft": True, "head": {"sha": HEAD},
                     "base": {"sha": BASE, "ref": "main"}, "user": {"login": "author"}}
        self.files = [
            {"filename": SOURCE, "status": "modified", "patch": PATCH,
             "additions": 3, "deletions": 1, "changes": 4},
            {"filename": TEST, "status": "added", "patch": "@@ -0,0 +1,2 @@\n+a\n+b",
             "additions": 2, "deletions": 0, "changes": 2},
        ]
        self.jobs = [job(1, EXACT_ID), job(2, FOCUSED),
                     job(3, "CKR6 full-suite (candidate shard 0)"),
                     job(4, "CKR6 full-suite (candidate shard 1)")]
        # A Draft PR: the plan runs and the aggregate job is skipped.
        self.validation_jobs = [job(20, PLAN), job(21, "aggregate-name-expression", "skipped")]
        self.unreadable_workflows = set()
        self.history = {SOURCE: [{"sha": "e" * 40}]}
        self.commit_pulls = {"e" * 40: [old_pull(OLD_PR)]}
        self.previous_files = {OLD_PR: [
            {"filename": SOURCE, "status": "modified", "patch": "@@ -1 +1,2 @@\n context\n+x"}]}
        self.sources = {}
        self.reviews, self.comments, self.reads = [], [], []
        self.history_error = False
        self.contents = {TEST: TEST_SOURCE, SOURCE: "status = 1\n"}

    def read_pull(self, number):
        assert number == PR
        return dict(self.pull)

    def read_base_comparison(self, base, head):
        self.reads.append(("compare", base, head))
        return {"status": "ahead", "files": self.files}

    def read_json(self, path, params):
        self.reads.append((path, dict(params or {})))
        root = f"/repos/{REPO}"
        if path == f"{root}/pulls/{PR}/commits":
            return [{"sha": EARLIER}, {"sha": HEAD}]
        files = re.fullmatch(f"{root}/pulls/([0-9]+)/files\\?per_page=([0-9]+)&page=([0-9]+)", path)
        if files:
            number, size, page = map(int, files.groups())
            return self.previous_files[number][(page - 1) * size:page * size]
        if path.startswith(f"{root}/contents/"):
            source = self.sources.get((path.split("/contents/")[1], (params or {}).get("ref")))
            if source is not None:
                return {"type": "file", "path": path.split("/contents/")[1], "encoding": "base64",
                        "content": base64.b64encode(source.encode()).decode()}
        if path.startswith(f"{root}/contents/") and path.split("/contents/")[1] in self.contents:
            name = path.split("/contents/")[1]
            return {"type": "file", "path": name, "encoding": "base64",
                    "content": base64.b64encode(self.contents[name].encode()).decode()}
        if path == f"{root}/commits":
            if self.history_error:
                raise RuntimeError("unavailable")
            return self.history.get(params["path"], [])
        match = re.fullmatch(f"{root}/commits/([0-9a-f]{{40}})/pulls", path)
        if match:
            return self.commit_pulls.get(match.group(1), [])
        raise RuntimeError("not found")

    def list_pull_reviews(self, number):
        return list(self.reviews)

    def list_workflow_runs(self, filename, params):
        if filename in self.unreadable_workflows:
            raise RuntimeError("github-timeout")
        return {"workflow_runs": [self._run() if filename == GATE_FILE else self._validation_run()]}

    def read_workflow_run(self, run_id):
        return self._run() if run_id == "81" else self._validation_run()

    def _validation_run(self):
        return {**self._run(), "id": 82, "path": f".github/workflows/{VALIDATION_FILE}"}

    def _run(self):
        return {"id": 81, "path": ".github/workflows/agent-os-ckr6-mutation-gate.yml",
                "head_sha": HEAD, "event": "pull_request", "repository": {"full_name": REPO},
                "run_attempt": 1, "status": "completed", "conclusion": "success",
                "pull_requests": [{"number": PR, "head": {"sha": HEAD}}]}

    def list_run_jobs(self, run_id):
        if run_id == "81":
            return [dict(row) for row in self.jobs]
        return [{**row, "run_id": 82} for row in self.validation_jobs]

    def list_issue_comments(self, repository, number):
        return list(self.comments)

    def post_issue_comment(self, repository, number, body):
        self.comments.append({"id": 900 + len(self.comments), "body": body,
                              "user": {"login": "Blummer92"}})
        return self.comments[-1]["id"]


def finding(**changes):
    value = {"pr": PR, "head_sha": HEAD,
             "explanation": "A completed search with no lesson now lets work continue.",
             "tests": [{"path": TEST, "name": "test_not_needed_is_admitted"}]}
    value.update(changes)
    return value


def build(world=None, catalog=None, **changes):
    return review.build_review(world or World(), finding(**changes), catalog=catalog or {})


def diff_block(body):
    return re.search(r"^~{4,}diff\n(.*?)\n~{4,}$", body, re.S | re.M).group(1)


def test_comment_shows_the_real_change_with_exact_head_links():
    body = build()
    assert "A completed search with no lesson now lets work continue." in body
    header, excerpt = diff_block(body).split("\n", 1)
    assert excerpt in PATCH and "-    return False\n+    if status" in excerpt
    assert header == "@@ -11,5 +11,7 @@"
    assert f"{BASE_URL}/blob/{HEAD}/{SOURCE}#L11-L17" in body
    assert f"{BASE_URL}/blob/{HEAD}/{TEST}#L4" in body
    assert f"{BASE_URL}/compare/{BASE}...{HEAD}" in body


def test_large_change_is_cut_to_a_small_verbatim_window_around_the_focus():
    world = World()
    patch = "@@ -0,0 +1,200 @@\n" + "\n".join(f"+line {n}" for n in range(1, 201))
    world.files[0].update(patch=patch, additions=200, changes=200)
    body = build(world, focus={"path": SOURCE, "line": 120})
    excerpt = diff_block(body).split("\n", 1)[1]
    assert excerpt in patch and "+line 120" in excerpt
    assert 5 <= len(excerpt.splitlines()) <= 15
    assert f"{SOURCE}#L" in body and "+line 1\n" not in body


@pytest.mark.parametrize("status,patch,header", [
    ("added", "@@ -0,0 +1,2 @@\n+first = 1\n+second = 2", "@@ -0,0 +1,2 @@"),
    ("removed", "@@ -1,2 +0,0 @@\n-first = 1\n-second = 2", "@@ -1,2 +0,0 @@"),
    # Without context an empty side names the line before the change.
    ("modified", "@@ -4,0 +5,1 @@\n+first = 1", "@@ -4,0 +5,1 @@"),
    ("modified", "@@ -5,1 +4,0 @@\n-first = 1", "@@ -5,1 +4,0 @@"),
])
def test_the_hunk_header_is_the_one_github_returned(status, patch, header):
    world = World()
    world.files = [{"filename": SOURCE, "status": status, "patch": patch,
                    "additions": 1, "deletions": 1, "changes": 2}]
    assert diff_block(build(world)) == header + "\n" + patch.split("\n", 1)[1]


def test_a_window_inside_a_long_addition_names_the_line_before_it():
    world = World()
    added = "\n".join(f"+line {n}" for n in range(1, 41))
    world.files[0].update(patch=f"@@ -10,2 +10,42 @@\n before\n{added}\n after")
    header = diff_block(build(world, focus={"path": SOURCE, "line": 40})).split("\n")[0]
    assert re.fullmatch(r"@@ -10,0 \+\d+,\d+ @@", header)


def test_focus_outside_the_diff_is_refused():
    with pytest.raises(review.ReviewRefused, match="focus-not-in-diff"):
        build(focus={"path": SOURCE, "line": 500})


@pytest.mark.parametrize("jobs", [
    [],
    [job(2, FOCUSED)],
    [job(1, EXACT_ID, "failure")],
    [job(1, EXACT_ID), job(3, "CKR6 full-suite (candidate shard 0)", "failure")],
])
def test_repair_without_passing_exact_head_suite_is_not_published(jobs):
    world = World()
    world.jobs = jobs
    with pytest.raises(review.ReviewRefused, match="repair-not-verified"):
        review.publish_review(world, finding(), catalog={})
    assert world.comments == []


@pytest.mark.parametrize("failing", [PLAN, "Run frontend checks"])
@pytest.mark.parametrize("conclusion", ["failure", None])
def test_a_repair_is_not_verified_until_every_validation_job_passes(failing, conclusion):
    world = World()
    status = "completed" if conclusion else "in_progress"
    world.validation_jobs = [{**job(20, failing, conclusion), "status": status}]
    with pytest.raises(review.ReviewRefused, match="repair-not-verified"):
        review.publish_review(world, finding(), catalog={})
    assert world.comments == []


@pytest.mark.parametrize("workflow", [GATE_FILE, VALIDATION_FILE])
def test_a_repair_is_not_verified_when_a_test_workflow_cannot_be_read(workflow):
    world = World()
    world.validation_jobs = [job(5, AGGREGATE)]
    build(world)  # Readable, this head is verified.
    world.unreadable_workflows = {workflow}
    with pytest.raises(review.ReviewRefused, match="repair-not-verified"):
        review.publish_review(world, finding(), catalog={})
    assert world.comments == []


def test_a_baseline_comparison_is_not_presented_as_proof_that_a_named_test_passed():
    limit = "does not prove that each named test passed"
    assert limit in build()
    world = World()
    world.validation_jobs = [job(5, AGGREGATE)]
    assert limit not in build(world)


def test_test_results_name_the_jobs_and_link_them():
    body = build()
    assert f"[{EXACT_ID}]({BASE_URL}/actions/runs/81/job/1): success" in body
    assert "execution-service suite, no new failures against the base" in body
    # A shard job also succeeds with failing tests, so it is never called passed.
    assert "candidate shards: 2 of 2 completed" in body and "2 of 2 passed" not in body


def test_a_test_outside_the_suite_that_ran_is_not_called_verified():
    outside = "tests/test_scripts.py"
    world = World()
    world.contents[outside] = TEST_SOURCE
    named = [{"path": outside, "name": "test_not_needed_is_admitted"}]
    with pytest.raises(review.ReviewRefused, match="tests-not-covered-on-this-head"):
        build(world, tests=named)
    world.validation_jobs = [job(5, AGGREGATE)]
    assert "test_scripts.py" in build(world, tests=named)


def test_stale_head_is_refused():
    with pytest.raises(review.ReviewRefused, match="head-is-stale"):
        build(head_sha=EARLIER)


def test_a_named_test_that_is_not_in_the_file_is_refused():
    with pytest.raises(review.ReviewRefused, match="test-not-found"):
        build(tests=[{"path": TEST, "name": "test_that_was_never_written"}])


@pytest.mark.parametrize("secret", [
    "owner@example.com", "/Users/someone/project", "https://www.notion.so/abc",
    "ghp_" + "A" * 30, "<!-- agent-os-ckr6-result:v1 -->",
    "https://team.notion" + ".site/Private-Page-abc123", "https://notion" + ".so/abc",
    "https://docs.google" + ".com/document/d/1AbCdEfGhIjKl/edit",
    "https://docs.google" + ".com/spreadsheets/u/0/d/1AbCdEfGhIjKl",
    "https://drive.google" + ".com/drive/folders/1AbCdEfGhIjKl",
    "C:\\Users\\someone\\project", "AIza" + "A" * 35,
])
def test_private_or_machine_text_in_the_change_is_never_published(secret):
    world = World()
    world.files[0]["patch"] = PATCH.replace('status == "not-needed"', secret)
    with pytest.raises(review.ReviewRefused, match="unsafe-public-text"):
        build(world)


@pytest.mark.parametrize("ordinary", [
    "@pytest.mark.parametrize('case', CASES)",
    "task-start-connector-calls-are-bounded",
    "https://api.notion.com/v1/pages",
    "/home/runner/work/agent-os",
    "https://www.notion.so",
    "mynotion.site/page",
    "https://docs.google.com/document/create",
    "<!-- rendered by the docs build -->",
])
def test_ordinary_code_is_not_mistaken_for_private_text(ordinary):
    world = World()
    world.files[0]["patch"] = PATCH.replace('status == "not-needed":', ordinary).replace(
        "+    if ", "+")
    assert ordinary in diff_block(build(world))


def test_history_ignores_shared_documentation_files():
    world = World()
    world.files.append({"filename": "pkg/GUIDE.md", "status": "modified", "patch": PATCH,
                        "additions": 1, "deletions": 1, "changes": 2})
    build(world, focus={"path": SOURCE, "line": 13})
    paths = [r[1]["path"] for r in world.reads if str(r[0]).endswith("/commits") and "path" in r[1]]
    assert paths == [SOURCE]


def test_private_text_in_the_explanation_is_refused():
    with pytest.raises(review.ReviewRefused, match="unsafe-public-text"):
        build(explanation="Ask owner@example.com about this repair.")


def test_history_without_a_reviewed_lesson_claims_no_lesson():
    body = build()
    assert f"[#{OLD_PR}]({BASE_URL}/pull/{OLD_PR})" in body
    assert "no shared lines or functions" in body
    assert "Reviewed lesson" not in body


def test_history_quotes_a_reviewed_lesson_that_cites_the_pr():
    catalog = {"entry": {"properties": {
        "Source Link": f"{BASE_URL}/pull/{OLD_PR}",
        "What To Do Next Time": "Admit only statuses the contract names."}}}
    body = build(catalog=catalog)
    assert "Admit only statuses the contract names." in body.replace("&#32;", " ")
    assert "Reviewed lesson citing" in body


def test_a_lesson_is_not_called_reviewed_when_this_pr_changes_the_catalogue():
    catalog = {"entry": {"properties": {
        "Source Link": f"{BASE_URL}/pull/{OLD_PR}",
        "What To Do Next Time": "Admit only statuses the contract names."}}}
    world = World()
    world.files.append({"filename": "scripts/agent_os_notion_lessons_write/catalog.py",
                        "status": "modified", "patch": "@@ -1 +1,2 @@\n a\n+b",
                        "additions": 1, "deletions": 0, "changes": 1})
    assert "Reviewed lesson" not in build(world, catalog=catalog,
                                          focus={"path": SOURCE, "line": 13})


def test_a_catalogue_change_before_the_repair_commit_still_counts():
    catalog = {"entry": {"properties": {
        "Source Link": f"{BASE_URL}/pull/{OLD_PR}",
        "What To Do Next Time": "Admit only statuses the contract names."}}}
    world = World()
    whole = [*world.files, {"filename": "scripts/agent_os_notion_lessons_write/catalog.py"}]
    world.read_base_comparison = lambda before, head: {
        "files": whole if before == BASE else world.files}
    assert "Reviewed lesson" not in build(world, catalog=catalog, before_sha=EARLIER)


def test_unreadable_history_is_reported_as_unread_not_as_none():
    world = World()
    world.history_error = True
    body = build(world)
    assert "could not be read" in body
    assert "No earlier merged pull request" not in body


def approval(login, state, commit=HEAD, number=1, association="COLLABORATOR", kind="User"):
    return {"id": number, "user": {"login": login, "type": kind}, "state": state,
            "commit_id": commit, "author_association": association}


@pytest.mark.parametrize("reviews", [
    [], [approval("reviewer", "APPROVED", EARLIER)], [approval("author", "APPROVED")],
    [approval("reviewer", "COMMENTED")],
    [approval("passer-by", "APPROVED", association="NONE")],
    [approval("passer-by", "APPROVED", association="CONTRIBUTOR")],
    [approval("checker[bot]", "APPROVED", kind="Bot")],
    [approval("reviewer", "APPROVED", number=1), approval("reviewer", "DISMISSED", number=2)],
])
def test_no_independent_review_is_claimed_without_one_at_this_head(reviews):
    world = World()
    world.reviews = reviews
    assert "No independent review is recorded for this head." in build(world)


def test_an_independent_review_at_this_head_is_reported():
    world = World()
    world.reviews = [approval("reviewer", "CHANGES_REQUESTED")]
    assert "changes requested by `reviewer`" in build(world)


def lesson(**changes):
    value = {
        "head_sha": HEAD,
        "candidate": {
            "source_reference": f"{BASE_URL}/pull/{PR}", "signal": "substantive-review-finding",
            "failure_signature": "missing-lesson-reported-as-failure", "ecosystem": "python",
            "capability_kind": "quality-assurance",
            "lesson_summary": "A missing lesson is not a failed read",
            "what_happened": "Work stopped although a complete search found no lesson.",
            "severity": "medium", "owner_agent": "qa",
            "canonical_github_refs": [f"{BASE_URL}/pull/{PR}"],
            "evidence_refs": [f"{BASE_URL}/pull/{PR}#issuecomment-1"],
            "what_to_do_next_time": "Admit a verified no-match and keep failures blocking.",
            "guardrail": "Test a completed empty read beside a failed read.",
            "reusable_rule_proven": True,
        },
        "metadata": {"Area": "Testing",
                     "Supporting Cases": "Apply when an admission gate reads an advisory source"},
        "evidence": {
            "finding": "A completed empty search blocked the work.",
            "finding_url": f"{BASE_URL}/pull/{PR}#issuecomment-1",
            "fix": "A verified no-match admits.", "fix_commit": FIX,
            "verification": "The test failed before the fix and passes after it.",
            "verification_url": f"{BASE_URL}/actions/runs/81",
        },
    }
    value.update(changes)
    return value


@pytest.fixture
def pr_commits(monkeypatch):
    monkeypatch.setattr(la, "_pages", lambda path: [{"sha": FIX}])


def test_a_lesson_candidate_is_shown_as_unapproved(pr_commits):
    body = build(lesson=lesson())
    text = body.replace("&#32;", " ")
    assert "Lesson candidate" in body and "Admit a verified no-match" in text
    assert "Not approved and not published" in body and "does not block this repair" in body
    assert la.MARKER not in body and not re.search(r"^/agent-os ", body, re.M)


def test_a_finding_with_no_reusable_rule_offers_no_candidate(pr_commits):
    value = lesson()
    value["candidate"]["reusable_rule_proven"] = False
    body = build(lesson=value)
    assert "No lesson candidate" in body and "Admit a verified no-match" not in body


def test_an_invalid_candidate_never_blocks_the_repair_comment(pr_commits):
    value = lesson()
    value["evidence"]["fix_commit"] = "9" * 40
    body = build(lesson=value)
    assert "could not be validated (lesson-evidence-invalid)" in body
    assert diff_block(body)


def test_rerunning_for_the_same_head_posts_one_comment():
    world = World()
    first = review.publish_review(world, finding(), catalog={})
    again = review.publish_review(world, finding(), catalog={})
    assert len(world.comments) == 1
    assert again == {"comment_id": first["comment_id"], "deduplicated": True}


def test_two_simultaneous_publishers_are_reported_as_a_duplicate():
    world = World()
    listed = world.list_issue_comments

    def racing(repository, number):
        rows = listed(repository, number)
        world.list_issue_comments = listed
        review.publish_review(world, finding(), catalog={})  # The other publisher wins.
        return rows

    world.list_issue_comments = racing
    result = review.publish_review(world, finding(), catalog={})
    assert result == {"comment_id": 901, "deduplicated": False, "duplicate_of": 900}


def test_a_posted_comment_is_reported_even_if_the_duplicate_check_fails():
    world = World()
    listed = world.list_issue_comments

    def once(repository, number):
        world.list_issue_comments = unavailable
        return listed(repository, number)

    def unavailable(repository, number):
        raise RuntimeError("github-timeout")

    world.list_issue_comments = once
    assert review.publish_review(world, finding(), catalog={}) == {
        "comment_id": 900, "deduplicated": False}


def test_a_head_that_moves_before_posting_is_not_published():
    world = World()
    world.list_issue_comments = lambda *_: world.pull.update(head={"sha": EARLIER}) or []
    with pytest.raises(review.ReviewRefused, match="head-is-stale"):
        review.publish_review(world, finding(), catalog={})
    assert world.comments == []


def test_an_earlier_head_of_the_pr_can_be_the_before_side():
    world = World()
    body = build(world, before_sha=EARLIER)
    assert ("compare", EARLIER, HEAD) in world.reads
    assert f"{BASE_URL}/compare/{EARLIER}...{HEAD}" in body
    assert f"{BASE_URL}/compare/{BASE}...{HEAD}" in body


def test_a_before_commit_from_outside_the_pr_is_refused():
    with pytest.raises(review.ReviewRefused, match="before-commit-not-in-pr"):
        build(before_sha="9" * 40)
