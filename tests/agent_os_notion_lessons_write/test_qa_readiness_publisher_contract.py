"""F-4417-06: the Validation publisher and the CKR5 consumer agree on one URL.

The required ``agent-os/authoritative-aggregate`` status certifies a run
attempt only through its ``target_url``. CKR5 reads it with the canonical
``certified_attempt``, which needs ``/actions/runs/<run>/attempts/<attempt>``.
These tests render the URL the workflow publishes for the real successful
Validation attempt on #4417 and replay the real GitHub readbacks through the
probe, so a publisher change that drops the attempt fails here.
"""
from copy import deepcopy
from pathlib import Path
import re

import pytest
import yaml

from scripts.agent_os_notion_lessons_write.admission import REPOSITORY, REPOSITORY_ID, WORKFLOW_REF
from scripts.agent_os_notion_lessons_write.qa_readiness import inspect_completed_run
from scripts.agent_os_required_check import (
    AUTHORITATIVE_STATUS_CONTEXT, attempt_url, certified_attempt,
)

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "agent-os-validation.yml"
PUBLISH_STEPS = ("Publish authoritative aggregate pending status",
                 "Publish terminal authoritative aggregate status")

# GitHub REST readbacks for PR #4417 at its b7559704 head, read 2026-12-21:
# GET /actions/runs/50691610616, GET /pulls/4417 and
# GET /commits/<head>/statuses?per_page=100. Trimmed to the fields CKR5
# reads; every value is as GitHub returned it.
READBACK = {
 '_source': 'GitHub REST readbacks for PR #4417 at b75597041152a3ea9bdae73b942c1ec40346487b, read '
            '2026-12-21. Trimmed to the fields CKR5 reads; values unchanged.',
 'run': {'id': 50691610616,
         'run_attempt': 1,
         'head_sha': 'b75597041152a3ea9bdae73b942c1ec40346487b',
         'status': 'completed',
         'conclusion': 'success',
         'workflow_id': 314047915,
         'path': '.github/workflows/agent-os-validation.yml',
         'event': 'pull_request',
         'repository': {'id': 1289370915},
         'head_repository': {'id': 1289370915},
         'pull_requests': [{'number': 4417}]},
 'pull': {'number': 4417,
          'state': 'open',
          'head': {'sha': 'b75597041152a3ea9bdae73b942c1ec40346487b', 'repo': {'id': 1289370915}},
          'base': {'ref': 'main', 'repo': {'id': 1289370915}}},
 'statuses': [{'id': 62129183219,
               'state': 'success',
               'context': 'agent-os/trusted-aggregate-pilot',
               'target_url': 'https://github.com/Blummer92/agent-os/actions/runs/50691610616',
               'creator': {'login': 'github-actions[bot]', 'id': 41898282}},
              {'id': 62129170979,
               'state': 'success',
               'context': 'agent-os/authoritative-aggregate',
               'target_url': 'https://github.com/Blummer92/agent-os/actions/runs/50691610616',
               'creator': {'login': 'github-actions[bot]', 'id': 41898282}},
              {'id': 62128802606,
               'state': 'pending',
               'context': 'agent-os/authoritative-aggregate',
               'target_url': 'https://github.com/Blummer92/agent-os/actions/runs/50691610616',
               'creator': {'login': 'github-actions[bot]', 'id': 41898282}},
              {'id': 62128801741,
               'state': 'success',
               'context': 'security/snyk (blummer92)',
               'target_url': 'https://app.snyk.io/org/blummer92/pr-checks/f9a7eb69-f451-4a3b-8a6b-fc8e0727aa73',
               'creator': {'login': 'Blummer92', 'id': 32861845}},
              {'id': 62128795768,
               'state': 'success',
               'context': 'AccessLint',
               'target_url': None,
               'creator': {'login': 'accesslint[bot]', 'id': 25971091}},
              {'id': 62128795176,
               'state': 'pending',
               'context': 'security/snyk (blummer92)',
               'target_url': 'https://app.snyk.io/org/blummer92/pr-checks/f9a7eb69-f451-4a3b-8a6b-fc8e0727aa73',
               'creator': {'login': 'Blummer92', 'id': 32861845}},
              {'id': 62128794787,
               'state': 'pending',
               'context': 'AccessLint',
               'target_url': None,
               'creator': {'login': 'accesslint[bot]', 'id': 25971091}}]}

RUN, PULL = READBACK["run"], READBACK["pull"]
HEAD, RUN_ID, ATTEMPT = RUN["head_sha"], RUN["id"], RUN["run_attempt"]
PR_NUMBER = PULL["number"]
STATUSES_PATH = f"/commits/{HEAD}/statuses?per_page=100"


def _workflow_steps() -> dict:
    steps = {}
    for job in yaml.safe_load(WORKFLOW.read_text())["jobs"].values():
        for step in job.get("steps", ()):
            if step.get("name") in PUBLISH_STEPS:
                steps[step["name"]] = step
    return steps


