"""Related-history review of a normal pull request.

GitHub is an in-memory fake at the transport boundary. Nothing here is evidence
of a hosted run or a posted comment.
"""
from pathlib import Path

import pytest
import yaml

from agent_os_execution_service import pr_history_review as history
from test_ckr6_repair_review import (
    BASE, BASE_URL, EXACT_ID, HEAD, OLD_PR, PR, SOURCE, World, job, old_pull,
)

OLD_HEAD = "1" * 40
REWRITTEN = '    if status == "sufficient" and result["selected"]:'
CURRENT = f"""@@ -10,4 +10,4 @@ def admit(result):
     status = result["status"]
-{REWRITTEN}
+    if status in ("sufficient", "not-needed") and result["selected"]:
         return True
     # trailing context"""
UNRELATED = """@@ -1,2 +1,3 @@
 import json
+from collections.abc import Mapping
 import re"""
EARLIER_PATCH = f"""@@ -9,2 +9,5 @@ def admit(result):
 def admit(result):
     status = result["status"]
+{REWRITTEN}
+        return True
+    # trailing context"""


def source(*body, first_line=9):
    return "\n" * (first_line - 1) + "\n".join(body) + "\n"


HEAD_SOURCE = source(
    "def admit(result):", '    status = result["status"]',
    '    if status in ("sufficient", "not-needed") and result["selected"]:',
    "        return True", "    # trailing context")
OLD_SOURCE = source(
    "def admit(result):", '    status = result["status"]', REWRITTEN,
    "        return True", "    # trailing context")


def world(current=CURRENT, earlier=EARLIER_PATCH):
    value = World()
    value.files = [{"filename": SOURCE, "status": "modified", "patch": current,
                    "additions": 1, "deletions": 1, "changes": 2}]
    value.previous_files = {OLD_PR: [{"filename": SOURCE, "status": "modified", "patch": earlier}]}
    value.commit_pulls = {"e" * 40: [old_pull(OLD_PR, head=OLD_HEAD)]}
    value.sources = {(SOURCE, HEAD): HEAD_SOURCE, (SOURCE, OLD_HEAD): OLD_SOURCE}
    return value


def find(value):
    return history.find_history(value, pr=PR, base=BASE, head=HEAD, files=value.files)


def review(value, **options):
    return history.build_history_review(value, pr=PR, head=HEAD, catalog={}, **options)


def test_a_rewritten_line_is_traced_to_the_pull_request_that_added_it():
    result = find(world())
    [finding] = result["findings"]
    assert finding["number"] == OLD_PR
    assert finding["lines"] == [REWRITTEN]
    assert finding["definitions"] == ["admit"]
    excerpt = finding["excerpt"]
    assert excerpt["text"] in EARLIER_PATCH and excerpt["text"].startswith("+" + REWRITTEN)
    assert (excerpt["start"], excerpt["end"], excerpt["sha"]) == (11, 13, OLD_HEAD)


def test_a_shared_function_is_reported_without_a_shared_line():
    earlier = """@@ -10,2 +10,3 @@ def admit(result):
     status = result["status"]
+    record_admission_attempt(status)
     return True"""
    value = world(earlier=earlier)
    value.sources[(SOURCE, OLD_HEAD)] = source(
        "def admit(result):", '    status = result["status"]',
        "    record_admission_attempt(status)", "    return True")
    [finding] = find(value)["findings"]
    assert finding["lines"] == [] and finding["definitions"] == ["admit"]


def test_sharing_only_a_file_is_not_a_finding():
    value = world(earlier=UNRELATED)
    value.sources[(SOURCE, OLD_HEAD)] = "import json\nfrom collections.abc import Mapping\nimport re\n"
    result = find(value)
    assert result["findings"] == [] and result["file_only"] == [OLD_PR]


@pytest.mark.parametrize("generic", [
    "    return False", "import os", "from collections.abc import Mapping, Sequence",
    "    # a long comment that many files could easily contain",
])
def test_a_generic_line_is_not_evidence(generic):
    current = f"@@ -1,2 +1,1 @@\n context\n-{generic}"
    earlier = f"@@ -1,1 +1,2 @@\n context\n+{generic}"
    value = world(current=current, earlier=earlier)
    value.sources = {(SOURCE, HEAD): "context\n", (SOURCE, OLD_HEAD): "context\n"}
    assert find(value)["findings"] == []


def test_an_earlier_pull_request_with_many_files_is_read_completely():
    value = world()
    others = [{"filename": f"pkg/other_{n}.py", "status": "added", "patch": "@@ -0,0 +1 @@\n+x"}
              for n in range(45)]
    value.previous_files[OLD_PR] = others + value.previous_files[OLD_PR]
    assert [row["number"] for row in find(value)["findings"]] == [OLD_PR]
    assert any("page=2" in str(read[0]) for read in value.reads)


