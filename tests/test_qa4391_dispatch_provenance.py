"""Read-only tests for protected QA-v2 workflow_dispatch provenance.

Fake GitHub endpoints are untrusted external data. Production issuer must
still independently verify owner grant, exact job, signing key, store.
"""
from __future__ import annotations

import base64
from copy import deepcopy

import pytest

from agent_os_execution_service.ckr6_production import qa_dispatch_provenance as proof

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
MAIN = "b" * 40
WORKFLOW = ".github/workflows/agent-os-independent-qa.yml"
RUN_ID = 901
WORKFLOW_ID = 134
PR = 4321
SOURCE = b"name: Agent OS Independent QA\non:\n  workflow_dispatch:\n"
OWNER = "Blummer92"
ACTORS = frozenset({OWNER})
BASE = "c" * 40


class GitHub:
    def __init__(self):
        self.run = {
            "id": RUN_ID, "workflow_id": WORKFLOW_ID,
            "event": "workflow_dispatch",
            "head_sha": HEAD, "head_branch": "approved-pr",
            "status": "completed", "conclusion": "success",
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
            "actor": {"login": OWNER}, "triggering_actor": {"login": OWNER},
        }
        self.pull = {
            "number": PR, "state": "open",
            "head": {"sha": HEAD, "ref": "approved-pr",
                     "repo": {"full_name": REPO}},
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
        }
        self.main = MAIN
        self.comparison = {"status": "ahead"}
        self.blobs = {MAIN: SOURCE, HEAD: SOURCE}
        self.contents_override = {}
        self.reads = []

    def read_workflow_run(self, run):
        self.reads.append("run")
        assert run == str(self.run["id"])
        return deepcopy(self.run)

    def read_pull(self, pr):
        self.reads.append("pull")
        assert pr == self.pull["number"]
        return deepcopy(self.pull)

    def read_branch_head(self, branch):
        self.reads.append("main")
        assert branch == "main"
        return self.main

    def read_base_comparison(self, base_sha, head_sha):
        self.reads.append("compare")
        assert (base_sha, head_sha) == (self.pull["base"]["sha"], self.main)
        return deepcopy(self.comparison)

    def read_json(self, path, params):
        self.reads.append("source")
        assert path == f"/repos/{REPO}/contents/{WORKFLOW}"
        data = self.blobs[params["ref"]]
        return {
            "type": "file", "path": WORKFLOW,
            "size": len(data), "encoding": "base64",
            "content": base64.b64encode(data).decode("ascii"),
            **self.contents_override,
        }


@pytest.fixture
def github(monkeypatch):
    monkeypatch.setattr(proof, "GitHubRestTransport", GitHub)
    return GitHub()


def inspect(github, **kw):
    return proof.qualified_dispatch_run(
        github, run_id=kw.get("run_id", RUN_ID),
        workflow_id=kw.get("workflow_id", WORKFLOW_ID),
        pr_number=kw.get("pr", PR),
        expected_head=kw.get("head", HEAD),
        trusted_actors=kw.get("actors", ACTORS),
        allow_merged_pr=kw.get("allow_merged_pr", False),
    )


def test_positive_protected_workflow_matches_immutable_pr_commit(github):
    observed = inspect(github)
    assert observed["head_sha"] == HEAD
    assert observed["event"] == "workflow_dispatch"
    assert github.reads.count("run") == 2
    assert github.reads.count("pull") == 2
    assert github.reads.count("source") == 4
    assert github.reads.count("compare") == 1