def _render(expression: str, *, run_id: int, run_attempt: int) -> str:
    """Evaluate the four Actions contexts TARGET_URL may use, nothing else."""
    context = {"github.server_url": "https://github.com", "github.repository": REPOSITORY,
               "github.run_id": str(run_id), "github.run_attempt": str(run_attempt)}
    rendered = re.sub(r"\$\{\{\s*([a-z_.]+)\s*\}\}", lambda m: context[m[1]], expression)
    assert "${{" not in rendered
    return rendered


def published_url(run_id: int = RUN_ID, run_attempt: int = ATTEMPT) -> str:
    """The target_url both publish steps would post for this run attempt."""
    urls = {_render(step["env"]["TARGET_URL"], run_id=run_id, run_attempt=run_attempt)
            for step in _workflow_steps().values()}
    assert len(urls) == 1, urls
    return urls.pop()


def _as_published(url: str) -> list:
    """The real statuses, with this repository's publisher posting ``url``."""
    statuses = deepcopy(READBACK["statuses"])
    for status in statuses:
        if status["context"] == AUTHORITATIVE_STATUS_CONTEXT:
            status["target_url"] = url
    return statuses


def _notice(**changes) -> dict:
    """The workflow_run completion event for the real run (rebuilt from it)."""
    run = {**deepcopy(RUN), **changes}
    return {"action": "completed", "repository": {"id": REPOSITORY_ID}, "workflow_run": run}


def _probe(statuses, *, event=None, run=None) -> str:
    pages = {f"/actions/runs/{RUN_ID}": run or RUN, f"/pulls/{PR_NUMBER}": PULL,
             STATUSES_PATH: statuses}
    return inspect_completed_run(
        event or _notice(), event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=lambda path: deepcopy(pages[path]),
    )


def test_both_publish_steps_post_the_same_attempt_url():
    steps = _workflow_steps()
    assert set(steps) == set(PUBLISH_STEPS)
    # One expression: the terminal step only overwrites its own pending status.
    assert len({step["env"]["TARGET_URL"] for step in steps.values()}) == 1
    url = published_url()
    assert url == attempt_url(REPOSITORY, RUN_ID, ATTEMPT)
    assert certified_attempt({"target_url": url}, REPOSITORY) == (RUN_ID, ATTEMPT)
    assert certified_attempt({"target_url": published_url(RUN_ID, 2)}, REPOSITORY) == (RUN_ID, 2)


def test_real_readback_as_github_returned_it_is_refused():
    """The live status names only the run, so it certifies no attempt."""
    trusted = next(s for s in READBACK["statuses"]
                   if s["context"] == AUTHORITATIVE_STATUS_CONTEXT and s["state"] == "success")
    assert trusted["target_url"] == f"https://github.com/{REPOSITORY}/actions/runs/{RUN_ID}"
    assert certified_attempt(trusted, REPOSITORY) is None
    assert _probe(READBACK["statuses"]) == "required-aggregate-not-established"


def test_real_readback_with_the_published_url_passes_ingress():
    # Every ingress check passes; the hosted probe has no protected QA ports,
    # so it stops at its default refusal and grants nothing.
    assert _probe(_as_published(published_url())) == "independent-lesson-finding-unavailable"


@pytest.mark.parametrize("case", [
    "re-run-attempt", "other-run", "pending-only", "aggregate-skipped",
    "untrusted-publisher", "wrong-publisher-id", "other-repository", "newer-failure",
])
def test_published_url_still_refuses_unproven_aggregates(case):
    statuses = _as_published(published_url())
    trusted = [s for s in statuses if s["context"] == AUTHORITATIVE_STATUS_CONTEXT]
    success = next(s for s in trusted if s["state"] == "success")
    event, run = None, None
    if case == "re-run-attempt":
        # Attempt 2 is newest; the status still certifies attempt 1.
        event, run = _notice(run_attempt=2), {**RUN, "run_attempt": 2}
    elif case == "other-run":
        success["target_url"] = published_url(RUN_ID + 1, ATTEMPT)
    elif case == "pending-only":
        statuses.remove(success)
    elif case == "aggregate-skipped":
        # A Draft run skips the aggregate gate and publishes no status.
        statuses = [s for s in statuses if s not in trusted]
    elif case == "untrusted-publisher":
        success["creator"] = {"login": "Blummer92", "id": 32861845}
    elif case == "wrong-publisher-id":
        success["creator"] = {"login": "github-actions[bot]", "id": 1}
    elif case == "other-repository":
        success["target_url"] = attempt_url("mallory/agent-os", RUN_ID, ATTEMPT)
    elif case == "newer-failure":
        statuses.insert(0, {**success, "id": success["id"] + 1, "state": "failure"})
    assert _probe(statuses, event=event, run=run) == "required-aggregate-not-established"
