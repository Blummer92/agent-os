"""Single validated production configuration for CKR6, plus the runtime kill-switch.

Sources
  * ``AGENT_OS_CKR6_CONFIG``: path to a JSON file holding NON-secret settings.
  * Secrets come only from the process environment of the trusted service:
      GITHUB_TOKEN                          GitHub transport (owner request identity)
      AGENT_OS_CKR6_PROVIDER_CREDENTIAL     provider credential (gateway process only)
    ``NOTION_TOKEN`` is read by ``NotionReadOnlyAdapter`` itself and never here.
  * ``AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID`` may come from the file or env.

CKR6 is OFF unless the file says ``"enabled": true``. Startup fails fast
(``ConfigError``) on any missing, unknown, out-of-range or weakening setting;
there are no silent defaults for security-relevant values. Byte budgets
(MAX_PROMPT_BYTES, MAX_GUIDANCE_BLOCK_BYTES, MAX_COMMENT_BYTES, hint and text
caps) are code constants and deliberately not configurable.

Kill-switch: the ``mode_file`` is re-read on every decision. It may only LOWER
the effective mode below the configured ceiling (``enforce`` > ``observe`` >
``off``). A missing, unreadable or unrecognised mode file means ``off``. No code
deploy or restart is needed to roll back.
"""
from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping
from urllib.parse import urlsplit

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR
from ..ckr6_task_start import _DEADLINE, _MAX_POLLS, _POLL_INTERVAL

CONFIG_ENV = "AGENT_OS_CKR6_CONFIG"
GITHUB_TOKEN_ENV = "GITHUB_TOKEN"
PROVIDER_CREDENTIAL_ENV = "AGENT_OS_CKR6_PROVIDER_CREDENTIAL"
DATA_SOURCE_ENV = "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID"
NOTION_TOKEN_ENV = "NOTION_TOKEN"

_SECRET_LIKE = re.compile(r"(token|secret|credential|password|api[_-]?key|authorization)", re.IGNORECASE)
_DATA_SOURCE = re.compile(r"[0-9a-fA-F-]{32,36}")
_TEXT_MAX = 2048
_MAX_CONFIG_BYTES = 64 * 1024


class ConfigError(ValueError):
    """Startup refusal. ``args[0]`` is a finite reason code."""


class _UntrustedRegularFile(PermissionError):
    """A descriptor failed a file check with a specific configuration code."""


class Ckr6Mode(str, Enum):
    OFF = "off"
    OBSERVE = "observe"
    ENFORCE = "enforce"

    @property
    def rank(self) -> int:
        return {"off": 0, "observe": 1, "enforce": 2}[self.value]


@dataclass(frozen=True, slots=True)
class ProviderSettings:
    base_url: str
    wire: str
    model: str | None
    max_tokens: int
    timeout_seconds: float
    max_response_bytes: int
    ca_file: str | None


@dataclass(frozen=True, slots=True)
class ProductionConfig:
    enabled: bool
    ceiling: Ckr6Mode
    mode_file: str
    allowed_repositories: tuple[str, ...]
    request_author_login: str
    max_clock_skew_seconds: int
    session_ttl_seconds: int
    receipt_ttl_seconds: int
    max_polls: int
    poll_spacing_seconds: int
    deadline_seconds: int
    data_source_id: str | None
    journal_dir: str
    audit_log_path: str
    metrics_path: str | None
    host_instructions: str
    github_timeout_seconds: float
    github_max_response_bytes: int
    provider: ProviderSettings | None
    allow_verified_nonmaterial_issue_start: bool = False
    require_verified_task_preflight: bool = False


_KEYS = frozenset({
    "enabled", "ceiling", "mode_file", "allowed_repositories", "request_author_login",
    "max_clock_skew_seconds", "session_ttl_seconds", "receipt_ttl_seconds", "max_polls",
    "poll_spacing_seconds", "deadline_seconds",
    "data_source_id", "journal_dir", "audit_log_path", "metrics_path", "host_instructions",
    "github_timeout_seconds", "github_max_response_bytes", "provider",
    "allow_verified_nonmaterial_issue_start", "require_verified_task_preflight",
})
_PROVIDER_KEYS = frozenset({"base_url", "wire", "model", "max_tokens", "timeout_seconds",
                            "max_response_bytes", "ca_file"})


def _int(raw: Mapping[str, Any], key: str, low: int, high: int, default: int | None = None) -> int:
    value = raw.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"config-{key.replace('_', '-')}-invalid")
    return value


def _num(raw: Mapping[str, Any], key: str, low: float, high: float, default: float) -> float:
    value = raw.get(key, default)
    if type(value) not in (int, float) or not low < value <= high:
        raise ConfigError(f"config-{key.replace('_', '-')}-invalid")
    return float(value)


def _abs_path(raw: Mapping[str, Any], key: str, *, required: bool = True) -> str | None:
    value = raw.get(key)
    if value is None and not required:
        return None
    if type(value) is not str or not os.path.isabs(value) or "\x00" in value:
        raise ConfigError(f"config-{key.replace('_', '-')}-invalid")
    return value