@pytest.mark.parametrize("number,fields", [
    (PR, {}), (41, {"merged_at": None}), (42, {"base": "release"}),
])
def test_only_other_pull_requests_merged_into_main_are_considered(number, fields):
    value = world()
    value.commit_pulls = {"e" * 40: [old_pull(number, head=OLD_HEAD, **fields)]}
    value.previous_files = {number: value.previous_files[OLD_PR]}
    result = find(value)
    assert result["state"] == "read" and result["examined"] == 0
    assert result["findings"] == [] and result["file_only"] == []


def test_commit_lookups_are_bounded():
    value = world()
    value.history = {SOURCE: [{"sha": f"{n:040x}"} for n in range(40)]}
    value.commit_pulls = {}  # Nothing fills the candidate list, so only this cap stops them.
    assert find(value)["state"] == "read"
    assert sum("/commits/" in str(read[0]) for read in value.reads) == 20


def test_candidate_pull_requests_are_bounded():
    value = world()
    value.commit_pulls = {"e" * 40: [old_pull(100 + n) for n in range(12)]}
    value.previous_files = {100 + n: [{"filename": "x.py", "status": "added", "patch": None}]
                            for n in range(12)}
    assert find(value)["examined"] == 8


def test_unmerged_pull_requests_do_not_use_up_candidate_slots():
    value = world()
    value.commit_pulls = {"e" * 40: [old_pull(100 + n, merged_at=None) for n in range(9)]
                                    + [old_pull(OLD_PR, head=OLD_HEAD)]}
    assert [row["number"] for row in find(value)["findings"]] == [OLD_PR]


def test_at_most_three_earlier_pull_requests_are_described():
    value = world()
    value.history = {SOURCE: [{"sha": f"{n:040x}"} for n in range(5)]}
    value.commit_pulls = {f"{n:040x}": [old_pull(100 + n, head=OLD_HEAD)] for n in range(5)}
    value.previous_files = {
        100 + n: [{"filename": SOURCE, "status": "modified", "patch": EARLIER_PATCH}]
        for n in range(5)}
    assert len(find(value)["findings"]) == 5
    assert review(value).count("removes or rewrites 1 line") == 3


def test_unreadable_history_is_unavailable_not_empty():
    value = world()
    value.history_error = True
    assert find(value)["state"] == "unavailable"


def test_the_review_shows_the_change_with_history_not_the_first_one():
    current = f"""@@ -1,2 +1,2 @@
 import json
-import re
+import os
{CURRENT}"""
    body = review(world(current=current))
    shown = body.split("**What earlier pull requests show**")[0]
    assert f"-{REWRITTEN}" in shown and "+import os" not in shown


def test_the_review_shows_the_earlier_code_and_links_it():
    body = review(world())
    assert body.startswith(f"<!-- agent-os-pr-history:v1 head={HEAD} -->")
    assert f"[#{OLD_PR}]({BASE_URL}/pull/{OLD_PR})" in body
    assert "removes or rewrites 1 line that pull request added" in body
    assert f"{BASE_URL}/blob/{OLD_HEAD}/{SOURCE}#L11-L13" in body
    assert f"+{REWRITTEN}" in body and "`admit`" in body
    assert f"{BASE_URL}/compare/{BASE}...{HEAD}" in body
    assert "does not show that an earlier change or lesson applies" in body
    assert "selects no lesson" in body


@pytest.mark.parametrize("changes,expected", [
    ({}, "Tests passed on this exact head."),
    ({"status": "in_progress", "conclusion": None}, "Tests on this head have not finished."),
    ({"conclusion": "failure"}, "Tests failed on this head."),
])
def test_the_review_reports_what_the_tests_on_this_head_show(changes, expected):
    value = world()
    value.jobs = [{**job(1, EXACT_ID), **changes}]
    body = review(value)
    assert expected in body
    assert ("Tests passed on this exact head." in body) is (not changes)


def test_no_comment_is_written_without_code_evidence():
    value = world(earlier=UNRELATED)
    value.sources[(SOURCE, OLD_HEAD)] = "import json\n"
    assert review(value) is None


def test_private_text_in_an_earlier_pull_request_is_withheld():
    earlier = EARLIER_PATCH + '\n+    notify("owner@example.com")'
    body = review(world(earlier=earlier))
    assert "owner@example.com" not in body
    assert f"[#{OLD_PR}]" in body and "excerpt withheld" in body


