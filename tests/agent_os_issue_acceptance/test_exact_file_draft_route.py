"""Fail-closed QA for the bounded #4092/#4093 exact-file route."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import subprocess

import pytest

from scripts.agent_os_issue_acceptance import exact_file_draft_route as route


BASE = "a" * 40
HEAD = "b" * 40
CURRENT_MAIN = "d" * 40


def main_record(sha=CURRENT_MAIN):
    return {"name": "main", "commit": {"sha": sha}}


def owner_record(work: route.Workstream):
    body = (
        "## Owner authorization for `Blummer92/agent-os`\n"
        f"The base is `{work.base}` on `main`.\n"
        "Authorize at most one non-protected branch and one matching Draft PR per workstream.\n"
    )
    for w in route.WORKSTREAMS.values():
        body += f"\n### {w.label} — exact-file scope\n"
        body += f"SHA-256: `{w.expected_patch_sha}`\n"
        body += "\n".join(f"- `{p}`" for p in w.paths) + "\n"
    return {
        "id": work.grant_comment,
        "user": {"id": route.OWNER_ID, "login": route.OWNER_LOGIN},
        "issue_url": f"https://api.github.com/repos/{route.REPO}/issues/{work.grant_issue}",
        "created_at": "2026-11-22T21:00:00Z",
        "updated_at": "2026-11-22T21:00:00Z",
        "body": body,
    }


def pull_record(work: route.Workstream):
    headings = "\n".join(f"## {s}\nEvidence" for s in route.REPORT_HEADINGS)
    return {
        "number": work.pr_number, "state": "open", "draft": True,
        "title": "Offline test fixture",
        "base": {"sha": BASE, "ref": "main", "repo": {"full_name": route.REPO}},
        "head": {"sha": HEAD, "ref": work.branch,
                 "repo": {"full_name": route.REPO}},
        "body": (
            "This is an exact-file GitHub Change Request.\n"
            f"Owner grant: {work.grant_url}\n"
            f"Authorized cumulative patch SHA-256: `{work.expected_patch_sha}`.\n"
            + headings
        ),
    }


@pytest.mark.parametrize("n", [4092, 4093])
def test_current_owner_grant_shape_is_accepted(n):
    work = route.WORKSTREAMS[n]
    route.inspect_grant(owner_record(work), work)
    assert route.inspect_pr(pull_record(work), work, expected_head=HEAD) == HEAD


@pytest.mark.parametrize("field,bad", [
    ("created_at", ""), ("updated_at", "2026-11-22T21:00:01Z"),
    ("id", 1), ("issue_url", "https://api.github.com/repos/other/issues/4054"),
])
def test_rejects_mutated_provenance(field, bad):
    w = route.WORKSTREAMS[4092]
    c = owner_record(w); c[field] = bad
    with pytest.raises(route.VerificationFailure):
        route.inspect_grant(c, w)


def test_rejects_impersonated_owner_and_bad_patch():
    w = route.WORKSTREAMS[4092]
    c = owner_record(w); c["user"]["id"] = 1
    with pytest.raises(route.VerificationFailure, match="grant-author-invalid"):
        route.inspect_grant(c, w)
    c = owner_record(w); c["body"] = c["body"].replace(w.expected_patch_sha, "f"*64)
    with pytest.raises(route.VerificationFailure, match="grant-patch-digest-mismatch"):
        route.inspect_grant(c, w)


def test_rejects_grant_with_extra_path():
    w = route.WORKSTREAMS[4092]
    c = owner_record(w)
    c["body"] = c["body"].replace("### PR5", "- `.github/workflows/malicious.yml`\n### PR5")
    with pytest.raises(route.VerificationFailure, match="grant-path-scope-mismatch"):
        route.inspect_grant(c, w)


@pytest.mark.parametrize("mutator,code", [
    (lambda p: p.update(draft=False), "pr-must-be-open-draft"),
    (lambda p: p["head"].update(ref="unapproved"), "pr-head-branch-mismatch"),
    (lambda p: p["base"].update(ref="other"), "pr-base-branch-mismatch"),
    (lambda p: p.update(title="Fixes: other-owner/other-repo#1"), "pr-closing-keyword-present"),
    (lambda p: p.update(body=p["body"] + "\n- Part of #4054\n"),
     "pr-conflicting-primary-linkage"),
    (lambda p: p.update(body=p["body"] + "\nAddresses #4054\n"),
     "pr-conflicting-primary-linkage"),
    (lambda p: p.update(body=p["body"] + "\nPart of #4054\n"),
     "pr-conflicting-primary-linkage"),
    (lambda p: p.update(body=p["body"] + "\nPart of: https://github.com/Blummer92/agent-os/issues/3690\n"),
     "pr-conflicting-primary-linkage"),
    (lambda p: p.update(body=p["body"].replace(route.WORKSTREAMS[4093].grant_url, "")), "grant-link-ambiguous-or-missing"),
    (lambda p: p.update(body=p["body"] + "\nCloses #4054\n"), "pr-closing-keyword-present"),
    (lambda p: p.update(body=p["body"].replace("## Tests run", "## Other")), "pr-report-headings-missing"),
])
def test_rejects_unsafe_pr_changes(mutator, code):
    w = route.WORKSTREAMS[4093]
    p = pull_record(w); mutator(p)
    with pytest.raises(route.VerificationFailure, match=code):
        route.inspect_pr(p, w)


def test_rejects_changed_expected_head():
    p = pull_record(route.WORKSTREAMS[4092])
    with pytest.raises(route.VerificationFailure, match="pr-head-changed"):
        route.inspect_pr(p, route.WORKSTREAMS[4092], expected_head="c"*40)


def make_runner(work, *, changed=None, patch=b"expected patch", base_overlap=False, status=None):
    allowed = sorted(work.paths)
    changed = allowed if changed is None else changed
    def run(argv, *, capture_output, timeout, check):
        assert argv[0] == "git" and capture_output and timeout == 30 and not check
        if argv[1] == "merge-base": return subprocess.CompletedProcess(argv, 0, b"")
        if argv[1] == "cat-file": return subprocess.CompletedProcess(argv, 1, b"")
        if argv[1:3] == ["diff", "--name-only"]:
            if "--" in argv:
                assert argv[5] == CURRENT_MAIN  # independent canonical main, not PR base
                return subprocess.CompletedProcess(argv, 0, b"x\0" if base_overlap else b"")
            return subprocess.CompletedProcess(argv, 0, b"".join(v.encode()+b"\0" for v in changed))
        if argv[1:3] == ["diff", "--name-status"]:
            letter = (status or work.statuses[0]).encode()
            return subprocess.CompletedProcess(argv, 0, b"".join(letter+b"\0"+v.encode()+b"\0" for v in changed))
        if argv[1] == "diff": return subprocess.CompletedProcess(argv, 0, patch)
        raise AssertionError(argv)
    return run


def test_git_exact_patch_and_scope_pass():
    raw = b"exact canonical patch\n"
    w = dataclasses.replace(route.WORKSTREAMS[4092], expected_patch_sha=hashlib.sha256(raw).hexdigest())
    route.inspect_git(w, pull_record(w), current_main=CURRENT_MAIN, run=make_runner(w, patch=raw))


def test_git_rejects_digest_mismatch_extra_paths_and_base_overlap():
    w = route.WORKSTREAMS[4092]
    for runner,reason in [
        (make_runner(w), "cumulative-patch-digest-mismatch"),
        (make_runner(w, changed=list(w.paths)+[".github/workflows/new.yml"]), "pr-changed-path-scope-mismatch"),
        (make_runner(w, base_overlap=True), "base-scope-advanced"),
    ]:
        with pytest.raises(route.VerificationFailure, match=reason):
            route.inspect_git(w, pull_record(w), current_main=CURRENT_MAIN, run=runner)


def test_live_pr_and_grant_are_used_not_untrusted_pr_body_as_grant():
    w = route.WORKSTREAMS[4092]
    p, o = pull_record(w), owner_record(w)
    hits = []
    def get(url):
        hits.append(url)
        if url == route.MAIN_API:
            return main_record()
        return o if url == w.comment_api else p
    result = route.verify(4092, get, expected_head=HEAD, check_git=False)
    assert result["verified"] is True
    assert result["authority"] == "owner-grant-verified-not-ckr6-admission"
    assert result["current_main"] == CURRENT_MAIN
    assert hits == [
        f"https://api.github.com/repos/{route.REPO}/pulls/4092", w.comment_api, route.MAIN_API
    ] * 2


def test_unlisted_pr_fails_closed():
    with pytest.raises(route.VerificationFailure, match="exact-file-pr-not-allowlisted"):
        route.verify(4000, lambda _: {}, check_git=False)


def test_no_token_leak_and_closed_verdict(capsys, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "SUPERSECRET")
    monkeypatch.setattr(route, "_get_json", lambda url: {})
    assert route.main(["--repository", route.REPO, "--pr-number", "4092"]) == 1
    captured = capsys.readouterr().out
    assert "SUPERSECRET" not in captured
    assert json.loads(captured)["verified"] is False


def test_other_pr_uses_existing_issue_primary_path(capsys):
    assert route.main(["--repository", route.REPO, "--pr-number", "4100"]) == 3
    assert json.loads(capsys.readouterr().out)["route"] == "issue-primary"


def test_plain_coordination_reference_is_not_primary():
    w = route.WORKSTREAMS[4092]
    pr = pull_record(w)
    pr["body"] += "\nCoordination reference only: #4054.\n"
    assert route.inspect_pr(pr, w, expected_head=HEAD) == HEAD


@pytest.mark.parametrize("observation", ["main-moved", "main-malformed", "title-changed"])
def test_mutable_snapshot_must_remain_current(observation):
    w = route.WORKSTREAMS[4092]
    p, o = pull_record(w), owner_record(w)
    main_reads = pr_reads = 0

    def get(url):
        nonlocal main_reads, pr_reads
        if url == route.MAIN_API:
            main_reads += 1
            if observation == "main-malformed":
                return {}
            if observation == "main-moved" and main_reads == 2:
                return main_record("e" * 40)
            return main_record()
        if url == w.comment_api:
            return o
        pr_reads += 1
        if observation == "title-changed" and pr_reads == 2:
            return p | {"title": "Updated neutral title"}
        return p

    failure = {
        "main-moved": "main-observation-changed",
        "main-malformed": "main-ref-invalid",
        "title-changed": "pr-observation-changed",
    }[observation]
    with pytest.raises(route.VerificationFailure, match=failure):
        route.verify(4092, get, expected_head=HEAD, check_git=False)


def pinned(n):
    return dataclasses.replace(route.WORKSTREAMS[n], grant_issue=9999,
                               grant_comment=8888)


@pytest.mark.parametrize("n", [4538, 4542])
def test_new_workstream_grant_shape_accepted_when_pinned(n):
    work = pinned(n)
    route.inspect_grant(owner_record(work), work)
    assert route.inspect_pr(pull_record(work), work, expected_head=HEAD) == HEAD


@pytest.mark.parametrize("n", [4538, 4542])
def test_unpinned_new_workstream_fails_closed(n):
    work = route.WORKSTREAMS[n]
    assert work.grant_issue == 0 and work.grant_comment == 0
    with pytest.raises(route.VerificationFailure, match="grant-not-pinned"):
        route.inspect_grant(owner_record(work), work)


def test_4538_grant_does_not_admit_4542():
    # One grant comment carries both sections by design; removing the
    # PR4542 section or swapping in the PR4538 digest must fail closed.
    rec = owner_record(pinned(4542))
    rec["body"] = rec["body"].split("### PR4542")[0]
    with pytest.raises(route.VerificationFailure, match="grant-section-invalid"):
        route.inspect_grant(rec, pinned(4542))
    rec = owner_record(pinned(4542))
    rec["body"] = rec["body"].replace(route.WORKSTREAMS[4542].expected_patch_sha,
                                       route.WORKSTREAMS[4538].expected_patch_sha)
    with pytest.raises(route.VerificationFailure,
                       match="grant-patch-digest-mismatch"):
        route.inspect_grant(rec, pinned(4542))
    pr = pull_record(pinned(4542))
    pr["body"] = pr["body"].replace(pinned(4542).grant_url,
                                     pinned(4538).grant_url)
    # Same pinned IDs in fixture: use distinct grant identity instead.
    other = dataclasses.replace(pinned(4542), grant_comment=7777)
    with pytest.raises(route.VerificationFailure,
                       match="grant-link-ambiguous-or-missing"):
        route.inspect_pr(pr, other)


def test_modified_workstream_git_status_binding():
    raw = b"exact modified patch\n"
    w = dataclasses.replace(pinned(4542),
                            expected_patch_sha=hashlib.sha256(raw).hexdigest())
    route.inspect_git(w, pull_record(w), current_main=CURRENT_MAIN,
                      run=make_runner(w, patch=raw))
    with pytest.raises(route.VerificationFailure, match="pr-status-not-granted"):
        route.inspect_git(w, pull_record(w), current_main=CURRENT_MAIN,
                          run=make_runner(w, patch=raw, status="A"))
    with pytest.raises(route.VerificationFailure,
                       match="pr-changed-path-scope-mismatch"):
        route.inspect_git(w, pull_record(w), current_main=CURRENT_MAIN,
                          run=make_runner(w, patch=raw,
                                          changed=list(w.paths) + ["evil.py"]))


def test_additive_workstream_rejects_modified_status():
    raw = b"exact additive patch\n"
    w = dataclasses.replace(pinned(4538),
                            expected_patch_sha=hashlib.sha256(raw).hexdigest())
    route.inspect_git(w, pull_record(w), current_main=CURRENT_MAIN,
                      run=make_runner(w, patch=raw))
    with pytest.raises(route.VerificationFailure, match="pr-status-not-granted"):
        route.inspect_git(w, pull_record(w), current_main=CURRENT_MAIN,
                          run=make_runner(w, patch=raw, status="M"))


def test_4092_4093_grant_identity_unchanged():
    for n in (4092, 4093):
        w = route.WORKSTREAMS[n]
        assert (w.grant_issue, w.grant_comment, w.base, w.statuses) == (
            route.GRANT_ISSUE, route.GRANT_COMMENT, route.BASE, ("A",))
        assert w.grant_url == route.GRANT_URL
        assert w.comment_api == route.COMMENT_API