@pytest.mark.parametrize(("group", "field", "wrong"), [
    ("run", "event", "pull_request_target"),
    ("run", "head_sha", MAIN),
    ("run", "head_branch", "other"),
    ("run", "workflow_id", WORKFLOW_ID + 1),
    ("run", "status", "queued"),
    ("run", "conclusion", "failure"),
    ("run", "repository", {"full_name": "rogue/repo"}),
    ("run", "head_repository", {"full_name": "rogue/repo"}),
    ("pull", "state", "closed"),
    ("pull", "head", None),
    ("pull", "base", None),
    ("pull", "base", {"ref": "release", "sha": BASE, "repo": {"full_name": REPO}}),
    # Audit core probes: a base bound by ref name only accepted a fork base
    # repository and an unusable base SHA.
    ("pull", "base", {"ref": "main", "sha": BASE, "repo": {"full_name": "rogue/repo"}}),
    ("pull", "base", {"ref": "main", "sha": BASE}),
    ("pull", "base", {"ref": "main", "sha": BASE, "repo": None}),
    ("pull", "base", {"ref": "main", "repo": {"full_name": REPO}}),
    ("pull", "base", {"ref": "main", "sha": "z" * 40, "repo": {"full_name": REPO}}),
    ("pull", "base", {"ref": "main", "sha": BASE.upper(), "repo": {"full_name": REPO}}),
    ("pull", "head", {"sha": HEAD, "ref": "approved-pr", "repo": None}),
    ("pull", "head", {"sha": HEAD, "ref": "approved-pr", "repo": {"full_name": "rogue/repo"}}),
])
def test_negative_incorrect_run_or_pr_data_is_refused(github, group, field, wrong):
    getattr(github, group)[field] = wrong
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-mismatch$"):
        inspect(github)


def test_negative_a_pull_request_with_another_number_is_refused(github):
    original = github.read_pull
    github.read_pull = lambda pr: {**original(pr), "number": PR + 1}
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-mismatch$"):
        inspect(github)


@pytest.mark.parametrize(("bad", "reason"), [
    ({"head": MAIN}, "independent-qa-dispatch-source-mismatch"),
    ({"workflow_id": 0}, "independent-qa-dispatch-invalid"),
    ({"run_id": -1}, "independent-qa-dispatch-invalid"),
    ({"pr": True}, "independent-qa-dispatch-invalid"),
    ({"head": "not-a-sha"}, "independent-qa-dispatch-invalid"),
])
def test_negative_invalid_issuer_inputs_refused(github, bad, reason):
    with pytest.raises(ValueError, match=f"^{reason}$"):
        inspect(github, **bad)


def test_negative_workflow_on_pr_differs_from_protected_main(github):
    github.blobs[HEAD] = SOURCE + b"\npermissions: write-all\n"
    with pytest.raises(ValueError, match="^independent-qa-workflow-definition-differs$"):
        inspect(github)


def test_negative_missing_protected_workflow_is_not_a_signature(github):
    del github.blobs[MAIN]
    with pytest.raises((KeyError, ValueError)):
        inspect(github)


def test_negative_changed_protected_main_between_reads(github):
    original = github.read_branch_head
    calls = 0

    def moving(branch):
        nonlocal calls
        calls += 1
        return original(branch) if calls == 1 else HEAD

    github.read_branch_head = moving
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-drift$"):
        inspect(github)


def test_negative_changed_run_during_source_readback(github):
    original = github.read_workflow_run
    times = 0

    def moving(run):
        nonlocal times
        times += 1
        value = original(run)
        if times == 2:
            value["conclusion"] = "cancelled"
        return value

    github.read_workflow_run = moving
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-drift$"):
        inspect(github)


def test_negative_changed_pr_during_source_readback(github):
    original = github.read_pull
    times = 0

    def moving(number):
        nonlocal times
        times += 1
        value = original(number)
        if times == 2:
            value["head"]["sha"] = MAIN
        return value

    github.read_pull = moving
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-drift$"):
        inspect(github)



def test_negative_new_attestation_cannot_issue_for_closed_merged_pr(github):
    github.pull.update(state="closed", merged=True)
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-mismatch$"):
        inspect(github)


def test_positive_existing_signed_record_can_be_read_after_verified_merge(github):
    github.pull.update(state="closed", merged=True)
    assert inspect(github, allow_merged_pr=True)["head_sha"] == HEAD


@pytest.mark.parametrize(("state", "merged"), [
    ("closed", False), ("closed", None), ("closed", 1),
    ("draft", True),
])
def test_negative_closed_unmerged_and_invalid_merge_flags_refused(
    github, state, merged,
):
    github.pull.update(state=state, merged=merged)
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-mismatch$"):
        inspect(github, allow_merged_pr=True)


