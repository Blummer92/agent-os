"""Read-only admission and evidence checks for stacked validation dispatches."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from scripts.agent_os_remote_validation import (
    SelectionInput,
    load_rule_map,
    select_validation_plan,
    serialize_validation_plan,
)

from scripts.agent_os_remote_validation.evidence_bundle import (
    _reconstruct_validation_plan,
)

REPO = "Blummer92/agent-os"
OWNER = REPO.split("/", 1)[0]
WORKFLOW = "agent-os-stacked-validation.yml"
DEPENDENCIES = {"ci/shared-source-inventory-20261128": 4172}
SHA = re.compile("[0-9a-f]{40}")
NUMBER = re.compile("[1-9][0-9]{0,9}")
DIGEST = re.compile("[0-9a-f]{64}")
MAX_PLAN_BYTES = 262_144
MAX_RECEIPT_BYTES = 16_384
COMPLETION_FILE = "stacked-completion.json"


class Refused(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    pr: int
    head: str
    base: str
    workflow_sha: str
    owner: str

    @property
    def title(self):
        return f"stacked-validation:{self.pr}:{self.head}:{self.base}"


def canonical_bytes(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def strict_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise Refused("duplicate JSON plan or receipt field")
    return value


PIP_REQUIRED = (
    "requirements-dev.txt",
    "08_Tooling/workflow-scheduler/requirements.txt",
    "pyproject.toml",
    *(
        f"{root}/pyproject.toml"
        for root in (
            "src",
            "08_Tooling/agent-memory-context-manager",
            "08_Tooling/reusable-capability-registry",
            "08_Tooling/workflow-scheduler",
            "08_Tooling/visual-asset-intake",
            "08_Tooling/instructional-materials-coach",
            "08_Tooling/notion-navigation-client",
        )
    ),
)
PIP_PATHS = tuple(
    sorted(
        set(PIP_REQUIRED)
        | {
            f"{path.removesuffix('pyproject.toml')}{name}"
            for path in PIP_REQUIRED
            if path.endswith("pyproject.toml")
            for name in ("setup.py", "setup.cfg")
        }
    )
)


def dependency_fingerprints(worktree, revision):
    """Compare the finite, tracked pip inputs; local editable sources still execute."""
    raw = subprocess.check_output(
        ["git", "ls-tree", "-z", revision, "--", *PIP_PATHS],
        cwd=worktree,
        timeout=30,
        stderr=subprocess.DEVNULL,
    )
    result = {}
    for entry in raw.decode("utf-8").split("\0"):
        if not entry:
            continue
        header, path = entry.split("\t")
        mode, kind, oid = header.split()
        if path not in PIP_PATHS or kind != "blob" or mode not in {"100644", "100755"}:
            raise Refused("pip input is not a tracked regular file")
        result[path] = f"{mode}:{oid}"
    if not set(PIP_REQUIRED) <= result.keys():
        raise Refused("required pip input is missing")
    return result


def plan_envelope(plan, target, fingerprints):
    return {
        "schema": "agent-os-stacked-plan/1",
        "workflow_sha": target.workflow_sha,
        "validation_plan": serialize_validation_plan(plan),
        "pip_inputs": fingerprints,
    }


def verify_plan_bytes(target, data, expected_digest):
    if len(data) > MAX_PLAN_BYTES or not DIGEST.fullmatch(expected_digest):
        raise Refused("invalid plan size or digest")
    if hashlib.sha256(data).hexdigest() != expected_digest:
        raise Refused("downloaded plan does not match admission digest")
    payload = json.loads(data, object_pairs_hook=strict_object)
    if canonical_bytes(payload) != data:
        raise Refused("noncanonical plan encoding")
    if (
        type(payload) is not dict
        or payload.keys() != {"schema", "workflow_sha", "validation_plan", "pip_inputs"}
        or payload["schema"] != "agent-os-stacked-plan/1"
        or payload["workflow_sha"] != target.workflow_sha
    ):
        raise Refused("plan envelope does not bind the trusted workflow")
    inputs = payload["pip_inputs"]
    if (
        type(inputs) is not dict
        or not set(PIP_REQUIRED) <= inputs.keys() <= set(PIP_PATHS)
        or any(
            type(value) is not str
            or not re.fullmatch(r"100(?:644|755):[0-9a-f]{40}", value)
            for value in inputs.values()
        )
    ):
        raise Refused("invalid trusted pip input fingerprints")
    plan = _reconstruct_validation_plan(payload["validation_plan"])
    if (
        plan is None
        or plan.profile not in {"static", "focused", "aggregate"}
        or plan.repository != REPO
        or (plan.pull_request, plan.head_sha, plan.base_sha)
        != (target.pr, target.head, target.base)
    ):
        raise Refused("plan does not bind this repository, PR, head and base")
    return plan, inputs


def plan_destination(env, *, must_exist):
    root = Path(env["RUNNER_TEMP"]).resolve(strict=True)
    path = Path(env["PLAN_DEST"])
    if not path.is_absolute() or path.is_symlink():
        raise Refused("plan path is not a regular absolute runner-temporary path")
    path = path.resolve()
    if path == root or not path.is_relative_to(root):
        raise Refused("plan path is outside runner temporary directory")
    if must_exist and not path.is_file():
        raise Refused("downloaded plan is missing")
    return path


def downloaded_plan(target, env):
    with plan_destination(env, must_exist=True).open("rb") as handle:
        data = handle.read(MAX_PLAN_BYTES + 1)
    return verify_plan_bytes(target, data, env["PLAN_SHA256"])


def _debug(check):
    if os.environ.get("RUNNER_DEBUG") == "1":
        print(f"stacked validation check: {check}", file=sys.stderr)


def _canonical_repo(side):
    repo = side.get("repo")
    return isinstance(repo, dict) and repo.get("full_name") == REPO


def _owned_by(pr, owner):
    user = pr.get("user")
    return isinstance(user, dict) and user.get("login") == owner


def verify(target, get):
    """Require current main workflow, current exact refs, and approved dependency."""

    def sha(ref):
        # Encode branch segments, preserving slash delimiters on the ref route.
        if (
            not isinstance(ref, str)
            or not ref
            or any(part in ("", ".", "..") for part in ref.split("/"))
        ):
            raise Refused("invalid head reference")
        return get(f"git/ref/heads/{quote(ref, safe='/')}")["object"]["sha"]

    _debug("canonical owner")
    if target.owner != OWNER:
        raise Refused("dispatch owner is not the canonical owner")
    _debug("current workflow")
    if sha("main") != target.workflow_sha:
        raise Refused("workflow revision is no longer current main")
    pr = get(f"pulls/{target.pr}")
    base, head = pr["base"], pr["head"]
    branch = base["ref"]
    _debug("dependency allowlist")
    if branch not in DEPENDENCIES:
        raise Refused("dependency branch is not approved")
    _debug("candidate open and Ready")
    if pr["number"] != target.pr or pr["state"] != "open" or pr["draft"] is not False:
        raise Refused("candidate must be the open Ready PR")
    _debug("canonical repository")
    if any(not _canonical_repo(side) for side in (base, head)):
        raise Refused("both sides must belong to the canonical repository")
    _debug("candidate owner")
    if not _owned_by(pr, target.owner):
        raise Refused("PR is not owned by the repository owner")
    _debug("candidate reference")
    if head["ref"] == "main" or head["ref"] in DEPENDENCIES:
        raise Refused("candidate head is a protected reference")
    _debug("exact head")
    if head["sha"] != target.head or sha(head["ref"]) != target.head:
        raise Refused("stale head")
    _debug("exact base")
    if base["sha"] != target.base or sha(branch) != target.base:
        raise Refused("stale base")
    _debug("dependency PR")
    dep_number = DEPENDENCIES[branch]
    dep = get(f"pulls/{dep_number}")
    if not (
        dep["number"] == dep_number
        and dep["state"] == "open"
        and dep.get("draft") is False
        and _owned_by(dep, target.owner)
        and dep["head"]["ref"] == branch
        and dep["head"]["sha"] == target.base
        and _canonical_repo(dep["head"])
        and _canonical_repo(dep["base"])
        and dep["base"]["ref"] == "main"
    ):
        raise Refused("base is not the approved open dependency PR")
    return pr


def _valid_changed_path(path):
    return (
        isinstance(path, str)
        and bool(path)
        and not PurePosixPath(path).is_absolute()
        and not re.match(r"[A-Za-z]:[/\\]", path)
        and ".." not in path.split("/")
        and not any(char in path for char in ("\n", "\r", "\0"))
    )


def changed_files(pr, pages):
    """Bind the complete listing; GitHub caps listings at 3,000 files.

    Exactly 3,000 is refused too: a provider response at its cap does not
    independently establish completeness.
    """
    files = [item for page in pages for item in page]
    names = [item.get("filename") for item in files]
    _debug("complete file listing")
    if not 0 < len(files) < 3000 or len(files) != pr["changed_files"]:
        raise Refused("missing or incomplete changed-file evidence")
    renames = [item for item in files if item.get("status") == "renamed"]
    _debug("rename paths present")
    if any("previous_filename" not in item for item in renames):
        raise Refused("renamed file is missing previous filename")
    old = [item["previous_filename"] for item in renames]
    _debug("source path validation")
    if any(not _valid_changed_path(p) for p in names + old):
        raise Refused("invalid changed-file path")
    if len(set(names)) != len(names):
        raise Refused("missing or incomplete changed-file evidence")
    _debug("unique rename sources")
    if len(set(old)) != len(old):
        raise Refused("duplicate previous filename")
    return tuple(dict.fromkeys(names + old))


def executed(jobs, name, step):
    matches = [job for job in jobs if job["name"] == name]
    if len(matches) != 1 or matches[0]["conclusion"] != "success":
        return False
    steps = [s for s in matches[0]["steps"] if s["name"] == step]
    return len(steps) == 1 and steps[0]["conclusion"] == "success"


def evidence_artifact_name(kind, target, attempt):
    return f"stacked-{kind}-{target.pr}-{target.head}-{attempt}"


def execution_artifacts(get, target, run, attempt, *, completion):
    if type(attempt) is not int or attempt < 1:
        return None
    jobs_reply = get(f"actions/runs/{run}/attempts/{attempt}/jobs?per_page=100")
    jobs = jobs_reply["jobs"]
    if jobs_reply.get("total_count") != len(jobs) or len(jobs) > 100:
        return None
    if not all(
        executed(jobs, "Run stacked aggregate", step)
        for step in (
            "Run aggregate validation",
            "Run applicable frontend checks",
            "Upload aggregate JUnit",
            "Upload branch coverage",
        )
    ):
        return None
    kinds = ["junit", "coverage"] + (["completion"] if completion else [])
    response = get(f"actions/runs/{run}/artifacts?per_page=100")
    artifacts = response["artifacts"]
    if response.get("total_count") != len(artifacts) or len(artifacts) > 100:
        return None
    found = {}
    for kind in kinds:
        name = evidence_artifact_name(kind, target, attempt)
        matches = [item for item in artifacts if item["name"] == name]
        if len(matches) != 1:
            return None
        artifact = matches[0]
        if not (
            artifact["expired"] is False
            and type(artifact["size_in_bytes"]) is int
            and artifact["size_in_bytes"] > 0
            and type(artifact["id"]) is int
            and artifact["id"] > 0
        ):
            return None
        found[kind] = artifact
    if len({item["id"] for item in found.values()}) != len(found):
        return None
    return found


def verified_run(get, target, run, attempt, *, completion):
    return (
        execution_artifacts(get, target, run, attempt, completion=completion)
        is not None
    )


def completion_payload(target, plan_digest, run, attempt, artifacts):
    return {
        "schema": "agent-os-stacked-validation/2",
        "authority": "advisory-only",
        "repository": REPO,
        "pr": target.pr,
        "base_sha": target.base,
        "head_sha": target.head,
        "workflow_sha": target.workflow_sha,
        "plan_sha256": plan_digest,
        "run_id": run,
        "attempt": attempt,
        "junit_artifact_id": artifacts["junit"]["id"],
        "coverage_artifact_id": artifacts["coverage"]["id"],
    }


def reuse_payload(target, plan_digest, run, attempt, prior_run):
    return {
        "schema": "agent-os-stacked-reuse/1",
        "authority": "advisory-only",
        "actual_tests_executed": False,
        "repository": REPO,
        "pr": target.pr,
        "base_sha": target.base,
        "head_sha": target.head,
        "workflow_sha": target.workflow_sha,
        "plan_sha256": plan_digest,
        "run_id": run,
        "attempt": attempt,
        "prior_verified_run_id": prior_run,
    }


def read_completion(get_archive, artifact):
    # The API has already associated the artifact with this exact run/attempt.
    if artifact["size_in_bytes"] > MAX_RECEIPT_BYTES:
        raise Refused("oversized completion artifact")
    archive = get_archive(artifact["id"])
    digest = artifact.get("digest")
    if (
        len(archive) > MAX_RECEIPT_BYTES
        or type(digest) is not str
        or digest != "sha256:" + hashlib.sha256(archive).hexdigest()
    ):
        raise Refused("completion archive lacks exact provider digest")
    with zipfile.ZipFile(io.BytesIO(archive)) as receipt:
        members = receipt.infolist()
        if (
            len(members) != 1
            or members[0].filename != COMPLETION_FILE
            or not 0 < members[0].file_size <= MAX_RECEIPT_BYTES
        ):
            raise Refused("invalid completion receipt archive")
        with receipt.open(members[0]) as member:
            data = member.read(MAX_RECEIPT_BYTES + 1)
    if len(data) > MAX_RECEIPT_BYTES:
        raise Refused("oversized receipt")
    payload = json.loads(data, object_pairs_hook=strict_object)
    if data != canonical_bytes(payload) + b"\n":
        raise Refused("noncanonical completion receipt")
    return payload


def prior_success(target, get, current_id, plan_digest, get_archive):
    # Only a matching real execution, with provider-retained exact-attempt proof
    # and its own completion receipt, can suppress a new execution.
    query = f"actions/workflows/{WORKFLOW}/runs?branch=main&event=workflow_dispatch&status=success&per_page=100"
    for run in get(query)["workflow_runs"][:100]:
        if (
            type(run["id"]) is int
            and 0 < run["id"] < current_id
            and type(run["run_attempt"]) is int
            and run["run_attempt"] > 0
            and run["conclusion"] == "success"
            and run["event"] == "workflow_dispatch"
            and run["head_branch"] == "main"
            and run["head_sha"] == target.workflow_sha
            and run["display_title"] == target.title
            and run["actor"]["login"] == target.owner
        ):
            artifacts = execution_artifacts(
                get, target, run["id"], run["run_attempt"], completion=True
            )
            if artifacts is not None:
                try:
                    receipt = read_completion(get_archive, artifacts["completion"])
                except (
                    ValueError,
                    OSError,
                    subprocess.SubprocessError,
                    zipfile.BadZipFile,
                ):
                    continue
                expected = completion_payload(
                    target, plan_digest, run["id"], run["run_attempt"], artifacts
                )
                if canonical_bytes(receipt) == canonical_bytes(expected):
                    return run["id"]
    return None


def gh_archive(artifact_id):
    return gh(f"actions/artifacts/{artifact_id}/zip", binary=True)


def gh(path, *, paginate=False, binary=False):
    cmd = ["gh", "api"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    try:
        response = subprocess.check_output(
            [*cmd, f"/repos/{REPO}/{path}"], stderr=subprocess.PIPE, timeout=75
        )
        return response if binary else json.loads(response)
    except subprocess.CalledProcessError as exc:
        # Only keep provider status codes, never output an untrusted response body.
        stderr = exc.stderr if isinstance(exc.stderr, bytes) else b""
        status = re.search(rb"(?<![A-Za-z])HTTP ([1-5][0-9]{2})\b", stderr[:4096])
        detail = f" (HTTP {status.group(1).decode('ascii')})" if status else ""
        raise Refused(
            f"GitHub evidence read failed (exit {exc.returncode}){detail}"
        ) from None


def main():
    env = os.environ
    try:
        if (
            env["GITHUB_REPOSITORY"] != REPO
            or env["GITHUB_REF"] != "refs/heads/main"
            or env["GITHUB_EVENT_NAME"] != "workflow_dispatch"
            or env["REPO_OWNER"] != OWNER
            or env["GITHUB_ACTOR"] != env["REPO_OWNER"]
            or env["TRIGGERING_ACTOR"] != env["REPO_OWNER"]
            or not NUMBER.fullmatch(env["PR_NUMBER"])
            or not re.fullmatch(r"[1-9][0-9]{0,19}", env["GITHUB_RUN_ID"])
            or not NUMBER.fullmatch(env["GITHUB_RUN_ATTEMPT"])
            or env["HEAD_SHA"] == env["BASE_SHA"]
            or any(
                not SHA.fullmatch(env[k])
                for k in ("HEAD_SHA", "BASE_SHA", "GITHUB_SHA")
            )
        ):
            raise Refused("dispatch identity or input shape is not approved")
        target = Target(
            int(env["PR_NUMBER"]),
            env["HEAD_SHA"],
            env["BASE_SHA"],
            env["GITHUB_SHA"],
            env["REPO_OWNER"],
        )
        if sys.argv[1:] == ["validate-plan"]:
            downloaded_plan(target, env)
            return 0
        if sys.argv[1:] == ["verify-pip"]:
            _, pip_inputs = downloaded_plan(target, env)
            worktree = Path(env["GITHUB_WORKSPACE"]) / "candidate"
            if dependency_fingerprints(worktree, target.head) != pip_inputs:
                raise Refused(
                    "checkout pip inputs differ from the admitted trusted plan"
                )
            status = subprocess.check_output(
                [
                    "git",
                    "status",
                    "--porcelain=v1",
                    "--untracked-files=all",
                    "--",
                    *PIP_PATHS,
                ],
                cwd=worktree,
                timeout=30,
                stderr=subprocess.DEVNULL,
            )
            if status:
                raise Refused("checkout pip inputs were locally changed")
            return 0
        pr = verify(target, gh)
        run, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
        if sys.argv[1:] == ["admit"]:
            files = changed_files(
                pr, gh(f"pulls/{target.pr}/files?per_page=100", paginate=True)
            )
            plan = select_validation_plan(
                SelectionInput(
                    repository=REPO,
                    pull_request=target.pr,
                    base_sha=target.base,
                    head_sha=target.head,
                    changed_files=files,
                ),
                load_rule_map(),
            )
            if plan.profile not in {"static", "focused", "aggregate"}:
                raise Refused("canonical plan requires manual review")
            data = canonical_bytes(
                plan_envelope(
                    plan,
                    target,
                    dependency_fingerprints(Path.cwd(), target.workflow_sha),
                )
            )
            if len(data) > MAX_PLAN_BYTES:
                raise Refused("oversized canonical plan")
            digest = hashlib.sha256(data).hexdigest()
            duplicate = prior_success(target, gh, run, digest, gh_archive)
            verify(target, gh)
            with plan_destination(env, must_exist=False).open("xb") as output:
                output.write(data)
            print(f"plan_sha256={digest}")
            print(f"reuse={duplicate or ''}")
            print(f"profile={plan.profile}")
        elif sys.argv[1:] == ["confirm-reuse"]:
            downloaded_plan(target, env)
            prior = prior_success(target, gh, run, env["PLAN_SHA256"], gh_archive)
            if prior is None or prior != int(env["PRIOR_RUN"]):
                raise Refused("prior execution is no longer reusable")
            verify(target, gh)
            print(
                canonical_bytes(
                    reuse_payload(target, env["PLAN_SHA256"], run, attempt, prior)
                ).decode("utf-8")
            )
        elif sys.argv[1:] == ["complete"]:
            downloaded_plan(target, env)
            artifacts = execution_artifacts(gh, target, run, attempt, completion=False)
            if artifacts is None:
                raise Refused(
                    "aggregate, frontend or uploaded evidence did not complete"
                )
            verify(target, gh)
            payload = completion_payload(
                target, env["PLAN_SHA256"], run, attempt, artifacts
            )
            print(canonical_bytes(payload).decode("utf-8"))
        else:
            raise Refused("unknown validation phase")
        return 0
    except Refused as exc:
        print(f"stacked validation refused: {exc}", file=sys.stderr)
        return 1
    except (
        KeyError,
        ValueError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
        RecursionError,
    ) as exc:
        print(
            f"stacked validation refused: malformed or unavailable evidence ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
