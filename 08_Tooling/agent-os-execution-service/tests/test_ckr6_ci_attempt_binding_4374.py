"""#4374: CI failure evidence binds to the recorded run attempt.

A benign rerun between the run read and the jobs read must not let jobs
from a newer attempt be recorded under the older attempt identity.
"""
from __future__ import annotations

import pytest

from agent_os_execution_service.ckr6_production.ci_failure_source import (
    TrustedCIFailureSource,
)
from agent_os_execution_service.ckr6_production.github_transport import (
    GitHubRestTransport,
    GitHubTransportError,
)
from test_ckr6_ci_failure_source import RunTransport
from test_ckr6_trusted_host import HEAD_B, PR, meta


class AttemptTransport(RunTransport):
    def __init__(self):
        super().__init__()
        self.job_attempts = []

    def list_run_jobs(self, run_id, *, attempt=None):
        self.job_attempts.append(attempt)
        return super().list_run_jobs(run_id)


def test_jobs_are_read_for_exact_recorded_attempt_and_run_reread():
    transport = AttemptTransport()
    transport.run_attempt = 3
    failure = TrustedCIFailureSource(transport).register(meta(), PR, "9001")
    assert failure is not None
    assert failure.attempt_id == "ci-9001-attempt-3"
    assert transport.job_attempts == [3]
    assert transport.reads == ["pull", "run", "jobs", "run"]


def test_rerun_during_jobs_read_refuses_stale_attempt_evidence():
    class Rerunning(AttemptTransport):
        def list_run_jobs(self, run_id, *, attempt=None):
            jobs = super().list_run_jobs(run_id, attempt=attempt)
            self.run_attempt += 1  # benign rerun lands mid-observation
            return jobs

    assert TrustedCIFailureSource(Rerunning()).register(meta(), PR, "9001") is None


def test_head_move_during_jobs_read_refuses_evidence():
    class HeadMoving(AttemptTransport):
        def read_workflow_run(self, run_id):
            run = super().read_workflow_run(run_id)
            if "jobs" in self.reads:
                run["head_sha"] = HEAD_B
            return run

    assert TrustedCIFailureSource(HeadMoving()).register(meta(), PR, "9001") is None


def test_job_from_other_attempt_is_refused():
    class WrongAttemptJobs(AttemptTransport):
        def list_run_jobs(self, run_id, *, attempt=None):
            jobs = super().list_run_jobs(run_id, attempt=attempt)
            return [dict(job, run_attempt=99) for job in jobs]

    with pytest.raises(ValueError, match="ci-job-evidence-invalid"):
        TrustedCIFailureSource(WrongAttemptJobs()).register(meta(), PR, "9001")


class _Http:
    def __init__(self):
        self.paths = []

    def request(self, method, url, *, headers, body=None):
        from agent_os_execution_service.ckr6_production.http import HttpResponse

        self.paths.append(url)
        return HttpResponse(200, {}, b'{"total_count": 0, "jobs": []}')


def test_transport_attempt_jobs_use_attempts_endpoint():
    http = _Http()
    transport = GitHubRestTransport(
        http, repository="Blummer92/agent-os", token_source=lambda: "t")
    assert transport.list_run_jobs("9001", attempt=3) == []
    assert "/actions/runs/9001/attempts/3/jobs" in http.paths[-1]
    assert transport.list_run_jobs("9001") == []
    assert "/actions/runs/9001/jobs?filter=latest" in http.paths[-1]
    for bad in (0, -1, True, "3"):
        with pytest.raises(GitHubTransportError):
            transport.list_run_jobs("9001", attempt=bad)
