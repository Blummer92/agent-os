from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from operator import eq, ge, gt, le, lt
from typing import Any, Literal

from .reason_codes import normalize_reason_codes

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}$")
_MAX_ITEMS = 64
_MAX_TEXT = 4096
# Runtime observations are reusable for at most one day; a shorter producer
# window wins. This bound does not grant permission to install or retry.
MAX_READINESS_TTL = timedelta(days=1)
_PIN_VERSION_RE = re.compile(r"[0-9][A-Za-z0-9._+!-]{0,255}")
_PACKAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")
_VERSION_NUMBER = r"(?:0|[1-9][0-9]{0,8})"
_RUNTIME_VERSION_RE = re.compile(rf"{_VERSION_NUMBER}(?:\.{_VERSION_NUMBER}){{0,2}}")
_RUNTIME_CLAUSE_RE = re.compile(rf"(==|>=|<=|>|<)({_RUNTIME_VERSION_RE.pattern})")
_RUNTIME_OPERATORS = {"==": eq, ">=": ge, "<=": le, ">": gt, "<": lt}


class DependencyEcosystem(str, Enum):
    PYTHON_PIP = "python-pip"
    NODE_NPM = "node-npm"


class DependencyInstallMode(str, Enum):
    NORMAL = "normal"
    QUALIFICATION_ONLY = "qualification-only"
    ABSENT_AUTHORIZED_LOCK_GENERATION = "absent-authorized-lock-generation"


class DependencyCacheState(str, Enum):
    NOT_APPLICABLE = "not-applicable"
    CURRENT_COMPLETE = "current-complete"
    STALE = "stale"
    INCOMPLETE = "incomplete"
    UNKNOWN = "unknown"


class DependencyPreparationStatus(str, Enum):
    READY = "ready"
    PREPARATION_REQUIRED = "preparation-required"
    SOURCE_UPDATE_REQUIRED = "source-update-required"
    BLOCKED = "blocked"
    FAILED = "failed"


class ReproducibilityLevel(str, Enum):
    DECLARED = "declared"
    RESOLVED = "resolved"
    LOCKED = "locked"
    HASH_VERIFIED = "hash-verified"


def _bounded_text(value: object, name: str) -> str:
    if type(value) is not str or not value or "\x00" in value:
        raise TypeError(f"{name} must be non-empty NUL-free exact text")
    if len(value.encode("utf-8")) > _MAX_TEXT:
        raise ValueError(f"{name} exceeds the bounded byte length")
    return value


def _relative_path(value: object, name: str, *, allow_root: bool = False) -> str:
    text = _bounded_text(value, name)
    if allow_root and text == ".":
        return text
    if "\\" in text or text.startswith("/") or posixpath.normpath(text) != text:
        raise ValueError(f"{name} must be a canonical repository-relative POSIX path")
    if any(part in ("", ".", "..") for part in text.split("/")):
        raise ValueError(f"{name} must not contain empty, dot, or parent segments")
    return text


def _sha256(value: object, name: str) -> str:
    text = _bounded_text(value, name)
    if not _SHA256_RE.fullmatch(text):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")
    return text


def _sha40(value: object, name: str) -> str:
    text = _bounded_text(value, name)
    if not _SHA40_RE.fullmatch(text):
        raise ValueError(f"{name} must be a full lowercase commit SHA")
    return text


def _identifier(value: object, name: str) -> str:
    text = _bounded_text(value, name)
    if not _ID_RE.fullmatch(text):
        raise ValueError(f"{name} contains unsupported characters")
    return text


def _sorted_unique(values: object, name: str) -> tuple[str, ...]:
    if type(values) is not tuple:
        raise TypeError(f"{name} must be an exact tuple of strings")
    items = values
    if len(items) > _MAX_ITEMS:
        raise ValueError(f"{name} exceeds the bounded item count")
    for item in items:
        _identifier(item, name)
    canonical = tuple(sorted(set(items)))
    if tuple(items) != canonical:
        raise ValueError(f"{name} must be sorted and unique")
    return canonical