def _reject_secret_keys(raw: Mapping[str, Any], where: str) -> None:
    for key in raw:
        if _SECRET_LIKE.search(str(key)):
            raise ConfigError(f"config-secret-in-{where}")


def _open_trusted_regular(path: str) -> int:
    """Open a trusted, nonblocking regular file by FD, never following symlinks.

    The immediate parent must also be private or owned by a trusted account,
    so an untrusted peer cannot replace the checked file by renaming it.
    The caller owns and must close the returned file descriptor.
    """
    directory = os.path.dirname(path)
    parent = os.lstat(directory)
    if (os.path.realpath(directory) != directory or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid not in (0, os.geteuid())
            or stat.S_IMODE(parent.st_mode) & 0o022):
        raise PermissionError("untrusted-file-directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _UntrustedRegularFile("config-file-invalid")
        if stat.S_IMODE(info.st_mode) & 0o022:
            raise _UntrustedRegularFile("config-file-writable-by-others")
        if info.st_uid not in (0, os.geteuid()) or info.st_nlink != 1:
            raise PermissionError("untrusted-regular-file")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _is_private_directory(path: str) -> bool:
    """Check that a canonical directory grants access only to its owner."""
    info = os.lstat(path)
    return (os.path.realpath(path) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid() and info.st_mode & 0o777 == 0o700)


def _provider(raw: object) -> ProviderSettings:
    if not isinstance(raw, dict):
        raise ConfigError("config-provider-invalid")
    _reject_secret_keys(raw, "provider")
    if set(raw) - _PROVIDER_KEYS:
        raise ConfigError("config-provider-unknown-key")
    url = raw.get("base_url")
    try:
        parts = urlsplit(url) if type(url) is str else None
        port = parts.port if parts is not None else None
    except ValueError:
        raise ConfigError("config-provider-base-url-invalid") from None
    if (parts is None or parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or port == 0 or parts.netloc.endswith(":")):
        raise ConfigError("config-provider-base-url-invalid")
    wire = raw.get("wire")
    if wire not in ("agent-os-v1", "anthropic-messages"):
        raise ConfigError("config-provider-wire-invalid")
    model = raw.get("model")
    if wire == "anthropic-messages" and (type(model) is not str or not model.strip() or len(model) > 128):
        raise ConfigError("config-provider-model-invalid")
    if model is not None and type(model) is not str:
        raise ConfigError("config-provider-model-invalid")
    ca_file = raw.get("ca_file")
    if ca_file is not None and (
        type(ca_file) is not str or not os.path.isabs(ca_file) or "\x00" in ca_file
        or not os.path.isfile(ca_file) or not os.access(ca_file, os.R_OK)
    ):
        raise ConfigError("config-provider-ca-file-invalid")
    if ca_file is not None:
        try:
            fd = _open_trusted_regular(ca_file)
        except OSError:
            raise ConfigError("config-provider-ca-file-invalid") from None
        else:
            os.close(fd)
    return ProviderSettings(
        base_url=url.rstrip("/"), wire=wire, model=model,
        max_tokens=_int(raw, "max_tokens", 1, 64_000, 4096),
        timeout_seconds=_num(raw, "timeout_seconds", 0, 120, 60),
        max_response_bytes=_int(raw, "max_response_bytes", 1024, 4 * 1024 * 1024, 4 * 1024 * 1024),
        ca_file=ca_file,
    )


def parse_config(raw: object, env: Mapping[str, str]) -> ProductionConfig:
    """Validate a decoded config document. Never reads secrets into the result."""
    if not isinstance(raw, dict):
        raise ConfigError("config-not-an-object")
    _reject_secret_keys(raw, "file")
    unknown = set(raw) - _KEYS
    if unknown:
        raise ConfigError("config-unknown-key")
    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        raise ConfigError("config-enabled-invalid")
    try:
        ceiling = Ckr6Mode(raw.get("ceiling", "enforce" if enabled else "off"))
    except ValueError:
        raise ConfigError("config-ceiling-invalid") from None
    if not enabled:
        ceiling = Ckr6Mode.OFF
    repos = raw.get("allowed_repositories")
    if repos != [GITHUB_REPOSITORY]:
        # The producer workflow, bridge and readers are scoped to exactly one repository.
        raise ConfigError("config-allowed-repositories-invalid")
    if raw.get("request_author_login") != DEFAULT_ALLOWED_ACTOR:
        # The producer only answers requests from this owner identity (workflow actor check).
        raise ConfigError("config-request-author-login-invalid")
    host_instructions = raw.get("host_instructions")
    if type(host_instructions) is not str or not host_instructions.strip() or len(host_instructions) > _TEXT_MAX:
        raise ConfigError("config-host-instructions-invalid")
    data_source = raw.get("data_source_id", env.get(DATA_SOURCE_ENV))
    if data_source is not None and (type(data_source) is not str or not _DATA_SOURCE.fullmatch(data_source.strip())):
        raise ConfigError("config-data-source-id-invalid")
    provider = _provider(raw["provider"]) if raw.get("provider") is not None else None
    allow_nonmaterial = raw.get("allow_verified_nonmaterial_issue_start", False)
    if type(allow_nonmaterial) is not bool:
        raise ConfigError("config-nonmaterial-issue-start-invalid")
    strict_preflight = raw.get("require_verified_task_preflight", False)
    if type(strict_preflight) is not bool:
        raise ConfigError("config-task-preflight-invalid")
    config = ProductionConfig(
        enabled=enabled, ceiling=ceiling,
        mode_file=_abs_path(raw, "mode_file"),
        allowed_repositories=(GITHUB_REPOSITORY,),
        request_author_login=DEFAULT_ALLOWED_ACTOR,
        max_clock_skew_seconds=_int(raw, "max_clock_skew_seconds", 1, 300, 120),
        session_ttl_seconds=_int(raw, "session_ttl_seconds", 1, 3600, 300),
        receipt_ttl_seconds=_int(raw, "receipt_ttl_seconds", 1, 300, 60),
        max_polls=_int(raw, "max_polls", 1, _MAX_POLLS, _MAX_POLLS),
        poll_spacing_seconds=_int(raw, "poll_spacing_seconds", _POLL_INTERVAL, 300, _POLL_INTERVAL),
        deadline_seconds=_int(raw, "deadline_seconds", 1, _DEADLINE, _DEADLINE),
        data_source_id=data_source.strip() if data_source else None,
        journal_dir=_abs_path(raw, "journal_dir"),
        audit_log_path=_abs_path(raw, "audit_log_path"),
        metrics_path=_abs_path(raw, "metrics_path", required=False),
        host_instructions=host_instructions.strip(),
        github_timeout_seconds=_num(raw, "github_timeout_seconds", 0, 120, 30),
        github_max_response_bytes=_int(raw, "github_max_response_bytes", 1024, 8 * 1024 * 1024, 8 * 1024 * 1024),
        provider=provider, allow_verified_nonmaterial_issue_start=allow_nonmaterial,
        require_verified_task_preflight=strict_preflight,
    )
    if config.enabled:
        if config.data_source_id is None:
            raise ConfigError("config-data-source-id-required")
        if not env.get(GITHUB_TOKEN_ENV, "").strip():
            raise ConfigError("config-github-token-missing")
        if not env.get(NOTION_TOKEN_ENV, "").strip():
            raise ConfigError("config-notion-token-missing")
        if config.ceiling is Ckr6Mode.ENFORCE:
            if config.provider is None:
                raise ConfigError("config-provider-required")
            if not env.get(PROVIDER_CREDENTIAL_ENV, "").strip():
                raise ConfigError("config-provider-credential-missing")
    return config


def load_config(env: Mapping[str, str] | None = None) -> ProductionConfig:
    """Read ``AGENT_OS_CKR6_CONFIG``. Absent variable = OFF with no other settings required."""
    env = os.environ if env is None else env
    if CONFIG_ENV not in env:
        return parse_config({
            "enabled": False, "allowed_repositories": [GITHUB_REPOSITORY],
            "request_author_login": DEFAULT_ALLOWED_ACTOR, "host_instructions": "CKR6 disabled",
            "mode_file": os.devnull, "journal_dir": os.devnull, "audit_log_path": os.devnull,
        }, {})
    path = env[CONFIG_ENV]
    if type(path) is not str or not os.path.isabs(path) or "\x00" in path:
        raise ConfigError("config-path-invalid")
    try:
        fd = _open_trusted_regular(path)
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(_MAX_CONFIG_BYTES + 1)
        if len(data) > _MAX_CONFIG_BYTES:
            raise ConfigError("config-file-invalid")
        raw = json.loads(data.decode("utf-8"))
    except _UntrustedRegularFile as exc:
        raise ConfigError(str(exc)) from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ConfigError("config-file-unreadable") from None
    return parse_config(raw, env)


class ModeSwitch:
    """Re-read on every decision. Can only lower the configured ceiling."""

    def __init__(self, config: ProductionConfig) -> None:
        self._ceiling = config.ceiling if config.enabled else Ckr6Mode.OFF
        self._path = config.mode_file
        if self._ceiling is not Ckr6Mode.OFF:
            # A missing switch remains OFF, but an existing untrusted file
            # must never qualify an enabled service at startup.
            try:
                fd = _open_trusted_regular(self._path)
            except FileNotFoundError:
                pass
            except OSError:
                raise ConfigError("config-mode-file-untrusted") from None
            else:
                os.close(fd)

    def current(self) -> Ckr6Mode:
        if self._ceiling is Ckr6Mode.OFF:
            return Ckr6Mode.OFF
        try:
            fd = _open_trusted_regular(self._path)
            with os.fdopen(fd, "rb") as handle:
                raw = handle.read(34)  # detect any trailing content beyond the accepted limit
            if len(raw) > 33:
                return Ckr6Mode.OFF
            requested = Ckr6Mode(raw.decode("ascii").strip())
        except (OSError, UnicodeDecodeError, ValueError):
            return Ckr6Mode.OFF  # unknown or untrusted switch fails closed
        return requested if requested.rank <= self._ceiling.rank else self._ceiling

    def enforcing(self) -> bool:
        return self.current() is Ckr6Mode.ENFORCE