def test_negative_a_nonboolean_merge_readback_flag_is_not_a_bypass(github):
    with pytest.raises(ValueError, match="^independent-qa-dispatch-invalid$"):
        inspect(github, allow_merged_pr=1)


def test_negative_a_merged_pr_is_refused_when_the_flag_is_left_out(github):
    github.pull.update(state="closed", merged=True)
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-mismatch$"):
        proof.qualified_dispatch_run(github, run_id=RUN_ID, workflow_id=WORKFLOW_ID,
                                     pr_number=PR, expected_head=HEAD, trusted_actors=ACTORS)


def test_positive_the_smallest_run_and_workflow_ids_are_accepted(github):
    github.run.update(id=1, workflow_id=1)
    assert inspect(github, run_id=1, workflow_id=1)["id"] == 1


@pytest.mark.parametrize("bad", [
    {"run_id": 0}, {"pr": 0}, {"pr": 10_000_000}, {"workflow_id": -1},
])
def test_negative_each_out_of_range_input_is_refused_before_any_read(github, bad):
    with pytest.raises(ValueError, match="^independent-qa-dispatch-invalid$"):
        inspect(github, **bad)
    assert github.reads == []


def test_negative_another_transport_type_is_refused_before_any_read(github):
    class Lookalike(GitHub):
        pass

    other = Lookalike()
    with pytest.raises(ValueError, match="^independent-qa-dispatch-invalid$"):
        inspect(other)
    assert other.reads == []


@pytest.mark.parametrize("pr", [1, 9_999_999])
def test_positive_the_pr_number_edges_are_accepted(github, pr):
    github.pull["number"] = pr
    assert inspect(github, pr=pr)["id"] == RUN_ID


@pytest.mark.parametrize("main", [None, "z" * 40, MAIN.upper()])
def test_negative_an_unusable_protected_main_head_is_refused(github, main):
    github.main = main
    with pytest.raises(ValueError, match="^independent-qa-protected-main-unavailable$"):
        inspect(github)



@pytest.mark.parametrize("override", [
    {"path": ".github/workflows/other.yml"},
    {"encoding": "utf-8"},
    {"content": None},
    {"size": "27"},
    {"type": "dir"},
])
def test_negative_a_malformed_contents_response_is_refused(github, override):
    github.contents_override = override
    with pytest.raises(ValueError, match="^independent-qa-workflow-source-unverified$"):
        inspect(github)


def test_negative_an_empty_workflow_file_is_refused(github):
    github.blobs = {MAIN: b"", HEAD: b""}
    with pytest.raises(ValueError, match="^independent-qa-workflow-source-unverified$"):
        inspect(github)


def test_negative_a_contents_response_that_is_not_an_object_is_refused(github):
    github.read_json = lambda path, params: [SOURCE.decode()]
    with pytest.raises(ValueError, match="^independent-qa-workflow-source-unverified$"):
        inspect(github)


@pytest.mark.parametrize("size", [1, proof._MAX_WORKFLOW_BYTES])
def test_positive_the_workflow_size_edges_are_accepted(github, size):
    github.blobs = {MAIN: b"x" * size, HEAD: b"x" * size}
    assert inspect(github)["id"] == RUN_ID


def test_negative_a_workflow_over_the_size_cap_is_refused(github):
    big = b"x" * (proof._MAX_WORKFLOW_BYTES + 1)
    github.blobs = {MAIN: big, HEAD: big}
    with pytest.raises(ValueError, match="^independent-qa-workflow-source-unverified$"):
        inspect(github)


def test_positive_github_line_wrapped_base64_is_accepted(github):
    wrapped = base64.encodebytes(SOURCE * 4).decode("ascii")
    assert "\n" in wrapped
    github.blobs = {MAIN: SOURCE * 4, HEAD: SOURCE * 4}
    github.contents_override = {"content": wrapped}
    assert inspect(github)["id"] == RUN_ID


def test_negative_undecodable_base64_is_refused(github):
    github.contents_override = {"content": "abc", "size": 2}
    with pytest.raises(ValueError, match="^independent-qa-workflow-source-unverified$"):
        inspect(github)