def _content_id(prefix: str, payload: object) -> str:
    # Import after contract module initialization to avoid the checkpoint
    # package facade loading this same capability layer.
    from scripts.agent_os_execution_checkpoint.identity import canonical_json_bytes

    digest = hashlib.sha256(
        prefix.encode("utf-8") + b"\0" + canonical_json_bytes(payload)
    ).hexdigest()
    return f"{prefix}:{digest}"


def _utc_datetime(value: object, name: str) -> datetime:
    text = _bounded_text(value, name)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{name} must be ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError(f"{name} is outside the supported UTC range") from exc


def _utc_text(moment: datetime) -> str:
    return moment.isoformat().removesuffix("+00:00") + "Z"


def _runtime_requirement_clauses(
    requirement: str, ecosystem: DependencyEcosystem
) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """Bounded comparison grammar, not a pip/npm resolver.

    Numeric versions have one to three components. Comparisons (==, >=, >,
    <=, <) may be joined by commas or whitespace and all must hold. Explicit
    Python/Node prefixes are accepted for existing spec identities. Bare
    versions, wildcards, aliases, prereleases and OR ranges are not interpreted.
    """
    prefix = "python" if ecosystem is DependencyEcosystem.PYTHON_PIP else "node"
    raw = requirement.removeprefix(prefix).strip()
    groups = raw.split(",")
    if any(not group.strip() for group in groups):
        raise ValueError("dependency.runtime-requirement-invalid")
    clauses = []
    for group in groups:
        for item in group.split():
            match = _RUNTIME_CLAUSE_RE.fullmatch(item)
            if match is None:
                raise ValueError("dependency.runtime-requirement-invalid")
            op, version = match.groups()
            clauses.append((op, _runtime_version_parts(version)))
    return tuple(clauses)


def _runtime_version_parts(version: str) -> tuple[int, ...]:
    parts = tuple(map(int, version.split(".")))
    return parts + (0,) * (3 - len(parts))


def _runtime_satisfies(spec: RequiredEnvironmentSpec, runtime_version: str) -> bool:
    if spec.ecosystem is DependencyEcosystem.NODE_NPM:
        runtime_version = runtime_version.removeprefix("v")
    if not _RUNTIME_VERSION_RE.fullmatch(runtime_version):
        return False
    observed = _runtime_version_parts(runtime_version)
    return all(
        _RUNTIME_OPERATORS[operator](observed, target)
        for operator, target in _runtime_requirement_clauses(
            spec.runtime_requirement, spec.ecosystem
        )
    )


def _require_package_artifacts(spec: RequiredEnvironmentSpec) -> None:
    if spec.package_root == ".":
        return
    for artifact in (spec.dependency_manifest_identity, spec.lock_or_constraints_identity):
        if artifact is not None and not artifact.relative_path.startswith(f"{spec.package_root}/"):
            raise ValueError("dependency.artifact-outside-package-root")


@dataclass(frozen=True, slots=True, kw_only=True)
class DependencyArtifactIdentity:
    relative_path: str
    sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "relative_path", _relative_path(self.relative_path, "relative_path")
        )
        object.__setattr__(self, "sha256", _sha256(self.sha256, "sha256"))


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalProjectRequirement:
    relative_path: str
    sha256: str
    editable: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "relative_path", _relative_path(self.relative_path, "relative_path")
        )
        object.__setattr__(self, "sha256", _sha256(self.sha256, "sha256"))
        if type(self.editable) is not bool:
            raise TypeError("editable must be an exact boolean")