class Writes:
    def __init__(self, value):
        self.value, self.calls = value, []

    def __call__(self, method, path, body):
        self.calls.append((method, path))
        if method == "POST":
            self.value.comments.append(
                {"id": 901, "body": body, "user": {"login": "github-actions[bot]"}})
        return 901


def publish(value, writes):
    return history.publish_history_review(value, writes, pr=PR, head=HEAD, catalog={})


def test_one_comment_is_created_and_then_updated():
    value = world()
    writes = Writes(value)
    assert publish(value, writes)["action"] == "created"
    assert publish(value, writes)["action"] == "unchanged"
    value.jobs = [{**job(1, EXACT_ID), "conclusion": "failure"}]
    assert publish(value, writes)["action"] == "updated"
    assert writes.calls == [("POST", f"/repos/Blummer92/agent-os/issues/{PR}/comments"),
                            ("PATCH", "/repos/Blummer92/agent-os/issues/comments/901")]


def test_a_comment_written_by_someone_else_is_never_edited():
    value = world()
    value.comments = [{"id": 5, "body": f"<!-- agent-os-pr-history:v1 head={HEAD} -->",
                       "user": {"login": "someone-else"}}]
    writes = Writes(value)
    assert publish(value, writes)["action"] == "created"
    assert writes.calls[0][0] == "POST"


def test_an_old_comment_is_cleared_when_the_new_head_has_no_evidence():
    value = world(earlier=UNRELATED)
    value.sources[(SOURCE, OLD_HEAD)] = "import json\n"
    value.comments = [{"id": 901, "body": "<!-- agent-os-pr-history:v1 head=old -->",
                       "user": {"login": "github-actions[bot]"}}]
    writes = Writes(value)
    assert publish(value, writes)["action"] == "updated"
    assert writes.calls == [("PATCH", "/repos/Blummer92/agent-os/issues/comments/901")]


def test_a_stale_head_writes_nothing():
    value = world()
    value.pull["head"] = {"sha": "f" * 40}
    writes = Writes(value)
    assert publish(value, writes) == {"action": "stale-head"}
    assert writes.calls == []


def test_waiting_ends_when_the_test_runs_complete():
    value = world()
    states = iter(["in_progress", "in_progress", "completed"])
    original = value._run

    def run():
        status = state[0]
        return {**original(), "status": status,
                "conclusion": "success" if status == "completed" else None}

    state, naps = [next(states)], []

    def sleep(seconds):
        naps.append(seconds)
        state[0] = next(states)

    value._run = run
    assert history.wait_for_tests(value, PR, HEAD, minutes=30, sleep=sleep, clock=lambda: 0.0)
    assert len(naps) >= 1


def test_waiting_gives_up_at_the_deadline():
    value = world()
    original = value._run
    value._run = lambda: {**original(), "status": "in_progress", "conclusion": None}
    ticks = iter(range(0, 10_000, 600))
    assert not history.wait_for_tests(
        value, PR, HEAD, minutes=30, sleep=lambda seconds: None, clock=lambda: float(next(ticks)))


def test_normal_pull_request_events_invoke_the_review():
    root = Path(__file__).resolve().parents[3]
    workflow = yaml.safe_load(
        (root / ".github/workflows/agent-os-pr-history-review.yml").read_text(encoding="utf-8"))
    triggers = workflow[True]  # YAML reads the key "on" as a boolean.
    assert set(triggers) == {"pull_request"}
    assert {"opened", "synchronize", "ready_for_review"} <= set(triggers["pull_request"]["types"])
    [job_spec] = workflow["jobs"].values()
    assert "head.repo.full_name == github.repository" in job_spec["if"]
    assert workflow["permissions"] == {"contents": "read"}
    assert job_spec["permissions"] == {
        "contents": "read", "actions": "read", "issues": "write", "pull-requests": "write"}
    commands = " ".join(step.get("run", "") for step in job_spec["steps"])
    assert "-m agent_os_execution_service.pr_history_review" in commands
    assert "--publish" in commands
    assert all(step["with"]["persist-credentials"] is False for step in job_spec["steps"]
               if step.get("uses", "").startswith("actions/checkout@"))


@pytest.mark.parametrize("flags", [[], ["--publish"]])
def test_a_failed_history_read_fails_the_run_instead_of_looking_empty(monkeypatch, capsys, flags):
    value = world()
    value.history_error = True
    writes = Writes(value)
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setattr(history, "github_reader", lambda repository, token: value)
    monkeypatch.setattr(history, "_writer", lambda token: writes)
    with pytest.raises(SystemExit) as stop:
        history.main(["--pr", str(PR), "--head", HEAD, *flags])
    assert stop.value.code == 1
    assert "history could not be read (unavailable)" in capsys.readouterr().err
    assert writes.calls == []
