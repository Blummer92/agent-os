"""Read-only admission and evidence checks for stacked validation dispatches."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass

from scripts.agent_os_remote_validation import (
    SelectionInput,
    load_rule_map,
    select_validation_plan,
    serialize_validation_plan,
)

REPO = "Blummer92/agent-os"
WORKFLOW = "agent-os-stacked-validation.yml"
DEPENDENCIES = {"ci/shared-source-inventory-20261128": 4172}
SHA = re.compile("[0-9a-f]{40}")
NUMBER = re.compile("[1-9][0-9]{0,9}")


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


def verify(target, get):
    """Require current main workflow, current exact refs, and approved dependency."""
    def sha(ref):
        return get(f"git/ref/heads/{ref}")["object"]["sha"]

    if sha("main") != target.workflow_sha:
        raise Refused("workflow revision is no longer current main")
    pr = get(f"pulls/{target.pr}")
    base, head = pr["base"], pr["head"]
    branch = base["ref"]
    if branch not in DEPENDENCIES:
        raise Refused("dependency branch is not approved")
    if pr["number"] != target.pr or pr["state"] != "open" or pr["draft"] is not False:
        raise Refused("candidate must be the open Ready PR")
    if any(side["repo"]["full_name"] != REPO for side in (base, head)):
        raise Refused("both sides must belong to the canonical repository")
    if pr["user"]["login"] != target.owner:
        raise Refused("PR is not owned by the repository owner")
    if head["sha"] != target.head or sha(head["ref"]) != target.head:
        raise Refused("stale head")
    if base["sha"] != target.base or sha(branch) != target.base:
        raise Refused("stale base")
    dep_number = DEPENDENCIES[branch]
    dep = get(f"pulls/{dep_number}")
    if not (
        dep["number"] == dep_number
        and dep["state"] == "open"
        and dep["user"]["login"] == target.owner
        and dep["head"]["ref"] == branch
        and dep["head"]["sha"] == target.base
        and dep["head"]["repo"]["full_name"] == REPO
        and dep["base"]["repo"]["full_name"] == REPO
        and dep["base"]["ref"] == "main"
    ):
        raise Refused("base is not the approved open dependency PR")
    return pr


def changed_files(pr, pages):
    files = [item for page in pages for item in page]
    names = [item["filename"] for item in files]
    if (
        not 0 < len(files) < 3000
        or len(files) != pr["changed_files"]
        or len(set(names)) != len(files)
    ):
        raise Refused("missing or incomplete changed-file evidence")
    old = [item["previous_filename"] for item in files if item["status"] == "renamed"]
    if any(not isinstance(p, str) or not p or "\n" in p or "\r" in p for p in names + old):
        raise Refused("invalid changed-file path")
    return tuple(dict.fromkeys(names + old))


def executed(jobs, name, step):
    matches = [job for job in jobs if job["name"] == name]
    if len(matches) != 1 or matches[0]["conclusion"] != "success":
        return False
    steps = [s for s in matches[0]["steps"] if s["name"] == step]
    return len(steps) == 1 and steps[0]["conclusion"] == "success"


def verified_run(get, run, attempt, *, completion):
    jobs = get(f"actions/runs/{run}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    if not all(
        executed(jobs, "Run stacked aggregate", step)
        for step in (
            "Run aggregate validation",
            "Run applicable frontend checks",
            "Upload aggregate JUnit",
            "Upload branch coverage",
        )
    ):
        return False
    required = {f"stacked-junit-{attempt}", f"stacked-coverage-{attempt}"}
    if completion:
        required.add(f"stacked-completion-{attempt}")
    artifacts = get(f"actions/runs/{run}/artifacts?per_page=100")["artifacts"]
    return all(
        sum(a["name"] == name and a["expired"] is False and a["size_in_bytes"] > 0
            for a in artifacts) == 1
        for name in required
    )


def prior_success(target, get, current_id):
    # Concurrency serializes identical tuples. Only earlier real executions with
    # retained artifacts can suppress a new run. A reuse run itself cannot.
    query = f"actions/workflows/{WORKFLOW}/runs?branch=main&event=workflow_dispatch&status=success&per_page=100"
    for run in get(query)["workflow_runs"]:
        if (
            type(run["id"]) is int and 0 < run["id"] < current_id
            and run["conclusion"] == "success"
            and run["event"] == "workflow_dispatch"
            and run["head_branch"] == "main"
            and run["head_sha"] == target.workflow_sha
            and run["display_title"] == target.title
            and run["actor"]["login"] == target.owner
        ):
            if verified_run(get, run["id"], run["run_attempt"], completion=True):
                return run["id"]
    return None


def gh(path, *, paginate=False):
    cmd = ["gh", "api"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    return json.loads(subprocess.check_output(
        [*cmd, f"/repos/{REPO}/{path}"], timeout=75
    ))


def main():
    env = os.environ
    try:
        if (
            env["GITHUB_REPOSITORY"] != REPO
            or env["GITHUB_REF"] != "refs/heads/main"
            or env["GITHUB_EVENT_NAME"] != "workflow_dispatch"
            or env["GITHUB_ACTOR"] != env["REPO_OWNER"]
            or env["TRIGGERING_ACTOR"] != env["REPO_OWNER"]
            or not NUMBER.fullmatch(env["PR_NUMBER"])
            or any(not SHA.fullmatch(env[k]) for k in ("HEAD_SHA", "BASE_SHA", "GITHUB_SHA"))
        ):
            raise Refused("dispatch identity or input shape is not approved")
        target = Target(int(env["PR_NUMBER"]), env["HEAD_SHA"], env["BASE_SHA"],
                        env["GITHUB_SHA"], env["REPO_OWNER"])
        pr = verify(target, gh)
        run, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
        if sys.argv[1:] == ["admit"]:
            files = changed_files(pr, gh(f"pulls/{target.pr}/files?per_page=100", paginate=True))
            plan = select_validation_plan(
                SelectionInput(repository=REPO, pull_request=target.pr, base_sha=target.base,
                               head_sha=target.head, changed_files=files),
                load_rule_map(),
            )
            if plan.profile == "manual-review":
                raise Refused("canonical plan requires manual review")
            duplicate = prior_success(target, gh, run)
            verify(target, gh)
            print(f"reuse={duplicate or ''}")
            print(f"profile={plan.profile}")
            with open(env["PLAN_DEST"], "x", encoding="utf-8") as output:
                json.dump(serialize_validation_plan(plan), output, sort_keys=True)
        elif sys.argv[1:] == ["confirm-reuse"]:
            if prior_success(target, gh, run) != int(env["PRIOR_RUN"]):
                raise Refused("prior execution is no longer reusable")
            verify(target, gh)
        elif sys.argv[1:] == ["complete"]:
            if not verified_run(gh, run, attempt, completion=False):
                raise Refused("aggregate, frontend or uploaded evidence did not complete")
            verify(target, gh)
            print(json.dumps({"schema": "agent-os-stacked-validation/1",
                              "authority": "advisory-only", "pr": target.pr,
                              "base_sha": target.base, "head_sha": target.head,
                              "workflow_sha": target.workflow_sha,
                              "run_id": run, "attempt": attempt}, sort_keys=True))
        else:
            raise Refused("unknown validation phase")
        return 0
    except (KeyError, Refused, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(f"stacked validation refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