@dataclass(frozen=True, slots=True, kw_only=True)
class QualificationOnlyDependencyPin:
    package: str
    version: str

    def __post_init__(self) -> None:
        package = _bounded_text(self.package, "package")
        if not _PACKAGE_RE.fullmatch(package):
            raise ValueError("qualification-only package must be a package name")
        version = _bounded_text(self.version, "version")
        if not _PIN_VERSION_RE.fullmatch(version):
            raise ValueError("qualification-only version must be an exact pin")

    @property
    def requirement(self) -> str:
        return f"{self.package}=={self.version}"


@dataclass(frozen=True, slots=True, kw_only=True)
class RequiredEnvironmentSpec:
    ecosystem: DependencyEcosystem
    package_root: str
    runtime_requirement: str
    dependency_manifest_identity: DependencyArtifactIdentity
    lock_or_constraints_identity: DependencyArtifactIdentity | None
    install_mode: DependencyInstallMode
    approved_source_identity: str
    required_validation_command_ids: tuple[str, ...]
    local_project_requirements: tuple[LocalProjectRequirement, ...] = ()
    qualification_only_pins: tuple[QualificationOnlyDependencyPin, ...] = ()
    required_environment_id: str = ""

    def __post_init__(self) -> None:
        if type(self.ecosystem) is not DependencyEcosystem:
            raise TypeError("ecosystem must be exact DependencyEcosystem")
        if type(self.install_mode) is not DependencyInstallMode:
            raise TypeError("install_mode must be exact DependencyInstallMode")
        object.__setattr__(
            self,
            "package_root",
            _relative_path(self.package_root, "package_root", allow_root=True),
        )
        object.__setattr__(
            self,
            "runtime_requirement",
            _bounded_text(self.runtime_requirement, "runtime_requirement"),
        )
        if type(self.dependency_manifest_identity) is not DependencyArtifactIdentity:
            raise TypeError(
                "dependency_manifest_identity must be exact DependencyArtifactIdentity"
            )
        if (
            self.lock_or_constraints_identity is not None
            and type(self.lock_or_constraints_identity) is not DependencyArtifactIdentity
        ):
            raise TypeError(
                "lock_or_constraints_identity must be exact DependencyArtifactIdentity or None"
            )
        _require_package_artifacts(self)
        if type(self.local_project_requirements) is not tuple:
            raise TypeError("local_project_requirements must be an exact tuple")
        if type(self.qualification_only_pins) is not tuple:
            raise TypeError("qualification_only_pins must be an exact tuple")
        projects = self.local_project_requirements
        if len(projects) > _MAX_ITEMS or any(
            type(item) is not LocalProjectRequirement for item in projects
        ):
            raise TypeError("local_project_requirements is malformed")
        paths = tuple(item.relative_path for item in projects)
        if paths != tuple(sorted(set(paths))):
            raise ValueError("local_project_requirements must be sorted and unique by path")
        pins = self.qualification_only_pins
        if len(pins) > _MAX_ITEMS or any(
            type(item) is not QualificationOnlyDependencyPin for item in pins
        ):
            raise TypeError("qualification_only_pins is malformed")
        packages = tuple(item.package for item in pins)
        if packages != tuple(sorted(set(packages))):
            raise ValueError("qualification_only_pins must be sorted and unique by package")
        if pins and self.install_mode is not DependencyInstallMode.QUALIFICATION_ONLY:
            raise ValueError(
                "qualification-only pins require qualification-only install mode"
            )
        if self.install_mode is DependencyInstallMode.QUALIFICATION_ONLY and not pins:
            raise ValueError(
                "qualification-only install mode requires at least one exact pin"
            )
        if self.install_mode is DependencyInstallMode.ABSENT_AUTHORIZED_LOCK_GENERATION:
            if (
                self.ecosystem is not DependencyEcosystem.NODE_NPM
                or self.lock_or_constraints_identity is not None
            ):
                raise ValueError(
                    "authorized lock generation is only valid for Node/npm without a lock"
                )
        object.__setattr__(
            self,
            "approved_source_identity",
            _identifier(self.approved_source_identity, "approved_source_identity"),
        )
        object.__setattr__(
            self,
            "required_validation_command_ids",
            _sorted_unique(
                self.required_validation_command_ids,
                "required_validation_command_ids",
            ),
        )
        payload = required_environment_spec_payload(self, include_id=False)
        expected = _content_id("required-environment", payload)
        if self.required_environment_id and self.required_environment_id != expected:
            raise ValueError("required_environment_id does not match spec content")
        object.__setattr__(self, "required_environment_id", expected)


