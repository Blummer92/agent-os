"""Opt-in protected-host composition of #722 Claude Code with the Scheduler claim.

Only the existing Scheduler's claimed dispatch may reach the bounded POSIX
process runner. A protected host owns its separate durable receipt reader/writer,
current Git/workspace readback, provider attestation, and task admission.
This module does not register a CLI adapter, discover credentials, authorize
a new task, provide a recovery retry, or accept worker assertions as QA.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
import secrets

from workflow_scheduler.execution.claude_code_executor_adapter import ClaudeLessonLaunch
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from workflow_scheduler.execution.posix_process_adapter import (
    MAX_ARGUMENT_BYTES,
    MAX_COMMAND_BYTES,
    run_bounded_posix_process,
)

from .coding_worker_claude_adapter import (
    build_claude_coding_worker_invocation,
    normalize_claude_coding_worker_result,
    refused_admission_result,
)
from .coding_worker_contract import CodingWorkerRequest, CodingWorkerResult
from .coding_worker_lesson_session import (
    EVIDENCE_SCHEMA, LessonSession, LessonSessionRefused, LessonTask, lesson_endpoint,
)
from .scheduler_coding_worker_adapter import GovernedCodingWorkerTaskAdapter

# A lesson launch prints every event, including the files the worker read.
_MAX_LESSON_OUTPUT_BYTES = 8 * 1024 * 1024
# The packet still states the original objective. Without this a worker sees it
# already applied at the failed head and reports that no change is needed.
_REPAIR_INSTRUCTION = (
    "The objective was already applied at this head and validation then failed. Repair "
    "that failure with further edits; finding the objective already present is not a "
    "reason to report no-change-needed. Use the failed check and step names. Read and "
    "change only allowed_paths; if the fix needs another file, or you cannot tell what "
    "to change, report blocked and say why. No Git, shell, tests or external writes.")


@dataclass(frozen=True, slots=True)
class CodingWorkerWorkspaceReadback:
    """Host-observed facts, never copied from a provider result or task payload."""

    repository: str
    base_sha: str
    workspace_identity: str
    changed_paths: tuple[str, ...]


class ProtectedClaudeCodingWorkerHost:
    """One claim-bound Claude implementation stage and read-only recovery seam.

    The receipt ports must be durable and host-owned; the workspace port must
    observe the real checkout independently of the provider. No self-reported
    changed paths or locally fabricated receipts qualify as verification.
    """

    def __init__(
        self,
        *,
        request: CodingWorkerRequest,
        workflow_id: str,
        expected_owner: str,
        implementation_packet: Mapping[str, object],
        packet_source_fingerprint: str,
        source_identity_fingerprint: str,
        executable_path: str,
        observed_version: str,
        authenticated: bool,
        working_directory: str,
        receipt_writer: Callable[[CodingWorkerRequest, CodingWorkerResult], None],
        receipt_reader: Callable[[CodingWorkerRequest], CodingWorkerResult | None],
        workspace_reader: Callable[[CodingWorkerRequest], CodingWorkerWorkspaceReadback],
        timeout_seconds: float = 120.0,
        max_turns: int = 8,
        environment: dict[str, str] | None = None,
        lesson_challenge_review_sink: Callable[[CodingWorkerRequest, tuple[dict[str, object], ...]], None] | None = None,
        lesson_challenge_mode: str = "off",
    ) -> None:
        if type(request) is not CodingWorkerRequest:
            raise TypeError("exact CodingWorkerRequest required")
        if not callable(receipt_writer) or not callable(receipt_reader) or not callable(workspace_reader):
            raise TypeError("separate protected receipt and workspace readback ports are required")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 300:
            raise ValueError("timeout_seconds must be within the bounded policy")
        if environment is not None and (
            type(environment) is not dict
            or any(type(key) is not str or type(value) is not str for key, value in environment.items())
        ):
            raise TypeError("environment must be a protected-host string mapping")
        # An explicit owner-installed *durable private review* port is required
        # to retain agent critiques. This is not a Notion write credential;
        # model content can never select the mode or install the port.
        if type(lesson_challenge_mode) is not str or lesson_challenge_mode not in ("off", "request-review"):
            raise ValueError("lesson-challenge-mode-unsupported")
        if lesson_challenge_mode == "request-review" and not callable(lesson_challenge_review_sink):
            raise ValueError("lesson-challenge-review-sink-required")
        if lesson_challenge_mode == "off" and lesson_challenge_review_sink is not None:
            raise ValueError("lesson-challenge-review-mode-required")
        self._lesson_challenge_mode = lesson_challenge_mode
        self._lesson_challenge_review_sink = lesson_challenge_review_sink
        self.request = request
        self._receipt_writer = receipt_writer
        self._receipt_reader = receipt_reader
        self._workspace_reader = workspace_reader
        self._timeout_seconds = timeout_seconds
        self._environment = dict(environment) if environment is not None else None
        # Freeze original host-owned launch parameters, never accept replacements
        # from worker output, GitHub comments or task payloads.
        self._launch_settings = dict(
            request=request,
            implementation_packet=dict(implementation_packet),
            packet_source_fingerprint=packet_source_fingerprint,
            source_identity_fingerprint=source_identity_fingerprint,
            executable_path=executable_path,
            observed_version=observed_version,
            authenticated=authenticated,
            working_directory=working_directory,
            max_turns=max_turns,
        )
        self.invocation = self._build_invocation()

        self.adapter = GovernedCodingWorkerTaskAdapter(
            request=request,
            workflow_id=workflow_id,
            expected_owner=expected_owner,
            invoke=self._invoke,
            verify=self._verify,
        )

    @staticmethod
    def _check_native_limits(native: object) -> None:
        from .coding_worker_handoff_budget import measure_native_argv
        measure_native_argv(native.argv, native.prompt)

    def _build_invocation(self, *, advisory_context: str | None = None,
                          implementation_packet: Mapping[str, object] | None = None,
                          lesson: ClaudeLessonLaunch | None = None):
        settings = dict(self._launch_settings)
        if advisory_context is not None:
            settings["advisory_context"] = advisory_context
        if implementation_packet is not None:
            settings["implementation_packet"] = dict(implementation_packet)
        invocation = build_claude_coding_worker_invocation(**settings, lesson=lesson)
        self._check_native_limits(invocation.native_invocation)
        return invocation

    def guided_launcher(self, request: CodingWorkerRequest, carriage: object,
                        *, failure: object | None = None,
                        lesson: tuple[Callable[[], LessonTask], Callable] | None = None):
        """The ONE existing Claude guided launcher, also for verified CI REPAIR.

        CKR6 Scheduler independently verifies the prompt and records its
        text-free guidance identity before the one-use launch. A trusted
        failed-attempt record may add bounded diagnostic data; it never
        grants scope or execution authority.

        ``lesson`` is the admitted task and the canonical lesson read. With it,
        the worker must also assess these lessons itself, in the same session,
        before the host lets it edit.
        """
        from .ckr6_scheduler_dispatch import GuidanceCarriage
        if (request is not self.request or type(carriage) is not GuidanceCarriage
                or carriage.status != "sufficient" or not carriage.guidance
                or not carriage.context):
            raise ValueError("guided-Claude-launch-unbound")
        packet = None
        if failure is not None:
            # The canonical launch already carries verified CKR6 context,
            # approved paths and no-write rules. Avoid duplicating them.
            packet = self._repair_packet(
                request, failure, "Apply CKR6 guidance. " + _REPAIR_INSTRUCTION)
        # The same check runs again under the claim. Here a stray file costs nothing.
        baseline = self._workspace_reader(request)
        if not self._readback_identity(baseline) or baseline.changed_paths:
            raise ValueError("coding-worker-checkout-not-clean")
        session = launch = None
        if lesson is not None:
            read_task, execute_read = lesson
            try:
                task = read_task()
            except Exception:
                raise ValueError("guided-Claude-lesson-task-unavailable") from None
            # The continuation's approved task is a host capability, not
            # worker input. Reject a changed grant BEFORE building a runnable
            # launch; the session tools must recheck it during execution.
            try:
                task.require_current()
            except Exception:
                raise ValueError("guided-Claude-lesson-task-not-current") from None
            session = LessonSession(task=task, guidance=carriage.guidance, attempt=request.request_id,
                                    execute_read=execute_read)
            launch = ClaudeLessonLaunch(
                session_id=session.session_id, model=(self._environment or {}).get("ANTHROPIC_MODEL", ""),
                socket_path=f"/tmp/agent-os-lesson-{secrets.token_hex(8)}/s")
        native = self._build_invocation(
            advisory_context=carriage.context,
            implementation_packet=packet, lesson=launch,
        ).native_invocation
        from .coding_worker_handoff_budget import verify_guided_native_handoff
        verify_guided_native_handoff(
            native.argv, native.prompt, verified_advisory_context=carriage.context,
        )
        if session is None:
            return native.prompt, lambda: self._invoke_native(request, native)
        return native.prompt, lambda: self._invoke_native(request, native, launch, session)

    def unguided_repair_launcher(self, request: CodingWorkerRequest, failure: object):
        """A verified CI repair for which CKR6's complete search found no applicable lesson.

        There is nothing to assess, so there is no lesson lock. Returns
        ``(prompt, run)`` like ``guided_launcher`` and starts nothing.
        """
        if request is not self.request:
            raise ValueError("unguided-Claude-repair-unbound")
        packet = self._repair_packet(
            request, failure, "CKR6 found no applicable lesson. " + _REPAIR_INSTRUCTION)
        baseline = self._workspace_reader(request)
        if not self._readback_identity(baseline) or baseline.changed_paths:
            raise ValueError("coding-worker-checkout-not-clean")
        native = self._build_invocation(implementation_packet=packet).native_invocation
        return native.prompt, lambda: self._invoke_native(request, native)

    def _repair_packet(self, request: CodingWorkerRequest, failure: object,
                       instruction: str) -> dict[str, object]:
        from .coding_worker_contract import CodingWorkerOperation
        from .ckr6_production.debugging import VerifiedDebuggingFailure

        if (request.operation is not CodingWorkerOperation.REPAIR
                or type(failure) is not VerifiedDebuggingFailure
                or request.normalized_failure_evidence_id_or_none != failure.attempt_id):
            raise ValueError("guided-Claude-repair-unbound")
        failure.validate()
        packet = dict(self._launch_settings["implementation_packet"])
        if "verified_ci_failure" in packet or "repair_instruction" in packet:
            raise ValueError("guided-Claude-repair-packet-conflict")
        packet["verified_ci_failure"] = {
            "attempt_id": failure.attempt_id,
            "head_sha": failure.head_sha,
            "pr_number": failure.pr_number,
            "failed_hypothesis": failure.failed_hypothesis,
            "result_summary": failure.result_summary,
        }
        packet["repair_instruction"] = instruction
        return packet

    def trusted_scheduler_ports(self, lesson_reader: object, *,
                                lesson_task: Callable[[], LessonTask]) -> dict[str, object]:
        """Install already-canonical host reads into either existing Scheduler route.

        This returns callbacks, not a worker dispatch or any new authority.
        No provider execution occurs until the Scheduler reserves a single-use
        claim and independently verifies the generated prompt.

        ``lesson_task`` is required: every guided launch is a locked lesson
        session, never a silently unlocked one. A signed ``not-needed``
        still starts through ``provider_invoke``.
        """
        if not callable(lesson_task):
            raise TypeError("lesson-task-required")
        from .lesson_reader_composition import SelectedLessonRowReader
        if type(lesson_reader) is not SelectedLessonRowReader:
            raise TypeError("canonical-selected-lesson-reader-required")
        return {
            "provider_invoke": self._invoke,
            "verify_result": self._verify,
            "read_result": self._receipt_reader,
            "guidance_reader": lesson_reader,
            "guided_launcher": partial(
                self.guided_launcher, lesson=(lesson_task, lesson_reader.execute_read)),
        }

    def _readback_identity(self, observation: object) -> bool:
        request = self.request
        return (
            type(observation) is CodingWorkerWorkspaceReadback
            and observation.repository == request.repository
            and observation.base_sha == request.base_sha
            and observation.workspace_identity == request.workspace_identity
            and type(observation.changed_paths) is tuple
            and all(type(p) is str and p and not p.startswith("/") and "\\" not in p
                    and all(part not in ("", ".", "..") for part in p.split("/"))
                    for p in observation.changed_paths)
            and len(set(observation.changed_paths)) == len(observation.changed_paths)
        )

    def _invoke(self, request: CodingWorkerRequest) -> CodingWorkerResult:
        return self._invoke_native(request, self.invocation.native_invocation)

    def _invoke_native(self, request: CodingWorkerRequest, native,
                       launch: ClaudeLessonLaunch | None = None,
                       session: LessonSession | None = None) -> CodingWorkerResult:
        if request is not self.request:
            raise ExternalExecutionOutcomeUncertain("coding-worker-host-request-mismatch")
        # This read is after the Scheduler's durable dispatch reservation.
        # A dirty/wrong checkout never authorizes launching a provider.
        baseline = self._workspace_reader(request)
        if not self._readback_identity(baseline) or baseline.changed_paths:
            raise ExternalExecutionOutcomeUncertain("coding-worker-host-preflight-unconfirmed")
        try:
            with nullcontext() if session is None else lesson_endpoint(session, launch.socket_path):
                outcome = run_bounded_posix_process(
                    native.argv,
                    cwd=native.working_directory,
                    env=self._environment,
                    timeout_seconds=self._timeout_seconds,
                    max_output_bytes=65_536 if session is None else _MAX_LESSON_OUTPUT_BYTES,
                    stdin_bytes=native.prompt.encode("utf-8"),
                )
        except Exception:
            # An error after attempted spawn can conceal live side effects.
            raise ExternalExecutionOutcomeUncertain("coding-worker-native-outcome-uncertain") from None
        # A timed-out or cancelled worker may have edited files despite a
        # clean process reap. Hold the original claim for independent
        # reconciliation rather than settling its normalized failure.
        if (
            not outcome.started
            or not outcome.termination_confirmed
            or not outcome.child_exit_observed
            or not outcome.communication_completed
            or outcome.possible_partial_effects
            or outcome.timeout_observed
            or outcome.cancellation_requested
            or outcome.stdout_truncated
            or outcome.stderr_truncated
        ):
            raise ExternalExecutionOutcomeUncertain("coding-worker-native-termination-unconfirmed")
        # Success from a worker that was not offered its whole prompt is not an
        # answer to this request, yet it may have edited files.
        if outcome.return_code == 0 and outcome.stdin_delivered is not True:
            raise ExternalExecutionOutcomeUncertain("coding-worker-native-prompt-undelivered")
        stdout, evidence, refused = outcome.stdout_text.encode("utf-8"), (), None
        if session is not None and outcome.return_code != 0:
            stdout = b""  # events, not a result; the exit status alone classifies this failure
            # Retain text-free lesson evidence so audit can distinguish
            # locked-then-crashed from never-assessed (F-09). Challenges from
            # this unverified stream are counted, never sunk as verified.
            evidence = ({"schema": EVIDENCE_SCHEMA, "outcome": "execution-failure",
                         "session_id": session.session_id,
                         "exit_code": outcome.return_code,
                         "unverified_challenge_count": len(session.challenge_proposals)},)
        elif session is not None:
            try:
                stdout, delivered = session.verify_stream(
                    stdout, model=launch.model, version=native.observed_version)
                evidence = (delivered,)
            except LessonSessionRefused as refusal:
                refused = str(refusal)
                evidence = ({"schema": EVIDENCE_SCHEMA, "outcome": "refused", "reason": refused,
                             "session_id": session.session_id},)
                # Only an untouched checkout proves that the refusal held. Files
                # changed without a verified admission keep the original claim.
                observed = self._workspace_reader(request)
                if not self._readback_identity(observed) or observed.changed_paths:
                    raise ExternalExecutionOutcomeUncertain("coding-worker-unadmitted-changes") from None
        try:
            result = refused_admission_result(
                request=request, invocation_id=native.invocation_id, reason=refused,
            ) if refused is not None else normalize_claude_coding_worker_result(
                request=request,
                invocation_id=native.invocation_id,
                exit_code=outcome.return_code,
                stdout=stdout,
                stderr=outcome.stderr_text.encode("utf-8"),
                timed_out=outcome.timeout_observed,
            )
        except Exception:
            raise ExternalExecutionOutcomeUncertain("coding-worker-receipt-unconfirmed") from None
        if (session is not None and outcome.return_code == 0 and refused is None
                and self._lesson_challenge_mode == "off" and session.challenge_proposals
                and evidence):
            # F-08: a verified challenge with no sink configured must not
            # vanish silently; record the drop in the receipt evidence.
            # The durable sink itself is #4518 scope, not claimed here.
            evidence = ({**evidence[0],
                         "lesson_challenges_dropped": len(session.challenge_proposals),
                         "lesson_challenges_drop_reason": "challenge-sink-not-configured"},)
        if (session is not None and outcome.return_code == 0
                and self._lesson_challenge_mode == "request-review"):
            # Exact CKR2/receiving-session verification has already occurred.
            # Keep model text out of the canonical text-free worker receipt.
            # Only the owner-provided private queue can retain the critique.
            critiques = session.challenge_proposals
            if critiques:
                try:
                    self._lesson_challenge_review_sink(request, tuple(deepcopy(item) for item in critiques))
                except Exception:
                    # Do not quietly drop an owner's requested review while
                    # claiming successful delivery. The sink must be durable,
                    # idempotent and independently revision-check before edits.
                    raise ExternalExecutionOutcomeUncertain("lesson-review-handoff-unconfirmed") from None
        # A claim can be reconciled from its durable worker receipt even if
        # Scheduler settlement loses its acknowledgment. Consequently, the
        # optional-but-configured review handoff MUST finish first: otherwise
        # reconciliation could settle a worker whose critique was discarded.
        try:
            self._receipt_writer(request, result, *evidence)
        except Exception:
            raise ExternalExecutionOutcomeUncertain("coding-worker-receipt-unconfirmed") from None
        return result

    def _verify(self, request: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        if request is not self.request or type(result) is not CodingWorkerResult:
            return False
        # Distinct host-owned receipt and Git/workspace reads; never rely on
        # the provider's assertions to prove the changed-path set.
        recorded = self._receipt_reader(request)
        observed = self._workspace_reader(request)
        return (
            type(recorded) is CodingWorkerResult
            and recorded == result
            and self._readback_identity(observed)
            and set(observed.changed_paths) == set(result.files_changed)
        )

    def verify_settled_result(self, request: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        """The same receipt and checkout check, for a later read-only consumer."""
        return self._verify(request, result)

    def reconcile(self, repository: object, *, claim_token: str) -> bool:
        """Read only the original host receipt; never relaunch the worker."""
        return self.adapter.reconcile(
            repository, claim_token=claim_token, read_result=self._receipt_reader,
        )


__all__ = ["CodingWorkerWorkspaceReadback", "ProtectedClaudeCodingWorkerHost"]
