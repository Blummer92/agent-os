"""Local admission controls with synthetic GitHub API responses."""

import dataclasses
import subprocess

import pytest

from scripts import agent_os_stacked_validation as module
from tests.test_stacked_validation import scenario


@pytest.mark.parametrize("draft", [True, None, 0])
def test_dependency_must_be_ready(scenario, draft):
    target, data = scenario
    data["pulls/4172"]["draft"] = draft
    with pytest.raises(module.Refused, match="approved open dependency"):
        module.verify(target, data.__getitem__)


@pytest.mark.parametrize(
    "path", ["/tmp/src.py", "root/../src.py", "../src.py", "C:/src.py"]
)
@pytest.mark.parametrize("field", ["filename", "previous_filename"])
def test_changed_paths_must_be_repo_relative(path, field):
    item = {"filename": "new.py", "previous_filename": "old.py", "status": "renamed"}
    item[field] = path
    with pytest.raises(module.Refused, match="invalid changed-file path"):
        module.changed_files({"changed_files": 1}, [[item]])


def test_rename_must_have_previous_filename():
    with pytest.raises(module.Refused, match="missing previous filename"):
        module.changed_files(
            {"changed_files": 1}, [[{"filename": "new.py", "status": "renamed"}]]
        )


def test_old_names_are_unique():
    rows = [
        {"filename": name, "status": "renamed", "previous_filename": "old.py"}
        for name in ("new.py", "other.py")
    ]
    with pytest.raises(module.Refused, match="duplicate previous filename"):
        module.changed_files({"changed_files": 2}, [rows])


def test_rename_chain_preserves_unique_sources():
    rows = [
        {"filename": "new.py", "status": "renamed", "previous_filename": "middle.py"},
        {"filename": "middle.py", "status": "renamed", "previous_filename": "old.py"},
    ]
    assert module.changed_files({"changed_files": 2}, [rows]) == (
        "new.py",
        "middle.py",
        "old.py",
    )


def test_ref_path_segments_are_encoded(scenario):
    target, data = scenario
    data["pulls/4174"]["head"]["ref"] = "ci/topic#one"
    data["git/ref/heads/ci/topic%23one"] = data.pop("git/ref/heads/ci/example")
    assert module.verify(target, data.__getitem__)["number"] == 4174


@pytest.mark.parametrize("ref", ["main", "ci/shared-source-inventory-20261128"])
def test_protected_branch_cannot_be_pr_head(scenario, ref):
    target, data = scenario
    data["pulls/4174"]["head"]["ref"] = ref
    with pytest.raises(module.Refused, match="protected reference"):
        module.verify(target, data.__getitem__)


def test_owner_cannot_be_substituted_at_boundary(scenario):
    target, _ = scenario
    substituted = dataclasses.replace(target, owner="not-the-owner")
    with pytest.raises(module.Refused, match="canonical owner"):
        module.verify(
            substituted, lambda _: pytest.fail("must refuse before API reads")
        )


def test_gh_captures_stderr_without_relaying_response(monkeypatch):
    def error(args, **kwargs):
        assert kwargs == {"timeout": 75, "stderr": subprocess.PIPE}
        raise subprocess.CalledProcessError(
            1, args, stderr=b"gh: request failed (HTTP 404)\nprivate-response"
        )

    monkeypatch.setattr(module.subprocess, "check_output", error)
    with pytest.raises(module.Refused, match=r"exit 1.*HTTP 404") as error:
        module.gh("pulls/4174")
    assert "private-response" not in str(error.value)


@pytest.mark.parametrize(
    "pr, side, reason",
    [
        ("pulls/4174", "head", "canonical repository"),
        ("pulls/4174", "base", "canonical repository"),
        ("pulls/4174", "user", "not owned"),
        ("pulls/4172", "head", "approved open dependency"),
        ("pulls/4172", "base", "approved open dependency"),
        ("pulls/4172", "user", "approved open dependency"),
    ],
)
def test_null_repo_or_user_has_explicit_refusal(scenario, pr, side, reason):
    target, data = scenario
    if side == "user":
        data[pr]["user"] = None
    else:
        data[pr][side] = {**data[pr][side], "repo": None}
    with pytest.raises(module.Refused, match=reason):
        module.verify(target, data.__getitem__)


def test_at_file_api_cap_completeness_is_not_proven():
    files = [{"filename": f"src/{n}.py", "status": "modified"} for n in range(3000)]
    with pytest.raises(module.Refused, match="incomplete"):
        module.changed_files({"changed_files": 3000}, [files])


def test_debug_check_labels_are_static_and_appear_on_stderr(
    scenario, monkeypatch, capsys
):
    target, data = scenario
    monkeypatch.setenv("RUNNER_DEBUG", "1")
    assert module.verify(target, data.__getitem__)["number"] == 4174
    stdout, stderr = capsys.readouterr()
    assert not stdout
    for label in (
        "canonical owner",
        "current workflow",
        "candidate open and Ready",
        "exact head",
        "exact base",
        "dependency PR",
    ):
        assert f"stacked validation check: {label}" in stderr
    assert target.head not in stderr
