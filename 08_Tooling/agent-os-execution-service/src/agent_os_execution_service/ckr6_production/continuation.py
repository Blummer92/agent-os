"""Connect one owner-approved assignment to the existing production components.

The owner-installed ``/opt/agent-os/ckr6_host_bindings.py`` supplies the facts only
a deployment has: the Scheduler claim, the isolated checkout, the worker settings
and the current publication grant. Everything that can be checked in this repository
is composed here, so that file stays small and holds no lifecycle logic.

Two processes use one ``AssignmentConnection``, each with its own credential:

* ``reconcile`` calls ``install``. It launches the worker and completes the
  assignment. It never holds the credential that can write Git objects.
* ``publish-result`` calls ``publish``. It never launches a worker.

There is no scheduler, queue, retry loop or approval here. One connection serves
one assignment; another assignment needs its own claim, checkout and connection.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from ..ckr6_scheduler_dispatch import (
    require_completed_coding_task, run_verified_head_coding_stage, scheduler_claim_guard,
)
from ..coding_worker_claude_scheduler_host import ProtectedClaudeCodingWorkerHost
from ..coding_worker_contract import CodingWorkerOperation, CodingWorkerRequest
from ..coding_worker_lesson_session import LessonTask
from ..coding_worker_sandbox import require_installed
from ..coding_worker_workspace import GitWorkspace, WorkerOutputReceipts
from ..lesson_reader_composition import SelectedLessonRowReader
from .assignment_completion import AssignmentCompletion
from .challenge_wiring import host_challenge_settings
from .host import TrustedTaskMetadata
from .journal import FileTaskRequestJournal

# Host secrets a worker must never receive, by the names this repository uses.
_HOST_SECRET_PREFIXES = ("AGENT_OS_", "GITHUB_", "GH_", "NOTION_")


class ConnectionInvalid(ValueError):
    """The installed binding did not supply the exact protected parts."""


class AssignmentConnection:
    """One assignment's Scheduler claim, checkout, worker, receipts and publication."""

    def __init__(self, *, scheduler_repository: Any, scheduler_claim: dict,
                 worker_request: CodingWorkerRequest, task_metadata: TrustedTaskMetadata,
                 lesson_reader: SelectedLessonRowReader, workspace: GitWorkspace,
                 output_journal: FileTaskRequestJournal, worker_environment: dict[str, str],
                 **worker_settings: Any) -> None:
        if (type(scheduler_claim) is not dict or type(worker_request) is not CodingWorkerRequest
                or scheduler_claim.get("request_id") != worker_request.request_id
                or type(task_metadata) is not TrustedTaskMetadata
                or type(lesson_reader) is not SelectedLessonRowReader
                or type(workspace) is not GitWorkspace
                or type(output_journal) is not FileTaskRequestJournal):
            raise ConnectionInvalid("ckr6-connection-parts-invalid")
        # ``None`` would hand the worker this process's whole environment.
        if type(worker_environment) is not dict or any(
                str(name).upper().startswith(_HOST_SECRET_PREFIXES) for name in worker_environment):
            raise ConnectionInvalid("ckr6-connection-worker-environment-untrusted")
        self._repository = scheduler_repository
        self._claim = dict(scheduler_claim)
        self._request = worker_request
        self._metadata = task_metadata
        self._lesson_reader = lesson_reader
        self._receipts = WorkerOutputReceipts(output_journal, workspace)
        self._launcher = (worker_settings.get("executable_path"), workspace.work_tree)
        # F3: lesson-challenge sink installed from host env, default off.
        # Explicit worker_settings win; the worker never sees this config.
        settings = {**host_challenge_settings(os.environ), **worker_settings}
        self._worker = ProtectedClaudeCodingWorkerHost(
            request=worker_request, workflow_id=self._claim["workflow_id"],
            expected_owner=self._claim["owner"], working_directory=workspace.work_tree,
            receipt_writer=self._receipts.write, receipt_reader=self._receipts.read,
            workspace_reader=workspace, environment=worker_environment, **settings)

    def repair_metadata(self, service: Any) -> TrustedTaskMetadata:
        """A repair's task identity: the owner assignment, with its approved lesson hints.

        CI evidence, lesson selection and publication are bound to the owner's
        assignment, not to the repair's Scheduler task, so all three use this.
        """
        from .autonomous_producer import approved_lesson_hints
        from .task_approval import _read_criteria

        pr_number = self._claim["pr_number"]
        head = service._transport.read_pull(pr_number)["head"]["sha"]
        hints, _ = approved_lesson_hints(
            service.assignment(self._claim["repository"], pr_number),
            _read_criteria(service._transport, service._current_binding(pr_number, head)))
        return replace(self._metadata, task_id=self._claim["assignment_id"],
                       hints={name: tuple(values) for name, values in hints.items() if values})

    def repair_ports(self, coder: Any) -> dict[str, Any]:
        """The host's repair runner for a REPAIR assignment; nothing for any other."""
        if self._request.operation is not CodingWorkerOperation.REPAIR:
            return {}
        from ..ckr6_github_bridge import _request, parse_envelope
        from ..ckr6_scheduler_dispatch import ProtectedCIRepairBindings, bind_ci_repair_runner
        from .debugging import invocation_for_failure

        def read_existing_repair(failure: Any) -> ProtectedCIRepairBindings | None:
            if (failure.attempt_id != self._request.normalized_failure_evidence_id_or_none
                    or failure.head_sha != self._claim["head_sha"]
                    or failure.pr_number != self._claim["pr_number"]):
                return None
            return ProtectedCIRepairBindings(
                repository=self._repository, scheduler_claim=self._claim,
                worker_request=self._request, protected_claude_host=self._worker)

        def lesson_task(failure: Any) -> LessonTask:
            """The question CKR6 was asked for this failed attempt."""
            envelope = parse_envelope(invocation_for_failure(failure, "repair").envelope_payload())

            def require_current() -> None:
                if coder.read_verified_failed_attempt(failure.attempt_id) != failure:
                    raise ConnectionInvalid("ckr6-repair-attempt-stale")

            return LessonTask(_request(envelope), failure.repository, failure.issue_number,
                              failure.head_sha, require_current)

        return {"trusted_repair_runner": bind_ci_repair_runner(
            read_existing_repair=read_existing_repair,
            verify_current_failure=coder.read_verified_failed_attempt,
            guidance_reader=self._lesson_reader, lesson_task=lesson_task,
            execute_lesson_read=self._lesson_reader.execute_read)}

    def _repair_wake(self, service: Any, host: Any) -> Callable[[Any, int, str], bool]:
        """Run the confirmed repair for its own failed run, and nothing for any other."""
        from workflow_scheduler.models import TaskStatus
        from .autonomous_service import bind_ci_debugging_callback

        refused: list[str] = []
        inner = bind_ci_debugging_callback(host, refused=refused.append)
        attempt = self._request.normalized_failure_evidence_id_or_none or ""

        def wake(assignment: Any, pr_number: int, run_id: str) -> bool:
            task = self._repository.get_task(self._request.task_id)
            if (task is None or task.status not in (TaskStatus.DRAFT, TaskStatus.RUNNING)
                    or not attempt.startswith(f"ci-{run_id}-attempt-")):
                return False  # settled, or a failure the owner has not confirmed: post nothing
            refused.clear()
            host.start_task(self.repair_metadata(service))
            if inner(assignment, pr_number, run_id):
                return True
            reason = refused[-1] if refused else "unconfirmed"
            raise ValueError("ckr6-repair-not-completed: " + reason)

        return wake

    def install(self, service: Any, *, trusted_coder_host: Any,
                read_verified_qa: Callable[[str], Any], read_transport: Any,
                git_reader: Any, audit_log: Any) -> None:
        """Bind coding and completion to ``reconcile``. Grants nothing by itself.

        Refuses before any claim is used unless the worker would run in its sandbox.
        """
        require_installed(*self._launcher)

        # REPAIR is resumed only after independent failed-CI observation,
        # not by the ordinary successful-head coding callback. Both modes
        # reuse the same protected host, Scheduler and original owner claim.
        ci_callback = None
        if self._request.operation is CodingWorkerOperation.REPAIR:
            from .host import TrustedCoderHost
            if (type(trusted_coder_host) is not TrustedCoderHost
                    or not callable(getattr(trusted_coder_host, "_trusted_repair_runner", None))):
                raise ConnectionInvalid("ckr6-repair-runner-not-installed")
            # Coder owns ProductionCkr6Service; autonomous reconciliation
            # owns Ckr6AutonomyService. They are deliberately different
            # services/credential domains. Verify the original host type
            # instead of erroneously requiring the two objects be identical.
            from .factory import ProductionCkr6Service
            if type(getattr(trusted_coder_host, "_service", None)) is not ProductionCkr6Service:
                raise ConnectionInvalid("ckr6-repair-host-service-mismatch")
            ci_callback = self._repair_wake(service, trusted_coder_host)

        def lesson_task() -> LessonTask:
            """The approved task as the producer asked it, from current owner approval."""
            from ..ckr6_github_bridge import _request
            from .autonomous_producer import approved_lesson_request
            from .task_approval import _read_criteria

            pr_number, head = self._claim["pr_number"], self._claim["head_sha"]
            admitted = service.verify_coding_head(pr_number, head)

            def require_current() -> None:
                if service.verify_coding_head(pr_number, head) != admitted:
                    raise ConnectionInvalid("ckr6-connection-admission-changed")

            envelope, groups = approved_lesson_request(
                service.assignment(self._claim["repository"], pr_number),
                _read_criteria(read_transport, admitted[1]),
                pr_number=pr_number, head_sha=head)
            return LessonTask(replace(_request(envelope), approved_criterion_groups=groups),
                              self._claim["repository"], self._claim["issue_number"], head, require_current)

        def on_verified_head(proof: Any) -> bool:
            if self._request.operation is CodingWorkerOperation.REPAIR:
                return False
            outcome = run_verified_head_coding_stage(
                service=service, pr_number=self._claim["pr_number"], head_sha=proof.head_sha,
                scheduler_claim=self._claim, worker_request=self._request,
                repository=self._repository,
                **self._worker.trusted_scheduler_ports(self._lesson_reader, lesson_task=lesson_task))
            if "adapter_blocked" in (getattr(outcome, "blockers", None) or ()):
                # The task is now governance-blocked and later ticks cannot say why.
                raise ValueError(f"ckr6-coding-worker-blocked: {outcome.error}")
            # Recovery of the original claim from its receipt returns True.
            return outcome is True or getattr(outcome, "status", None) == "pass"

        service.install_continuation(
            on_verified_head=on_verified_head,
            scheduler_claim_ready=scheduler_claim_guard(
                repository=self._repository, scheduler_claim=self._claim,
                worker_request=self._request),
            completion=AssignmentCompletion(
                scheduler_repository=self._repository, scheduler_claim=self._claim,
                task_metadata=self._metadata, trusted_coder_host=trusted_coder_host,
                read_verified_qa=read_verified_qa, transport=read_transport, audit_log=audit_log,
                verify_published_output=lambda head: self._published(git_reader, head)),
            on_verified_ci_failure=ci_callback)

    def _published(self, git_reader: Any, head: str) -> bool:
        from ..ckr6_scoped_publisher import published_output_matches

        return published_output_matches(
            git_reader, repository=self._claim["repository"], start=self._claim["head_sha"],
            head=head, files=self._receipts.files(self._request))

    def publish(self, service: Any, *, current_publish_grant: Callable[[], object],
                read_transport: Any, git_transport: Any,
                read_verified_failed_attempt: Callable[[str], object] | None = None) -> str:
        """Put the settled output on the PR branch at most once, and say where it stands.

        An uncertain update is settled by reading the branch. Repeating the
        command is safe: GitHub moves the branch only from the claim head, and
        only while the grant ref is unchanged. One publication uses the grant
        up: a branch that was reset to the claim head needs a new request.
        """
        from scripts.agent_os_github_git_objects.transport import GitObjectTransportError
        from ..ckr6_scoped_publisher import (
            PublicationBlocked, publish_verified_head_result, publish_verified_repair_result,
        )

        def live_head() -> str:
            pull = read_transport.read_pull(self._claim["pr_number"])
            # The output belongs on the approved branch: a reassociated PR
            # head with matching content is not this writer's publication.
            if pull["head"].get("ref") != service._approval(
                    self._claim["repository"], self._claim["pr_number"]).head_ref:
                raise PublicationBlocked("ckr6-publish-branch-mismatch")
            return pull["head"]["sha"]

        def published(state: str) -> str:
            self._receipts.record_published(self._request)
            return state

        if require_completed_coding_task(self._repository, self._claim) is None:
            raise PublicationBlocked("ckr6-publish-claim-not-settled")
        head = live_head()
        if head != self._claim["head_sha"]:
            if self._published(git_transport, head):
                return published("result-already-published")
            raise PublicationBlocked("ckr6-publish-head-moved")
        if self._receipts.was_published(self._request):
            raise PublicationBlocked("ckr6-publish-grant-already-used")
        result = self._receipts.read(self._request)
        if result is None:
            raise PublicationBlocked("ckr6-publish-output-unrecorded")
        if not self._receipts.files(self._request):
            raise PublicationBlocked("ckr6-publish-output-unsupported")
        try:
            publisher = publish_verified_head_result
            options = {}
            if self._request.operation is CodingWorkerOperation.REPAIR:
                if not callable(read_verified_failed_attempt):
                    raise PublicationBlocked("ckr6-repair-publish-failure-reader-missing")
                publisher = publish_verified_repair_result
                options["read_verified_failure"] = read_verified_failed_attempt
                options["task_metadata"] = self.repair_metadata(service)
            outcome = publisher(
                service=service, scheduler_claim=self._claim, worker_request=self._request,
                worker_result=result, repository=self._repository,
                verified_worker_readback=self._worker.verify_settled_result,
                read_verified_file_bytes=self._receipts.read_recorded_bytes,
                current_publish_grant=current_publish_grant, git_transport=git_transport,
                **options)
        except GitObjectTransportError:
            outcome = None
        # Even a reported REF_UPDATED is settled by PR-head readback before
        # the grant is recorded used: a transport that reports success
        # without the branch moving must not burn the one publication.
        head = live_head()
        if head != self._claim["head_sha"] and self._published(git_transport, head):
            return published("result-published")
        return "result-publication-unconfirmed"


@dataclass(frozen=True, slots=True)
class ResultPublication:
    """What the installed ``load_result_publication(service)`` returns.

    ``current_publish_grant`` is the owner's separate decision, read live each
    time. Coding approval never implies it.
    """

    connection: AssignmentConnection
    current_publish_grant: Callable[[], object]
    # Trusted owner-installed reader, mandatory only for protected CI REPAIR.
    read_verified_failed_attempt: Callable[[str], object] | None = None


def git_objects(token: str) -> Any:
    """The existing Git object transport for one credential.

    PyGithub repeats a failed POST by default. A write whose response was lost
    must be settled by reading, so that is switched off here.
    """
    from github import Auth, Github
    from scripts.agent_os_github_git_objects.transport import PyGithubGitObjectTransport

    if type(token) is not str or not token.strip():
        raise ConnectionInvalid("ckr6-connection-git-credential-missing")
    return PyGithubGitObjectTransport(Github(auth=Auth.Token(token), timeout=30, retry=None))


__all__ = ["AssignmentConnection", "ConnectionInvalid", "ResultPublication", "git_objects"]