@dataclass(frozen=True, slots=True, kw_only=True)
class DependencyReadinessEvidence:
    execution_surface_id: str
    workspace_identity: str
    source_sha: str
    required_environment_id: str
    package_root: str
    ecosystem: DependencyEcosystem
    runtime_version: str
    package_manager_version: str
    declared_dependency_identity: str
    lock_or_constraints_identity: str | None
    install_mode: DependencyInstallMode
    source_or_registry_identity: str
    cache_state: DependencyCacheState
    preparation_status: DependencyPreparationStatus
    resolved_dependency_identity: str | None
    environment_health_evidence_id: str
    observed_at: str
    expires_at: str
    reproducibility_level: ReproducibilityLevel
    reason_codes: tuple[str, ...] = ()
    dependency_readiness_evidence_id: str = ""
    execution_authorized: Literal[False] = field(default=False, init=False)
    side_effects_authorized: Literal[False] = field(default=False, init=False)
    retry_attempted: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        for name in (
            "execution_surface_id",
            "workspace_identity",
            "required_environment_id",
            "runtime_version",
            "package_manager_version",
            "source_or_registry_identity",
            "environment_health_evidence_id",
        ):
            object.__setattr__(self, name, _identifier(getattr(self, name), name))
        object.__setattr__(self, "source_sha", _sha40(self.source_sha, "source_sha"))
        from scripts.agent_os_execution_checkpoint.identity import canonical_content_id

        canonical_content_id(self.required_environment_id, "required-environment", "required_environment_id")
        object.__setattr__(
            self, "declared_dependency_identity",
            _sha256(self.declared_dependency_identity, "declared_dependency_identity"),
        )
        object.__setattr__(
            self,
            "package_root",
            _relative_path(self.package_root, "package_root", allow_root=True),
        )
        if self.lock_or_constraints_identity is not None:
            object.__setattr__(
                self,
                "lock_or_constraints_identity",
                _sha256(
                    self.lock_or_constraints_identity,
                    "lock_or_constraints_identity",
                ),
            )
        if self.resolved_dependency_identity is not None:
            object.__setattr__(
                self,
                "resolved_dependency_identity",
                _identifier(
                    self.resolved_dependency_identity,
                    "resolved_dependency_identity",
                ),
            )
        for name, enum_type in (
            ("ecosystem", DependencyEcosystem),
            ("install_mode", DependencyInstallMode),
            ("cache_state", DependencyCacheState),
            ("preparation_status", DependencyPreparationStatus),
            ("reproducibility_level", ReproducibilityLevel),
        ):
            if type(getattr(self, name)) is not enum_type:
                raise TypeError(f"{name} must be exact {enum_type.__name__}")
        if type(self.reason_codes) is not tuple:
            raise TypeError("reason_codes must be an exact tuple")
        if normalize_reason_codes(self.reason_codes) != self.reason_codes:
            raise ValueError("reason_codes must be sorted and unique")
        observed = _utc_datetime(self.observed_at, "observed_at")
        expires = _utc_datetime(self.expires_at, "expires_at")
        if not timedelta(0) < expires - observed <= MAX_READINESS_TTL:
            raise ValueError("dependency.readiness-expiry-out-of-bounds")
        object.__setattr__(self, "observed_at", _utc_text(observed))
        object.__setattr__(self, "expires_at", _utc_text(expires))
        if (
            self.preparation_status is DependencyPreparationStatus.READY
            and not self.resolved_dependency_identity
        ):
            raise ValueError("READY evidence requires resolved_dependency_identity")
        if (
            self.preparation_status is DependencyPreparationStatus.READY
            and self.reason_codes
        ):
            raise ValueError("READY evidence cannot carry blocker reason codes")
        if self.preparation_status is DependencyPreparationStatus.READY:
            if self.cache_state not in (
                DependencyCacheState.CURRENT_COMPLETE, DependencyCacheState.NOT_APPLICABLE
            ):
                raise ValueError("dependency.ready-cache-invalid")
            # The existing #1197 producer deliberately reports RESOLVED when a
            # lockless Python package's resolved identity has been observed.
            # With no lock to verify, it must not fabricate LOCKED evidence.
            if self.reproducibility_level not in (ReproducibilityLevel.LOCKED, ReproducibilityLevel.HASH_VERIFIED) and not (
                self.ecosystem is DependencyEcosystem.PYTHON_PIP
                and self.lock_or_constraints_identity is None
                and self.reproducibility_level is ReproducibilityLevel.RESOLVED
            ):
                raise ValueError("dependency.ready-reproducibility-invalid")
        elif not self.reason_codes:
            raise ValueError("dependency.non-ready-reason-required")
        payload = dependency_readiness_evidence_payload(self, include_id=False)
        expected = _content_id("dependency-readiness", payload)
        if (
            self.dependency_readiness_evidence_id
            and self.dependency_readiness_evidence_id != expected
        ):
            raise ValueError(
                "dependency_readiness_evidence_id does not match evidence content"
            )
        object.__setattr__(
            self, "dependency_readiness_evidence_id", expected
        )

    def is_current(self, at: str) -> bool:
        moment = _utc_datetime(at, "at")
        return _utc_datetime(self.observed_at, "observed_at") <= moment < _utc_datetime(
            self.expires_at, "expires_at"
        )


