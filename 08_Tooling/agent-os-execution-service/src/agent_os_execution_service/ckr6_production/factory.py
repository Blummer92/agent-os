"""The single production composition entry point for CKR6.

``build_production_ckr6_service()`` validates the whole configuration at
startup and refuses to start on anything incomplete (``ConfigError`` or the
gateway's own ``ValueError`` propagate; nothing is caught and ignored). It
returns a fully wired service: GitHub transport, kill-switch, canonical lesson
reader, guidance-enforcing ``ModelGateway`` (with its ``Ckr6Admitter``),
observability, and the reference trusted host.

Injection is limited to I/O seams for tests and alternative trusted
deployments: the GitHub ``HttpClient``, the canonical ``NotionReadOnlyAdapter``
instance, and clocks. Secrets are never accepted as arguments: they are read
from the trusted process environment only.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

from ..ckr6_model_gateway.contract import GatewayConfig
from ..ckr6_model_gateway.gateway import ModelGateway
from ..ckr6_model_gateway.provider import HttpProviderBackend
from ..lesson_reader_composition import (
    BoundedExistingLessonCatalogue, LessonReadRouteStatus, SelectedLessonRowReader,
    bind_existing_lesson_catalogue, bind_selected_lesson_row_reader, resolve_lesson_read_route,
)
from .config import (
    PROVIDER_CREDENTIAL_ENV, Ckr6Mode, ConfigError, ModeSwitch, ProductionConfig, ProviderSettings,
    _is_private_directory, _open_trusted_regular, load_config,
)
from .debugging import VerifiedDebuggingFailure, verify_debugging_failure
from .ci_failure_source import TrustedCIFailureSource
from .github_transport import GitHubRestTransport, env_token_source
from .http import HttpClient, UrllibHttpClient
from .journal import FileTaskRequestJournal
from .observability import AlertEvaluator, AuditLog, Ckr6Observer, Metrics


@dataclass
class ProductionCkr6Service:
    config: ProductionConfig
    mode: ModeSwitch
    observer: Ckr6Observer
    metrics: Metrics
    transport: GitHubRestTransport | None
    lesson_reader: SelectedLessonRowReader | None
    gateway: ModelGateway | None
    clock: Callable[[], datetime]
    sleep: Callable[[float], None]
    monotonic: Callable[[], float]
    wait: Callable[[float], None]
    _flush_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    existing_lesson_catalogue: BoundedExistingLessonCatalogue | None = None
    read_verified_failed_attempt: Callable[[str], VerifiedDebuggingFailure | None] | None = None
    ci_failure_source: TrustedCIFailureSource | None = None

    def host(self, *, read_verified_learning_outcome=None, read_existing_lessons=None,
             read_verified_learning_head=None, load_lesson_reviewer=None, **kwargs: Any):
        from .host import TrustedCoderHost
        from .learning import EngineeringLearningIntake
        from .lesson_review import RuleReview

        # Only the protected composition may install the outcome reader.
        # Configuration or worker output cannot assert evidence by itself.
        if "learning_intake" in kwargs:
            raise ValueError("learning-host-composition-invalid")
        if read_existing_lessons is not None and (
            read_verified_learning_outcome is None or not callable(read_existing_lessons)
        ):
            raise ValueError("learning-catalogue-composition-invalid")
        if read_verified_learning_head is not None and (
            read_verified_learning_outcome is None or not callable(read_verified_learning_head)
        ):
            raise ValueError("learning-head-verifier-composition-invalid")
        if load_lesson_reviewer is not None and (
            read_verified_learning_outcome is None or not callable(load_lesson_reviewer)
        ):
            raise ValueError("learning-reviewer-composition-invalid")
        if read_verified_learning_outcome is not None:
            # Never let a QA producer supply its own existing-lesson set.
            # Production may install the canonical, bounded Notion reader.
            # Larger corpora truthfully report incomplete and hold for review.
            if read_existing_lessons is None:
                read_existing_lessons = self.existing_lesson_catalogue
            if not self.config.enabled:
                raise ValueError("learning-host-composition-invalid")
            if not callable(read_verified_learning_outcome):
                raise TypeError("learning-outcome-reader-invalid")
            stage = FileTaskRequestJournal(self.config.journal_dir, task_id="learning-staging", clock=self.clock)
            kwargs["learning_intake"] = EngineeringLearningIntake(
                read_verified=read_verified_learning_outcome,
                stage_once=stage.stage_learning_once,
                read_existing_lessons=read_existing_lessons,
                read_staged=stage.read_staged_learning,
                read_verified_head=read_verified_learning_head,
                review_rule=None if load_lesson_reviewer is None else RuleReview(
                    load_lesson_reviewer, self.transport, stage.claim_rule_review),
            )
        return TrustedCoderHost(self, **kwargs)

    def flush_metrics(self) -> None:
        """Atomically export finite metrics without following or retaining temp files."""
        path = self.config.metrics_path
        if not self.config.enabled or path is None:
            return
        directory = os.path.dirname(path)
        with self._flush_lock:
            # Each flush uses a fresh exclusive 0600 file; overlapping tasks
            # cannot truncate one another's staging file.
            payload = json.dumps(self.metrics.snapshot(), sort_keys=True).encode()
            fd, tmp = tempfile.mkstemp(prefix=".ckr6-metrics-", suffix=".tmp", dir=directory)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, path)
                directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)


def _prepare_metrics_directory(config: ProductionConfig) -> None:
    """A configured export path needs a private, trusted parent at startup."""
    if not config.enabled or config.metrics_path is None:
        return
    directory = os.path.dirname(config.metrics_path)
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        if not _is_private_directory(directory):
            raise ConfigError("config-metrics-dir-untrusted")
    except OSError:
        raise ConfigError("config-metrics-dir-unavailable") from None


def _provider_backend(config: ProductionConfig, env: Mapping[str, str]) -> HttpProviderBackend:
    assert config.provider is not None
    return http_provider_backend(config.provider, env[PROVIDER_CREDENTIAL_ENV])


def http_provider_backend(settings: ProviderSettings, credential: str) -> HttpProviderBackend:
    parts = urlsplit(settings.base_url)
    port = parts.port
    try:
        ca_data: str | bytes | None = None
        if settings.ca_file is not None:
            # Snapshot the verified CA by FD. SSL never reopens an attacker-
            # replaceable pathname between the check and credentialed TLS.
            fd = _open_trusted_regular(settings.ca_file)
            try:
                raw_ca = os.read(fd, 4 * 1024 * 1024 + 1)
            finally:
                os.close(fd)
            if not raw_ca or len(raw_ca) > 4 * 1024 * 1024:
                raise ConfigError("config-provider-ca-file-invalid")
            try:
                ca_data = raw_ca.decode("ascii")  # PEM trust bundles
            except UnicodeDecodeError:
                ca_data = raw_ca  # DER format
        return HttpProviderBackend(
            parts.hostname, 443 if port is None else port, credential,
            timeout=settings.timeout_seconds, scheme="https", wire=settings.wire, model=settings.model,
            max_tokens=settings.max_tokens, max_response_bytes=settings.max_response_bytes,
            ca_data=ca_data, base_path=parts.path.rstrip("/"))
    except OSError:
        if settings.ca_file is None:
            raise
        raise ConfigError("config-provider-ca-file-invalid") from None


def build_production_ckr6_service(
    env: Mapping[str, str] | None = None, *,
    github_http: HttpClient | None = None,
    notion_adapter: NotionReadOnlyAdapter | None = None,
    read_verified_failed_attempt: Callable[[str], VerifiedDebuggingFailure | None] | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
    wait: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
) -> ProductionCkr6Service:
    # Production reads GITHUB_TOKEN live; explicit injected environments retain
    # only that token in the GitHub transport, never other environment secrets.
    github_token_env = None if env is None else {"GITHUB_TOKEN": env.get("GITHUB_TOKEN", "")}
    env = dict(os.environ if env is None else env)
    config = load_config(env)
    clock = clock or (lambda: datetime.now(timezone.utc))
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic
    wait = wait or time.sleep
    if notion_adapter is not None and type(notion_adapter) is not NotionReadOnlyAdapter:
        raise ConfigError("notion-adapter-not-canonical")
    if read_verified_failed_attempt is not None and not callable(read_verified_failed_attempt):
        raise ConfigError("verified-failed-attempt-reader-invalid")

    metrics = Metrics()
    audit = AuditLog(config.audit_log_path) if config.enabled else None
    observer = Ckr6Observer(metrics=metrics, audit=audit, alerts=AlertEvaluator(clock=clock), log=log, clock=clock)
    mode = ModeSwitch(config)
    service = ProductionCkr6Service(config=config, mode=mode, observer=observer, metrics=metrics, transport=None,
                                    lesson_reader=None, gateway=None, clock=clock, sleep=sleep,
                                    monotonic=monotonic, wait=wait)
    service.read_verified_failed_attempt = read_verified_failed_attempt
    if not config.enabled:
        return service  # OFF: no credentials required, no I/O objects constructed

    _prepare_metrics_directory(config)
    FileTaskRequestJournal(config.journal_dir, task_id="startup-check", clock=clock)  # fail fast: dir must be trusted
    http = github_http or UrllibHttpClient(timeout=config.github_timeout_seconds,
                                           max_response_bytes=config.github_max_response_bytes)
    service.transport = GitHubRestTransport(http, repository=config.allowed_repositories[0],
                                            token_source=env_token_source(github_token_env))
    # A production CI re-entry reader has no caller-supplied failure claims:
    # it independently reads the current PR, completed run and failed job.
    service.ci_failure_source = TrustedCIFailureSource(service.transport)
    if read_verified_failed_attempt is None:
        service.read_verified_failed_attempt = service.ci_failure_source.read_verified_failed_attempt
    route = resolve_lesson_read_route(data_source_id=config.data_source_id,
                                      adapter=notion_adapter or NotionReadOnlyAdapter(token=env.get("NOTION_TOKEN")))
    if route.status is not LessonReadRouteStatus.CONFIGURED_CANONICAL_READER or route.execute_read is None:
        raise ConfigError("lesson-reader-unconfigured")
    service.lesson_reader = bind_selected_lesson_row_reader(route.execute_read)
    service.existing_lesson_catalogue = bind_existing_lesson_catalogue(route.execute_read)
    if config.ceiling is not Ckr6Mode.ENFORCE:
        return service  # observe ceiling: task start only; no provider credential is loaded

    gateway_config = GatewayConfig(
        allowed_repositories=config.allowed_repositories, request_author_login=config.request_author_login,
        receipt_ttl_seconds=config.receipt_ttl_seconds, session_ttl_seconds=config.session_ttl_seconds,
        max_polls=config.max_polls, poll_spacing_seconds=config.poll_spacing_seconds,
        deadline_seconds=config.deadline_seconds, max_clock_skew_seconds=config.max_clock_skew_seconds)

    def observe_gateway(**outcome: Any) -> None:
        observer.gateway_outcome(entry="gateway", **outcome)

    service.gateway = ModelGateway(
        service.transport, _provider_backend(config, env), config=gateway_config, clock=clock, sleep=sleep,
        guidance_read_rows=service.lesson_reader, guidance_host_instructions=config.host_instructions,
        verify_failed_attempt=lambda request: verify_debugging_failure(
            request, service.read_verified_failed_attempt, service.transport.read_pull),
        mode_gate=mode.enforcing, observer=observe_gateway,
        allow_verified_nonmaterial_issue_start=config.allow_verified_nonmaterial_issue_start)
    return service
