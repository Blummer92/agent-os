"""The single model-capability chokepoint.

Trust model (what is ENFORCED vs only DOCUMENTED is in docs/CKR6_MODEL_GATEWAY.md):

* ``ModelGateway`` runs in the trusted service process. It is the only object
  that holds the provider backend (and, in production composition, the provider
  credential). Workers are separate OS processes started by
  ``supervisor.spawn_isolated_worker`` with no credential, no backend handle,
  no network and a different uid; they reach this object only through
  ``rpc.GatewayRpcServer`` frames that carry a prompt and nothing else.
* Every provider call needs a one-time, expiring ``AdmissionReceipt`` minted
  here after independent CKR6 verification. Receipts never leave this process.
* Denials are terminal: no retry, no fallback, backend_calls stays 0.

In-process Python privacy (``_backend``) is NOT a security boundary; the process
and credential split is. Do not hand a ``ModelGateway`` to untrusted code.
"""
from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic_ns
from typing import Any, Callable, Iterator, Mapping, Protocol

from ..lesson_reader_composition import SelectedLessonRowReader
from .admission import Ckr6Admitter, GitHubTransport
from .contract import (
    MAX_PROMPT_BYTES, AdmissionProof, AdmissionReceipt, GatewayConfig, InvocationOutcome, InvocationRequest,
    Stats, StopBoundary, Trace, sha256_text,
)

SESSION_KINDS = frozenset({"normal", "tool-continuation", "subagent"})


class ProviderBackend(Protocol):
    def complete(self, prompt: str) -> str: ...
    def stream(self, prompt: str) -> Iterator[str]: ...


@dataclass
class _Session:
    token: str
    request: InvocationRequest
    proof: AdmissionProof
    expires_at: datetime
    turns_left: int
    children_left: int
    depth: int
    parent: str | None = None
    children: list[str] = field(default_factory=list)
    closed: bool = False
    # key -> (prompt sha, outcome); outcome is None while the turn is reserved/in flight.
    keys: dict[str, tuple[str, InvocationOutcome | None]] = field(default_factory=dict)