def readiness_matches_spec(
    spec: RequiredEnvironmentSpec, readiness: DependencyReadinessEvidence
) -> bool:
    """Enforce #1197's identity join; mismatches raise a specific reason.

    Runtime currentness, source-head, surface/workspace and authorization are
    independent bindings owned by callers; this performs no reads or writes.
    """
    if type(spec) is not RequiredEnvironmentSpec:
        raise TypeError("spec must be exact RequiredEnvironmentSpec")
    if type(readiness) is not DependencyReadinessEvidence:
        raise TypeError("readiness must be exact DependencyReadinessEvidence")
    lock = spec.lock_or_constraints_identity
    checks = (
        (readiness.required_environment_id == spec.required_environment_id, "dependency.required-environment-mismatch"),
        (readiness.package_root == spec.package_root, "dependency.package-root-mismatch"),
        (readiness.ecosystem is spec.ecosystem, "dependency.ecosystem-mismatch"),
        (readiness.install_mode is spec.install_mode, "dependency.install-mode-mismatch"),
        (readiness.declared_dependency_identity == spec.dependency_manifest_identity.sha256, "dependency.manifest-drift"),
        (readiness.lock_or_constraints_identity == (None if lock is None else lock.sha256), "dependency.lock-mismatch"),
        (readiness.source_or_registry_identity == spec.approved_source_identity, "dependency.package-source-drift"),
        (_runtime_satisfies(spec, readiness.runtime_version), "runtime.incompatible"),
    )
    for matches, reason in checks:
        if not matches:
            raise ValueError(reason)
    _require_package_artifacts(spec)
    return True


