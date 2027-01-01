"""Workflow QA evidence must have a live, explicit PR association."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService

HEAD = "a" * 40
WORKFLOW = "agent-os-ckr6-mutation-gate.yml"
PULL = {"number": 4571, "head": {"sha": HEAD, "ref": "fix/4570-retire-ckr6-mutation-gate"}}


class Runs:
    def __init__(self, listed, live):
        self.listed, self.live = listed, live
        self.read_ids = []

    def list_workflow_runs(self, workflow, query):
        assert workflow == WORKFLOW
        assert query["head_sha"] == HEAD
        return {"workflow_runs": self.listed}

    def read_workflow_run(self, run_id):
        self.read_ids.append(run_id)
        return self.live


def run(prs, *, run_id=91):
    return {
        "id": run_id,
        "head_sha": HEAD,
        "head_branch": PULL["head"]["ref"],
        "event": "pull_request",
        "path": f".github/workflows/{WORKFLOW}",
        "pull_requests": prs,
    }


def select(listed, live):
    transport = Runs(listed, live)
    service = object.__new__(Ckr6AutonomyService)
    service._transport = transport
    result = service._latest_run(PULL, WORKFLOW)
    return result, transport.read_ids


def test_exact_pr_association_is_accepted_on_listing_and_live_read():
    good = run([{"number": 4571}])
    result, reads = select([good], good)
    assert result == good
    assert reads == ["91"]


@pytest.mark.parametrize("association", [
    None, [], [{"number": 9999}], [{"number": "4571"}],
    [{"number": True}], [{}], "4571",
])
def test_unassociated_list_run_is_never_read(association):
    result, reads = select([run(association)], run([{"number": 4571}]))
    assert result is None
    assert reads == []


@pytest.mark.parametrize("association", [
    None, [], [{"number": 9999}], [{"number": "4571"}], [{"number": True}],
])
def test_live_read_must_preserve_exact_pr_association(association):
    result, reads = select([run([{"number": 4571}])], run(association))
    assert result is None
    assert reads == ["91"]


def test_wrong_pr_run_cannot_mask_correct_run():
    correct = run([{"number": 4571}], run_id=90)
    wrong = run([{"number": 9999}], run_id=91)
    result, reads = select([wrong, correct], correct)
    assert result == correct
    assert reads == ["90"]


def test_live_run_id_change_is_rejected():
    result, reads = select([run([{"number": 4571}])], run([{"number": 4571}], run_id=92))
    assert result is None
    assert reads == ["91"]