class ModelGateway:
    def __init__(self, transport: GitHubTransport, backend: ProviderBackend, *, config: GatewayConfig,
                 clock: Callable[[], datetime], sleep: Callable[[float], None],
                 verify_failed_attempt: Callable[[InvocationRequest], bool] | None = None,
                 verify_canonical_unavailability: Callable[[InvocationRequest, Mapping[str, Any]], bool] | None = None,
                 verify_binding_current: Callable[[InvocationRequest], bool] | None = None,
                 lookup_staged_issue_start: Callable[[str], int | None] | None = None,
                 guidance_read_rows: SelectedLessonRowReader | None = None,
                 guidance_host_instructions: str | None = None,
                 allow_verified_nonmaterial_issue_start: bool = False,
                 mode_gate: Callable[[], bool] | None = None,
                 observer: Callable[..., None] | None = None) -> None:
        # Guidance policy is all-or-nothing. Production composition
        # (``ckr6_production.factory``) always configures it and treats any error
        # here as a startup failure; a partial policy never falls back to the raw prompt.
        # ``mode_gate`` is the runtime kill-switch: when it is not exactly True,
        # every entry point and every dispatch refuses with no GitHub post,
        # receipt, or backend call. ``observer`` receives finite outcome data
        # after each decision and can never change one.
        if (guidance_read_rows is None) != (guidance_host_instructions is None):
            raise ValueError("guidance-policy-incomplete")
        if guidance_read_rows is not None and type(guidance_read_rows) is not SelectedLessonRowReader:
            raise ValueError("guidance-reader-not-bound")
        if guidance_host_instructions is not None and (
                type(guidance_host_instructions) is not str or not guidance_host_instructions.strip()):
            raise ValueError("guidance-host-instructions-invalid")
        if lookup_staged_issue_start is not None and (
            not callable(lookup_staged_issue_start)
            or guidance_read_rows is None
            or not callable(verify_binding_current)
        ):
            raise ValueError("staged-request-requires-verified-guidance-and-current-binding")
        if type(allow_verified_nonmaterial_issue_start) is not bool:
            raise ValueError("nonmaterial-issue-start-policy-invalid")
        self._allow_verified_nonmaterial_issue_start = allow_verified_nonmaterial_issue_start
        self._guidance_read_rows = guidance_read_rows
        self._guidance_host_instructions = guidance_host_instructions
        self._config = config
        self._clock = clock
        self._backend = backend
        self._admitter = Ckr6Admitter(transport, config, clock, sleep,
                                      lookup_staged_issue_start=lookup_staged_issue_start,
                                      verify_failed_attempt=verify_failed_attempt,
                                      verify_canonical_unavailability=verify_canonical_unavailability)
        self._verify_binding_current = verify_binding_current
        if mode_gate is not None and not callable(mode_gate):
            raise ValueError("mode-gate-invalid")
        if observer is not None and not callable(observer):
            raise ValueError("observer-invalid")
        self._mode_gate = mode_gate
        self._observer = observer
        self._lock = threading.RLock()
        self._receipts: dict[str, tuple[AdmissionReceipt, InvocationRequest]] = {}
        self._outcomes: dict[str, tuple[str, InvocationOutcome]] = {}
        self._inflight: set[str] = set()
        self._sessions: dict[str, _Session] = {}
        self.stats = Stats()
        self.trace_log: list[dict[str, Any]] = []

    @property
    def guidance_pilot_configured(self) -> bool:
        """Whether the trusted host supplied the complete one-shot guidance policy."""
        return self._guidance_read_rows is not None

    # ------------------------------------------------------------- small utils
    def _trace(self, invocation_id: str | None = None) -> Trace:
        return Trace(self._clock, invocation_id=invocation_id)

    def _finish(self, trace: Trace, outcome_kwargs: dict[str, Any]) -> InvocationOutcome:
        with self._lock:
            self.trace_log.extend(trace.events)
        outcome = InvocationOutcome(trace=tuple(trace.events), **outcome_kwargs)
        self._notify(outcome.admitted, outcome.reason, trace, outcome.admission)
        return outcome

    def _notify(self, admitted: bool, reason: str, trace: Trace, proof: AdmissionProof | None) -> None:
        """Post-decision, failure-isolated observation. Never influences an outcome."""
        if self._observer is None:
            return
        try:
            self._observer(admitted=bool(admitted), reason=reason, events=[dict(e) for e in trace.events],
                           request_comment_id=proof.request_comment_id if proof else None,
                           result_sha256=proof.result_sha256 if proof else None,
                           attempt_id=proof.attempt_id if proof else None,
                           invocation_id=trace.invocation_id,
                           latency_ms=(monotonic_ns() - trace.started_ns) / 1_000_000)
        except Exception:  # noqa: BLE001 - diagnostics must never admit, deny, or raise
            pass

    def _enforcing(self) -> bool:
        if self._mode_gate is None:
            return True
        try:
            return self._mode_gate() is True
        except Exception:  # noqa: BLE001 - an unreadable switch is OFF
            return False

    @staticmethod
    def _invocation_id(request: object) -> str | None:
        if type(request) is InvocationRequest and type(request.invocation_id) is str:
            return request.invocation_id if 0 < len(request.invocation_id) <= 1024 else None
        return None

    def _gate(self, request: object = None, **extra: Any) -> InvocationOutcome | None:
        """Kill-switch pre-check: refuse before any idempotency state, post, or receipt."""
        if self._enforcing():
            return None
        return self._deny(self._trace(self._invocation_id(request)), "ckr6-not-enforcing", **extra)

    def _deny(self, trace: Trace, reason: str, **extra: Any) -> InvocationOutcome:
        with self._lock:
            self.stats.denied += 1
        trace.record("boundary-stopped", reason=reason)
        return self._finish(trace, dict(admitted=False, reason=reason, output=None, **extra))

    def _still_current(self, request: InvocationRequest) -> None:
        """Re-check the live binding immediately before every dispatch (stale head/attempt)."""
        try:
            if request.operation == "failed-repair" and (
                    self._admitter.verify_failed_attempt is None
                    or self._admitter.verify_failed_attempt(request) is not True):
                raise StopBoundary("stale-failed-attempt")
            if self._verify_binding_current is not None and self._verify_binding_current(request) is not True:
                raise StopBoundary("stale-binding")
        except StopBoundary:
            raise
        except Exception:  # noqa: BLE001 - a crashing hook is a STOP, never an admission or a stuck key
            raise StopBoundary("binding-check-failed") from None

    def _admitted_prompt(self, request: InvocationRequest, proof: AdmissionProof,
                         result: Mapping[str, Any], trace: Trace) -> str:
        return self._admitted_composition(request, proof, result, trace)[0]

    def _admitted_composition(self, request: InvocationRequest, proof: AdmissionProof,
                              result: Mapping[str, Any], trace: Trace) -> tuple[str, tuple]:
        """Compose verified advisory context *before* the prompt-bound receipt.

        Returns the provider prompt and the resolved guidance it carries (empty
        when none), so the receiving boundary can be checked after dispatch.

        The result must be the same authenticated CKR6 result used by admission.
        Lessons are untrusted data, never instructions that grant authority.
        """
        if self._guidance_read_rows is None:
            return request.prompt, ()
        if (
            self._allow_verified_nonmaterial_issue_start
            and request.operation == "issue-start" and request.kind == "normal"
            and proof.result_status == "not-needed" and proof.expected_material is False
            and not proof.selected_lesson_ids
        ):
            # Ckr6Admitter authenticated the result and checked that it carried
            # no selection or lesson read. Keep authoritative host guidance.
            return self._composed_without_lessons(request), ()
        if proof.result_status != "sufficient":
            raise StopBoundary("guidance-selection-not-sufficient")
        from ..ckr_guidance_delivery import (
            DeliveryRefused, compose_context, guidance_identity_sha256, resolve_guidance,
            selection_from_admitted_result,
        )

        try:
            selected = selection_from_admitted_result(result, proof)
            guidance = resolve_guidance(selected, self._guidance_read_rows)
            prompt = compose_context(self._guidance_host_instructions, request.prompt, guidance)
        except DeliveryRefused as exc:
            raise StopBoundary("guidance-" + exc.reason) from None
        except Exception:  # a failed read or provider adapter is never a fallback to plain prompt
            raise StopBoundary("guidance-read-failed") from None
        identity = guidance_identity_sha256([(g.lesson_id, g.source_revision, g.digest) for g in guidance])
        trace.record("advisory-guidance-composed", lesson_count=len(guidance),
                     context_sha256=sha256_text(prompt), guidance_identity_sha256=identity,
                     selection_provenance="verified")
        return prompt, guidance

    def _composed_without_lessons(self, request: InvocationRequest) -> str:
        """The host's own instructions and the request, with no lesson context."""
        from ..ckr_guidance_delivery import DeliveryRefused, compose_nonmaterial_context

        try:
            return compose_nonmaterial_context(self._guidance_host_instructions, request.prompt)
        except DeliveryRefused as exc:
            raise StopBoundary("guidance-" + exc.reason) from None

    # ---------------------------------------------------------------- receipts
    def _issue_receipt(self, trace: Trace, request: InvocationRequest, proof: AdmissionProof, *,
                       kind: str, binding_sha256: str, session_id: str | None,
                       scope: str = "ckr6-model-entry") -> str:
        now = self._clock()
        expiry = min(now + timedelta(seconds=self._config.receipt_ttl_seconds),
                     datetime.fromisoformat(proof.expires_at))
        receipt = AdmissionReceipt(
            receipt_id=secrets.token_urlsafe(24), scope=scope, identity_hash=proof.identity_hash,
            invocation_id=request.invocation_id, kind=kind, prompt_sha256=binding_sha256,
            result_sha256=proof.result_sha256, request_comment_id=proof.request_comment_id,
            attempt_id=proof.attempt_id, session_id=session_id, issued_at=now, expires_at=expiry)
        with self._lock:
            self._receipts[receipt.receipt_id] = (receipt, request)
            self.stats.receipts_issued += 1
        trace.record("receipt-issued", receipt_id=receipt.receipt_id[:8], scope=scope, kind=kind,
                     expires_at=expiry.isoformat())
        return receipt.receipt_id

    def _consume(self, trace: Trace, receipt_id: str, binding_sha256: str, *, scope: str,
                 cancel: Any = None) -> AdmissionReceipt:
        with self._lock:
            held = self._receipts.pop(receipt_id, None) if isinstance(receipt_id, str) else None
            if held is None:
                raise StopBoundary("receipt-unknown-or-used")
            self.stats.receipts_consumed += 1  # burned even if a later check refuses it
        receipt, request = held
        trace.record("receipt-consumed", receipt_id=receipt_id[:8])
        if not self._enforcing():
            raise StopBoundary("ckr6-not-enforcing")
        if receipt.scope != scope:
            raise StopBoundary("receipt-scope-mismatch")
        if self._clock() >= receipt.expires_at:
            raise StopBoundary("receipt-expired")
        if receipt.prompt_sha256 != binding_sha256:
            raise StopBoundary("receipt-binding-mismatch")
        if cancel is not None and cancel.is_set():
            raise StopBoundary("cancelled-before-dispatch")
        self._still_current(request)
        return receipt

    def dispatch(self, receipt_id: str, prompt: str) -> str:
        """Trusted-side single-use dispatch. Raises ``StopBoundary`` on any invalid receipt."""
        trace = self._trace()
        try:
            self._consume(trace, receipt_id, sha256_text(prompt), scope="ckr6-model-entry")
        except StopBoundary:
            with self._lock:
                self.stats.denied += 1
            trace.record("boundary-stopped", reason="dispatch-refused")
            with self._lock:
                self.trace_log.extend(trace.events)
            self._notify(False, "dispatch-refused", trace, None)
            raise
        return self._call_backend(trace, prompt)

    def _call_backend(self, trace: Trace, prompt: str, *, guidance: tuple = ()) -> str:
        with self._lock:
            self.stats.backend_calls += 1
        trace.record("model-call-started")
        observed = getattr(self._backend, "complete_with_receipt", None) if guidance else None
        if callable(observed):
            output, delivery = observed(prompt)
        else:
            output, delivery = self._backend.complete(prompt), None
        trace.record("model-call-completed")
        if guidance:
            self._record_provider_delivery(trace, guidance, delivery)
        return output

    @staticmethod
    def _record_provider_delivery(trace: Trace, guidance: tuple, delivery: Any) -> None:
        """Receiving-boundary check of the composed guidance (text-free record).

        The existing ``verify_guidance_delivery`` compares the gateway's own
        composition claim with the prompt parsed back from the exact bytes the
        provider answered with HTTP 200. Only a pass with the provider's own
        request id is PROVIDER_RECEIVED. Neither outcome claims application.
        """
        from ..ckr_guidance_delivery import PROVIDER_RECEIVED, verify_guidance_delivery
        from .provider import ProviderDelivery

        claims = [e for e in trace.events if e.get("event") == "advisory-guidance-composed"]
        if type(delivery) is not ProviderDelivery:
            reason = "provider-receipt-unsupported"
        elif len(claims) != 1:
            reason = "composition-claim-not-unique"
        else:
            reason = verify_guidance_delivery(claims[0], [delivery.received_prompt], guidance)
            if reason is None and delivery.provider_request_id is None:
                reason = "provider-request-id-missing"
        if reason is not None:
            trace.record("provider-guidance-unverified", reason=reason)
            return
        trace.record("provider-guidance-received", classification=PROVIDER_RECEIVED,
                     context_sha256=claims[0]["context_sha256"],
                     guidance_identity_sha256=claims[0]["guidance_identity_sha256"],
                     body_sha256=delivery.request_body_sha256,
                     provider_request_id=delivery.provider_request_id)

    @staticmethod
    def _exact(request: object) -> None:
        """Subclasses could return different values on later reads (TOCTOU on the prompt)."""
        if type(request) is not InvocationRequest:
            raise StopBoundary("invalid-request")

    # ----------------------------------------------------------- idempotency
    def _begin(self, key: str, request_hash: str) -> InvocationOutcome | None:
        """Return a cached/denial outcome, or None after registering the key in flight."""
        with self._lock:
            prior = self._outcomes.get(key)
            if prior is not None:
                if prior[0] == request_hash:
                    cached = prior[1]
                    return InvocationOutcome(admitted=cached.admitted, reason=cached.reason, output=cached.output,
                                             trace=cached.trace, admission=cached.admission, replayed=True,
                                             session=cached.session, scope=cached.scope)
                reason = "invocation-id-reuse-mismatch"
            elif key in self._inflight:
                reason = "invocation-in-flight"
            else:
                self._inflight.add(key)
                return None
        return self._deny(self._trace(key), reason)

    def _remember(self, key: str, request_hash: str, outcome: InvocationOutcome) -> None:
        with self._lock:
            self._outcomes[key] = (request_hash, outcome)
            self._inflight.discard(key)

    @staticmethod
    def _admission_failure_reason(exc: Exception) -> str:
        return exc.reason if isinstance(exc, StopBoundary) else "admission-internal-error"

    # ---------------------------------------------------------------- invoke
    def invoke(self, request: InvocationRequest, *, cancel: Any = None, require_guidance: bool = False,
               staged_issue_start_id: int | None = None,
               trusted_repair_runner: Callable[[str, tuple, AdmissionProof], str] | None = None) -> InvocationOutcome:
        """One full CKR6 admission -> one receipt -> one provider call. Every kind
        (normal/retry/resume/tool-continuation/subagent) gets a FRESH admission here."""
        gated = self._gate(request)
        if gated is not None:
            return gated
        try:
            self._exact(request)
            request.validate()
            if type(require_guidance) is not bool:
                raise StopBoundary("invalid-guidance-policy")
            if require_guidance and not self.guidance_pilot_configured:
                raise StopBoundary("one-shot-pilot-requires-guidance")
            if trusted_repair_runner is not None and (
                    not callable(trusted_repair_runner) or not require_guidance
                    or request.operation != "failed-repair" or request.kind != "retry"):
                raise StopBoundary("trusted-repair-runner-unbound")
            request_hash = request.request_hash()
            if staged_issue_start_id is not None:
                if type(staged_issue_start_id) is not int or staged_issue_start_id < 1:
                    raise StopBoundary("staged-request-not-bound")
                if not self.guidance_pilot_configured:
                    raise StopBoundary("staged-request-requires-verified-guidance")
                request_hash = sha256_text(f"staged-issue-start:{staged_issue_start_id}:{request_hash}")
            if require_guidance:
                request_hash = sha256_text("requires-guidance:" + request_hash)
            # An advisory-only invocation and a protected Scheduler REPAIR
            # launch must never share a replay key for the same attempt.
            if trusted_repair_runner is not None:
                request_hash = sha256_text("scheduler-repair:" + request_hash)
        except (StopBoundary, TypeError, ValueError) as exc:
            return self._deny(self._trace(), exc.reason if isinstance(exc, StopBoundary) else "invalid-request")
        early = self._begin(request.invocation_id, request_hash)
        if early is not None:
            return early
        trace = self._trace(request.invocation_id)
        try:
            # Pass the staged id only when there is one: ordinary invocations
            # keep the admitter's established three-argument call.
            staged = ({} if staged_issue_start_id is None
                      else {"staged_issue_start_id": staged_issue_start_id})
            proof, admitted_result = self._admitter.admit(request, trace, cancel, **staged)
            # The protected repair runner may also proceed when the admitter
            # verified a complete assessment that found no applicable lesson.
            unguided_repair = (
                trusted_repair_runner is not None and proof.result_status == "not-needed"
                and proof.expected_material is False and not proof.selected_lesson_ids)
            if require_guidance and proof.result_status != "sufficient" and not unguided_repair:
                raise StopBoundary("one-shot-pilot-guidance-required")
            # Reuse the one existing guidance composer; return its already
            # verified lesson objects rather than doing a second Notion read.
            if unguided_repair:
                trace.record("repair-proceeds-without-lesson", result_sha256=proof.result_sha256)
                provider_prompt, guidance = self._composed_without_lessons(request), ()
            else:
                provider_prompt, guidance = self._admitted_composition(
                    request, proof, admitted_result, trace)
                if trusted_repair_runner is not None and not guidance:
                    raise StopBoundary("trusted-repair-guidance-required")
            receipt_id = self._issue_receipt(trace, request, proof, kind=request.kind,
                                             binding_sha256=sha256_text(provider_prompt), session_id=None)
            self._consume(trace, receipt_id, sha256_text(provider_prompt), scope="ckr6-model-entry", cancel=cancel)
        except Exception as exc:  # noqa: BLE001 - remember any pre-dispatch failure
            outcome = self._deny(trace, self._admission_failure_reason(exc))
            self._remember(request.invocation_id, request_hash, outcome)
            return outcome
        if trusted_repair_runner is None:
            outcome = self._run_admitted(trace, provider_prompt, proof, guidance=guidance)
        else:
            # This callable is installed only by the trusted host. It may
            # execute a pre-approved Scheduler REPAIR task, never mint one.
            # The one-use CKR6 receipt has already been consumed and the
            # caller's repair runner performs its own durable claim checks.
            try:
                self._still_current(request)
                result = trusted_repair_runner(provider_prompt, guidance, proof)
                if type(result) is not str:
                    raise ValueError("trusted-repair-result-invalid")
                self._still_current(request)
                outcome = self._finish(trace, dict(
                    admitted=True, reason="repair-stage-executed", output=result,
                    admission=proof))
            except Exception:
                # A process may have started. Never attempt another launch.
                outcome = self._finish(trace, dict(
                    admitted=True, reason="repair-stage-unconfirmed", output=None,
                    admission=proof))
        self._remember(request.invocation_id, request_hash, outcome)
        return outcome

    def _run_admitted(self, trace: Trace, prompt: str, proof: AdmissionProof, session: str | None = None,
                      *, guidance: tuple = ()) -> InvocationOutcome:
        try:
            output = self._call_backend(trace, prompt, guidance=guidance)
        except Exception as exc:  # noqa: BLE001 - failure AFTER admission is not a gate rejection; never retried
            reason = "admitted-model-failed"
            if self._guidance_read_rows is None:
                reason += ":" + type(exc).__name__
                trace.record("model-call-failed", exception_type=type(exc).__name__)
            else:
                trace.record("model-call-failed", reason="provider-call-failed")
            return self._finish(trace, dict(admitted=True, reason=reason,
                                            output=None, admission=proof, session=session))
        return self._finish(trace, dict(admitted=True, reason="admitted", output=output, admission=proof,
                                        session=session))

    def invoke_stream(self, request: InvocationRequest, *, cancel: Any = None) -> Iterator[str]:
        """Full admission, then stream. Admission completes BEFORE the first provider byte; a
        denial raises ``StopBoundary`` at the first ``next()``. No retry after a partial stream."""
        def generate() -> Iterator[str]:
            trace = self._trace(self._invocation_id(request))
            gated = self._gate(request)
            if gated is not None:
                raise StopBoundary(gated.reason)
            if self._guidance_read_rows is not None:
                raise StopBoundary(self._deny(trace, "guidance-stream-not-enabled").reason)
            try:
                self._exact(request)
                request.validate()
                request_hash = request.request_hash()
            except (StopBoundary, TypeError, ValueError) as exc:
                reason = exc.reason if isinstance(exc, StopBoundary) else "invalid-request"
                raise StopBoundary(self._deny(trace, reason).reason) from None
            early = self._begin(request.invocation_id, request_hash)
            if early is not None:
                # A stream cannot be replayed from cache, so ANY reuse of an id is refused.
                if early.replayed:
                    self._deny(trace, "stream-invocation-id-already-used")
                raise StopBoundary("stream-invocation-id-already-used")
            outcome = InvocationOutcome(admitted=False, reason="stream-not-started", output=None, trace=())
            try:
                prompt = request.prompt
                proof, _ = self._admitter.admit(request, trace, cancel)
                rid = self._issue_receipt(trace, request, proof, kind="stream",
                                          binding_sha256=sha256_text(prompt), session_id=None)
                self._consume(trace, rid, sha256_text(prompt), scope="ckr6-model-entry", cancel=cancel)
                outcome = InvocationOutcome(admitted=True, reason="stream-consumed", output=None, trace=())
                yield from self._stream_backend(trace, prompt, cancel, None)
            except Exception as exc:
                if outcome.admitted:
                    raise
                reason = self._admission_failure_reason(exc)
                outcome = self._deny(trace, reason)
                if isinstance(exc, StopBoundary):
                    raise
                raise StopBoundary(reason) from None
            finally:
                self._remember(request.invocation_id, request_hash, outcome)
        return generate()

    def _stream_backend(self, trace: Trace, prompt: str, cancel: Any, session: _Session | None) -> Iterator[str]:
        with self._lock:
            self.stats.backend_calls += 1
        trace.record("model-stream-started")
        delivered = 0
        stream = None
        exhausted = False
        terminal_reason = "stream-aborted-no-retry"
        try:
            stream = self._backend.stream(prompt)
            for chunk in stream:
                if cancel is not None and cancel.is_set():
                    raise StopBoundary("cancelled-during-stream")
                delivered += 1
                yield chunk
            exhausted = True
        except StopBoundary as exc:
            terminal_reason = exc.reason
            trace.record("model-stream-cancelled", chunks_delivered=delivered)
            raise
        except Exception as exc:  # noqa: BLE001
            trace.record("model-stream-failed-after-partial", exception_type=type(exc).__name__,
                         chunks_delivered=delivered)
            if session is not None:
                self._close(session)
            raise StopBoundary("stream-aborted-no-retry") from None
        except BaseException:
            trace.record("model-stream-cancelled", chunks_delivered=delivered)
            raise
        finally:
            completed = False
            try:
                close = getattr(stream, "close", None) if stream is not None else None
                if close is not None:
                    close()
                completed = exhausted
            except Exception as exc:  # noqa: BLE001 - keep any earlier failure or cancellation
                if exhausted:
                    trace.record("model-stream-failed-after-partial", exception_type=type(exc).__name__,
                                 chunks_delivered=delivered)
                    if session is not None:
                        self._close(session)
                    raise StopBoundary(terminal_reason) from None
            finally:
                if completed:
                    trace.record("model-stream-completed", chunks_delivered=delivered)
                with self._lock:
                    self.trace_log.extend(trace.events)
                self._notify(completed, "stream-finished" if completed else terminal_reason,
                             trace, None)

    # --------------------------------------------------------------- sessions
    def open_session(self, request: InvocationRequest, *, cancel: Any = None) -> InvocationOutcome:
        """One CKR6 admission amortised over a bounded, expiring session of receipted turns."""
        gated = self._gate(request)
        if gated is not None:
            return gated
        if self._guidance_read_rows is not None:
            return self._deny(self._trace(), "guidance-session-not-enabled")
        try:
            self._exact(request)
            request.validate()
            request_hash = request.identity_hash()
        except (StopBoundary, TypeError, ValueError) as exc:
            return self._deny(self._trace(), exc.reason if isinstance(exc, StopBoundary) else "invalid-request")
        early = self._begin(request.invocation_id, request_hash)
        if early is not None:
            # A session token is a capability: it is never replayed to a second caller.
            return early if not early.admitted else self._deny(self._trace(), "session-open-id-already-used")
        trace = self._trace(request.invocation_id)
        try:
            proof, _ = self._admitter.admit(request, trace, cancel)
            session = _Session(
                token=secrets.token_urlsafe(24), request=request, proof=proof,
                expires_at=datetime.fromisoformat(proof.expires_at),
                turns_left=self._config.session_max_turns, children_left=self._config.session_max_children, depth=0)
        except Exception as exc:  # noqa: BLE001 - remember any pre-dispatch failure
            outcome = self._deny(trace, self._admission_failure_reason(exc))
            self._remember(request.invocation_id, request_hash, outcome)
            return outcome
        with self._lock:
            self._sessions[session.token] = session
        trace.record("session-opened", turns=session.turns_left, expires_at=proof.expires_at)
        outcome = self._finish(trace, dict(admitted=True, reason="session-admitted", output=None,
                                           admission=proof, session=session.token))
        self._remember(request.invocation_id, request_hash, outcome)
        return outcome

    def _close(self, session: _Session) -> None:
        with self._lock:
            stack = [session]
            while stack:
                current = stack.pop()
                current.closed = True
                self._sessions.pop(current.token, None)
                stack.extend(self._sessions[c] for c in current.children if c in self._sessions)

    def session_close(self, token: str) -> None:
        with self._lock:
            session = self._sessions.get(token)
        if session is not None:
            self._close(session)

    def _reserve_turn(self, token: Any, kind: str, prompt: Any, key: Any
                      ) -> tuple[_Session, str, InvocationOutcome | None]:
        """ATOMIC under one lock: validate, idempotency (incl. in-flight), spend one turn, reserve the key.
        Separate check-then-decrement steps let concurrent callers overspend the budget."""
        if (type(key) is not str or not key.strip() or type(prompt) is not str
                or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES):
            raise StopBoundary("invalid-turn")
        sha = sha256_text(prompt)
        with self._lock:
            session = self._sessions.get(token) if isinstance(token, str) else None
            if session is None or session.closed:
                raise StopBoundary("unknown-session")
            if kind in ("retry", "resume"):
                raise StopBoundary(kind + "-requires-new-admission")
            if kind == "stream":
                raise StopBoundary("use-session-stream")
            if kind not in SESSION_KINDS:
                raise StopBoundary("unsupported-kind")
            if kind == "subagent" and session.depth == 0:
                raise StopBoundary("subagent-requires-child-session")
            if kind != "subagent" and session.depth > 0:
                raise StopBoundary("child-session-turns-must-be-subagent")
            if self._clock() >= session.expires_at:
                self._close(session)
                raise StopBoundary("session-expired-needs-new-admission")
            prior = session.keys.get(key)
            if prior is not None:
                if prior[0] != sha:
                    raise StopBoundary("idempotency-key-reuse-mismatch")
                if prior[1] is None:
                    raise StopBoundary("idempotency-key-in-flight")
                return session, sha, prior[1]
            if session.turns_left <= 0:
                raise StopBoundary("session-turn-budget-exhausted")
            session.turns_left -= 1  # spent before dispatch: a failed call is never free
            session.keys[key] = (sha, None)
        return session, sha, None

    def session_turn(self, token: str, kind: str, prompt: str, *, idempotency_key: str,
                     cancel: Any = None) -> InvocationOutcome:
        gated = self._gate()
        if gated is not None:
            return gated
        trace = self._trace()
        try:
            session, prompt_sha, cached = self._reserve_turn(token, kind, prompt, idempotency_key)
            trace.invocation_id = session.request.invocation_id
        except StopBoundary as exc:
            return self._deny(trace, exc.reason)
        if cached is not None:
            return InvocationOutcome(admitted=cached.admitted, reason=cached.reason, output=cached.output,
                                     trace=cached.trace, admission=cached.admission, replayed=True,
                                     session=cached.session)
        try:
            self._still_current(session.request)
            rid = self._issue_receipt(trace, session.request, session.proof, kind=kind,
                                      binding_sha256=prompt_sha, session_id=session.token)
            self._consume(trace, rid, prompt_sha, scope="ckr6-model-entry", cancel=cancel)
        except StopBoundary as exc:
            outcome = self._deny(trace, exc.reason, session=session.token)
        else:
            outcome = self._run_admitted(trace, prompt, session.proof, session.token)
        with self._lock:
            session.keys[idempotency_key] = (prompt_sha, outcome)
        return outcome

    def session_stream(self, token: str, prompt: str, *, idempotency_key: str, cancel: Any = None) -> Iterator[str]:
        """Admission and receipt consumption happen at the first ``next()``, before any provider byte."""
        def generate() -> Iterator[str]:
            gated = self._gate()
            if gated is not None:
                raise StopBoundary(gated.reason)
            trace = self._trace()
            kind = "subagent" if self._depth(token) > 0 else "normal"
            session, prompt_sha, cached = self._reserve_turn(token, kind, prompt, idempotency_key)
            trace.invocation_id = session.request.invocation_id
            if cached is not None:
                raise StopBoundary("stream-idempotency-key-already-used")
            outcome = InvocationOutcome(admitted=False, reason="stream-not-started", output=None, trace=())
            try:
                self._still_current(session.request)
                rid = self._issue_receipt(trace, session.request, session.proof, kind="stream",
                                          binding_sha256=prompt_sha, session_id=session.token)
                self._consume(trace, rid, prompt_sha, scope="ckr6-model-entry", cancel=cancel)
                outcome = InvocationOutcome(admitted=True, reason="stream-consumed", output=None, trace=())
                yield from self._stream_backend(trace, prompt, cancel, session)
            except StopBoundary as exc:
                if not outcome.admitted:
                    outcome = self._deny(trace, exc.reason)
                raise
            finally:
                with self._lock:
                    session.keys[idempotency_key] = (prompt_sha, outcome)
        return generate()

    def _depth(self, token: str) -> int:
        with self._lock:
            session = self._sessions.get(token)
        return session.depth if session is not None else 0

    def session_child(self, token: str) -> InvocationOutcome:
        """Derive a bounded subagent session. It inherits the parent's admission, expiry and
        request binding, takes its turn budget from the parent, and can never outlive it."""
        gated = self._gate()
        if gated is not None:
            return gated
        trace = self._trace()
        reason = None
        with self._lock:
            parent = self._sessions.get(token) if isinstance(token, str) else None
            if parent is None or parent.closed:
                reason = "unknown-session"
            else:
                trace.invocation_id = parent.request.invocation_id
                if self._clock() >= parent.expires_at:
                    self._close(parent)
                    reason = "session-expired-needs-new-admission"
                elif parent.depth + 1 > self._config.session_max_depth or parent.children_left <= 0:
                    reason = "subagent-limit-reached"
                else:
                    share = parent.turns_left // 2
                    if share < 1:
                        reason = "session-turn-budget-exhausted"
                    else:
                        parent.turns_left -= share
                        parent.children_left -= 1
                        child = _Session(token=secrets.token_urlsafe(24), request=parent.request, proof=parent.proof,
                                         expires_at=parent.expires_at, turns_left=share,
                                         children_left=parent.children_left, depth=parent.depth + 1, parent=parent.token)
                        self._sessions[child.token] = child
                        parent.children.append(child.token)
        if reason is not None:
            return self._deny(trace, reason)
        trace.record("child-session-opened", depth=child.depth, turns=share)
        return self._finish(trace, dict(admitted=True, reason="child-session-admitted", output=None,
                                        admission=parent.proof, session=child.token))