def required_environment_spec_payload(
    spec: RequiredEnvironmentSpec, *, include_id: bool = True
) -> dict[str, Any]:
    if type(spec) is not RequiredEnvironmentSpec:
        raise TypeError("spec must be exact RequiredEnvironmentSpec")
    payload: dict[str, Any] = {
        "ecosystem": spec.ecosystem.value,
        "package_root": spec.package_root,
        "runtime_requirement": spec.runtime_requirement,
        "dependency_manifest_identity": asdict(spec.dependency_manifest_identity),
        "lock_or_constraints_identity": (
            None
            if spec.lock_or_constraints_identity is None
            else asdict(spec.lock_or_constraints_identity)
        ),
        "install_mode": spec.install_mode.value,
        "local_project_requirements": [
            asdict(item) for item in spec.local_project_requirements
        ],
        "qualification_only_pins": [
            asdict(item) for item in spec.qualification_only_pins
        ],
        "approved_source_identity": spec.approved_source_identity,
        "required_validation_command_ids": list(spec.required_validation_command_ids),
    }
    if include_id:
        payload["required_environment_id"] = spec.required_environment_id
    return payload


REQUIRED_ENVIRONMENT_SPEC_PAYLOAD_FIELDS = frozenset(
    {
        "ecosystem",
        "package_root",
        "runtime_requirement",
        "dependency_manifest_identity",
        "lock_or_constraints_identity",
        "install_mode",
        "local_project_requirements",
        "qualification_only_pins",
        "approved_source_identity",
        "required_validation_command_ids",
        "required_environment_id",
    }
)


def _reconstruct_artifact_identity(value: object, name: str) -> DependencyArtifactIdentity:
    if type(value) is not dict or set(value) != {"relative_path", "sha256"}:
        raise ValueError(f"{name} payload fields drift")
    return DependencyArtifactIdentity(
        relative_path=value["relative_path"], sha256=value["sha256"]
    )


def reconstruct_required_environment_spec(payload: object) -> RequiredEnvironmentSpec:
    """Rebuild the exact canonical spec from ``required_environment_spec_payload``.

    This is the one canonical inverse of the payload serializer above, so no
    consumer needs a second reconstruction owner. It is pure: no filesystem,
    network, process, or environment access, and it grants no authority. The
    payload must carry its asserted ``required_environment_id``; a missing,
    malformed, drifted, or content-mismatched payload fails closed rather than
    yielding a recomputed identity.
    """
    if (
        type(payload) is not dict
        or set(payload) != REQUIRED_ENVIRONMENT_SPEC_PAYLOAD_FIELDS
    ):
        raise ValueError("required_environment_spec payload fields drift")
    asserted_id = payload["required_environment_id"]
    if type(asserted_id) is not str or not asserted_id:
        raise ValueError("required_environment_id must be asserted by the payload")
    projects_value = payload["local_project_requirements"]
    pins_value = payload["qualification_only_pins"]
    command_ids = payload["required_validation_command_ids"]
    if (
        type(projects_value) is not list
        or type(pins_value) is not list
        or type(command_ids) is not list
    ):
        raise ValueError("required_environment_spec nested lists are malformed")

    projects: list[LocalProjectRequirement] = []
    for item in projects_value:
        if type(item) is not dict or set(item) != {"relative_path", "sha256", "editable"}:
            raise ValueError("local_project_requirements payload fields drift")
        projects.append(
            LocalProjectRequirement(
                relative_path=item["relative_path"],
                sha256=item["sha256"],
                editable=item["editable"],
            )
        )
    pins: list[QualificationOnlyDependencyPin] = []
    for item in pins_value:
        if type(item) is not dict or set(item) != {"package", "version"}:
            raise ValueError("qualification_only_pins payload fields drift")
        pins.append(
            QualificationOnlyDependencyPin(
                package=item["package"], version=item["version"]
            )
        )

    lock_value = payload["lock_or_constraints_identity"]
    return RequiredEnvironmentSpec(
        ecosystem=DependencyEcosystem(payload["ecosystem"]),
        package_root=payload["package_root"],
        runtime_requirement=payload["runtime_requirement"],
        dependency_manifest_identity=_reconstruct_artifact_identity(
            payload["dependency_manifest_identity"], "dependency_manifest_identity"
        ),
        lock_or_constraints_identity=(
            None
            if lock_value is None
            else _reconstruct_artifact_identity(
                lock_value, "lock_or_constraints_identity"
            )
        ),
        install_mode=DependencyInstallMode(payload["install_mode"]),
        local_project_requirements=tuple(projects),
        qualification_only_pins=tuple(pins),
        approved_source_identity=payload["approved_source_identity"],
        required_validation_command_ids=tuple(command_ids),
        required_environment_id=asserted_id,
    )