@pytest.mark.parametrize("delta", [-1, 1])
def test_negative_a_size_that_does_not_match_the_content_is_refused(github, delta):
    github.contents_override = {"size": len(SOURCE) + delta}
    with pytest.raises(ValueError, match="^independent-qa-workflow-source-unverified$"):
        inspect(github)


# --- dispatch actor and base binding (QA infrastructure audit core probes) ---
# At #4425/#4391 the provenance gate accepted a run started or re-run by any
# account with dispatch permission, and a PR base bound by ref name only.


@pytest.mark.parametrize(("field", "value"), [
    ("actor", {"login": "mallory"}),
    ("triggering_actor", {"login": "mallory"}),
    ("actor", None),
    ("triggering_actor", None),
    ("actor", {"login": ""}),
    ("actor", {"login": OWNER + " "}),
    ("triggering_actor", {"login": ["Blummer92"]}),
    ("actor", "Blummer92"),
])
def test_negative_an_untrusted_or_missing_dispatch_actor_is_refused(github, field, value):
    github.run[field] = value
    with pytest.raises(ValueError, match="^independent-qa-dispatch-actor-untrusted$"):
        inspect(github)


def test_negative_a_run_without_actor_fields_is_refused(github):
    del github.run["actor"], github.run["triggering_actor"]
    with pytest.raises(ValueError, match="^independent-qa-dispatch-actor-untrusted$"):
        inspect(github)


def test_positive_a_trusted_rerun_by_another_trusted_login_is_accepted(github):
    github.run["triggering_actor"] = {"login": "qa-dispatcher[bot]"}
    assert inspect(github, actors=frozenset({OWNER, "qa-dispatcher[bot]"}))["id"] == RUN_ID


def test_positive_logins_compare_without_case(github):
    github.run["actor"] = {"login": "blummer92"}
    assert inspect(github)["id"] == RUN_ID


@pytest.mark.parametrize("actors", [
    frozenset(), set(ACTORS), {OWNER: True}, (OWNER,), frozenset({""}),
    frozenset({"has space"}), frozenset({"-leading"}), frozenset({"x" * 40}),
    frozenset({f"user{i}" for i in range(11)}), frozenset({OWNER, 7}),
])
def test_negative_an_invalid_trusted_actor_set_is_refused_before_any_read(github, actors):
    with pytest.raises(ValueError, match="^independent-qa-dispatch-invalid$"):
        inspect(github, actors=actors)
    assert github.reads == []


def test_positive_ten_trusted_actors_is_the_edge(github):
    actors = frozenset({OWNER} | {f"user{i}" for i in range(9)})
    assert len(actors) == 10 and inspect(github, actors=actors)["id"] == RUN_ID


@pytest.mark.parametrize("comparison", [
    {"status": "behind"}, {"status": "diverged"}, {"status": None}, {}, None, ["ahead"],
])
def test_negative_a_base_sha_not_contained_in_protected_main_is_refused(github, comparison):
    github.comparison = comparison
    with pytest.raises(ValueError, match="^independent-qa-dispatch-base-not-on-main$"):
        inspect(github)


def test_positive_a_base_equal_to_protected_main_is_accepted(github):
    github.comparison = {"status": "identical"}
    assert inspect(github)["id"] == RUN_ID


def test_negative_an_actor_change_between_run_reads_is_drift(github):
    original = github.read_workflow_run
    times = 0

    def moving(run):
        nonlocal times
        times += 1
        value = original(run)
        if times == 2:
            value["triggering_actor"] = {"login": "mallory"}
        return value

    github.read_workflow_run = moving
    with pytest.raises(ValueError, match="^independent-qa-dispatch-source-drift$"):
        inspect(github)


def test_valid_dispatch_actor_vocabulary():
    assert proof.valid_dispatch_actor(OWNER)
    assert proof.valid_dispatch_actor("agent-os-qa-approver[bot]")
    assert proof.valid_dispatch_actor("a" * 39)
    for bad in ("", "a" * 40, "-x", "x y", "x[bot]x", None, 1, b"x"):
        assert not proof.valid_dispatch_actor(bad)
