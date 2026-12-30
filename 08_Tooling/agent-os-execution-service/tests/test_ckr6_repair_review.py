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
        self.history = {SOURCE: [{"sha": "e" * 40}]}
        self.commit_pulls = {"e" * 40: [{
            "number": OLD_PR, "title": "fix: admit sufficient results",
            "merged_at": "2026-11-02T10:00:00Z", "base": {"ref": "main"}}]}
        self.reviews, self.comments, self.reads = [], [], []
        self.history_error = False
        self.contents = {TEST: TEST_SOURCE}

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
        if filename != "agent-os-ckr6-mutation-gate.yml":
            return {"workflow_runs": []}
        return {"workflow_runs": [self._run()]}

    def read_workflow_run(self, run_id):
        return self._run()

    def _run(self):
        return {"id": 81, "path": ".github/workflows/agent-os-ckr6-mutation-gate.yml",
                "head_sha": HEAD, "event": "pull_request", "repository": {"full_name": REPO},
                "run_attempt": 1, "status": "completed", "conclusion": "success",
                "pull_requests": [{"number": PR, "head": {"sha": HEAD}}]}

    def list_run_jobs(self, run_id):
        return [dict(row) for row in self.jobs]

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
    world.jobs.append(job(5, "Run aggregate validation"))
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
    assert "No reviewed lesson cites it, so none is claimed." in body


def test_history_quotes_a_reviewed_lesson_that_cites_the_pr():
    catalog = {"entry": {"properties": {
        "Source Link": f"{BASE_URL}/pull/{OLD_PR}",
        "What To Do Next Time": "Admit only statuses the contract names."}}}
    body = build(catalog=catalog)
    assert "Admit only statuses the contract names." in body.replace("&#32;", " ")
    assert "No reviewed lesson cites it" not in body


def test_history_commit_lookups_are_bounded():
    world = World()
    paths = [SOURCE, "pkg/b.py", "pkg/c.py", "pkg/d.py"]
    world.files += [{"filename": path, "status": "modified", "patch": PATCH,
                     "additions": 1, "deletions": 1, "changes": 2} for path in paths[1:]]
    # Commits with no merged PR never reach the listing cap, so only the lookup cap stops them.
    world.history = {path: [{"sha": f"{n:040x}"} for n in range(i * 5, i * 5 + 5)]
                     for i, path in enumerate(paths)}
    world.commit_pulls = {}
    build(world, focus={"path": SOURCE, "line": 13})
    lookups = [r for r in world.reads if "/commits/" in str(r[0])]
    listed = [r[1]["path"] for r in world.reads if str(r[0]).endswith("/commits") and "path" in r[1]]
    assert len(lookups) == 6
    assert listed == paths[:3]


def test_history_lists_at_most_three_pull_requests():
    world = World()
    world.history = {SOURCE: [{"sha": f"{n:040x}"} for n in range(5)]}
    world.commit_pulls = {f"{n:040x}": [{
        "number": 100 + n, "title": "change", "merged_at": "2026-11-02T10:00:00Z",
        "base": {"ref": "main"}}] for n in range(5)}
    assert len(re.findall(r"^- \[#\d+\]", build(world), re.M)) == 3


def test_unreadable_history_is_reported_as_unread_not_as_none():
    world = World()
    world.history_error = True
    body = build(world)
    assert "could not be read" in body
    assert "No earlier merged pull request" not in body


def approval(login, state, commit=HEAD, number=1):
    return {"id": number, "user": {"login": login}, "state": state, "commit_id": commit}


@pytest.mark.parametrize("reviews", [
    [], [approval("reviewer", "APPROVED", EARLIER)], [approval("author", "APPROVED")],
    [approval("reviewer", "COMMENTED")],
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