def dependency_readiness_evidence_payload(
    evidence: DependencyReadinessEvidence, *, include_id: bool = True
) -> dict[str, Any]:
    if type(evidence) is not DependencyReadinessEvidence:
        raise TypeError("evidence must be exact DependencyReadinessEvidence")
    payload: dict[str, Any] = {
        "execution_surface_id": evidence.execution_surface_id,
        "workspace_identity": evidence.workspace_identity,
        "source_sha": evidence.source_sha,
        "required_environment_id": evidence.required_environment_id,
        "package_root": evidence.package_root,
        "ecosystem": evidence.ecosystem.value,
        "runtime_version": evidence.runtime_version,
        "package_manager_version": evidence.package_manager_version,
        "declared_dependency_identity": evidence.declared_dependency_identity,
        "lock_or_constraints_identity": evidence.lock_or_constraints_identity,
        "install_mode": evidence.install_mode.value,
        "source_or_registry_identity": evidence.source_or_registry_identity,
        "cache_state": evidence.cache_state.value,
        "preparation_status": evidence.preparation_status.value,
        "resolved_dependency_identity": evidence.resolved_dependency_identity,
        "environment_health_evidence_id": evidence.environment_health_evidence_id,
        "observed_at": evidence.observed_at,
        "expires_at": evidence.expires_at,
        "reproducibility_level": evidence.reproducibility_level.value,
        "reason_codes": list(evidence.reason_codes),
        "execution_authorized": False,
        "side_effects_authorized": False,
        "retry_attempted": False,
    }
    if include_id:
        payload["dependency_readiness_evidence_id"] = (
            evidence.dependency_readiness_evidence_id
        )
    return payload


def reconstruct_dependency_readiness_evidence(payload: object) -> DependencyReadinessEvidence:
    """Rebuild canonical evidence and verify its asserted content identity."""
    if type(payload) is not dict:
        raise TypeError("dependency readiness evidence must be an exact dictionary")
    model_fields = DependencyReadinessEvidence.__dataclass_fields__
    if set(payload) != set(model_fields):
        raise ValueError("dependency-readiness evidence contains unknown or missing fields")
    kwargs = {}
    for name, field_info in model_fields.items():
        if not field_info.init:
            if payload[name] is not False:
                raise ValueError(f"dependency-readiness evidence cannot claim {name}=true")
        else:
            kwargs[name] = payload[name]
    from scripts.agent_os_execution_checkpoint.identity import canonical_content_id

    canonical_content_id(
        kwargs["dependency_readiness_evidence_id"],
        "dependency-readiness",
        "dependency_readiness_evidence_id",
    )
    if type(kwargs["reason_codes"]) is not list:
        raise TypeError("reason_codes must be an exact JSON array")
    kwargs["reason_codes"] = tuple(kwargs["reason_codes"])
    for name, enum_type in (
        ("ecosystem", DependencyEcosystem),
        ("install_mode", DependencyInstallMode),
        ("cache_state", DependencyCacheState),
        ("preparation_status", DependencyPreparationStatus),
        ("reproducibility_level", ReproducibilityLevel),
    ):
        if type(kwargs[name]) is not str:
            raise TypeError(f"{name} must be exact text")
        kwargs[name] = enum_type(kwargs[name])
    return DependencyReadinessEvidence(**kwargs)
