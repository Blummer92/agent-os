"""Pure mapping from ast-grep advisory reports to structural findings.

This module runs no subprocess, reads no git state, and touches no network:
the MCP ast-grep tool remains the single engine route. It only translates a
report that already carries the advisory's identity bindings (head/base/blob
SHAs) into :class:`StructuralFinding` values for a
:class:`CodingKnowledgeRequest`, or refuses. Any invalid or non-observed
report raises :class:`StructuralContextRefused`; partial findings are never
returned. A refused report must be treated by the caller as "no structural
context": the request proceeds without findings and the selector falls back
to exactly today's behavior.
"""

from __future__ import annotations

from typing import Any, Mapping

from agent_memory_context_manager.coding_knowledge_selection import (
    MAX_STRUCTURAL_FINDINGS,
    StructuralFinding,
)

_ADVISORY_SCHEMA = "agent-os-ast-grep-advisory/1"
_ENGINE_NAME = "ast-grep-py"
_ENGINE_VERSION = "0.51.3"
_ACCEPTED_OPERATIONS = frozenset(
    {"definitions", "changed-definitions", "sync-function-pattern"}
)
_FINDING_FIELDS = frozenset(
    {
        "source_path",
        "kind",
        "name",
        "line_start",
        "line_end",
        "column_start",
        "column_end",
        "blob_sha1",
        "head_sha",
        "base_sha",
        "support",
    }
)
_REQUIRED_FINDING_FIELDS = frozenset(
    {
        "source_path",
        "kind",
        "name",
        "line_start",
        "line_end",
        "column_start",
        "column_end",
        "blob_sha1",
        "head_sha",
    }
)


class StructuralContextRefused(ValueError):
    """A report or finding payload refused as structural context.

    ``reason_code`` carries the advisory's own reason code when the report
    supplied one (a refusal payload), and otherwise names the validation
    failure. Callers must never treat a refusal as partial findings.
    """

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


def _report_reason(report: Mapping[str, Any]) -> str | None:
    reason = report.get("reason_code")
    if type(reason) is str and reason.strip():
        return reason
    return None


def _refuse(report: Mapping[str, Any], default: str) -> StructuralContextRefused:
    return StructuralContextRefused(_report_reason(report) or default)


def _is_sha1(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 40
        and all(char in "0123456789abcdef" for char in value)
    )


def structural_findings_from_report(
    report: Mapping[str, Any],
) -> tuple[StructuralFinding, ...]:
    """Map one advisory report to verified structural findings.

    Validates the report strictly: schema, ``observed`` status, the
    advisory-only binding flags, the pinned engine identity, the head SHA,
    and every file/finding record. ``base_sha`` on each finding comes from
    the file's ``base_git_blob_sha1`` when present (changed-definitions
    reports); definitions and sync-function-pattern reports carry none.
    """
    if not isinstance(report, Mapping):
        raise StructuralContextRefused("structural-context-malformed-report")
    if report.get("schema") != _ADVISORY_SCHEMA:
        raise _refuse(report, "structural-context-schema-mismatch")
    if report.get("status") != "observed":
        raise _refuse(report, "structural-context-not-observed")
    if report.get("operation") not in _ACCEPTED_OPERATIONS:
        raise _refuse(report, "structural-context-unsupported-operation")
    if (
        report.get("advisory_only") is not True
        or report.get("merge_authority") is not False
        or report.get("ckr_integration") is not False
    ):
        raise _refuse(report, "structural-context-binding-mismatch")
    engine = report.get("engine")
    if (
        not isinstance(engine, Mapping)
        or engine.get("name") != _ENGINE_NAME
        or engine.get("version") != _ENGINE_VERSION
    ):
        raise _refuse(report, "structural-context-engine-mismatch")
    head_sha = report.get("head_sha")
    if not _is_sha1(head_sha):
        raise _refuse(report, "structural-context-invalid-head-sha")
    base_sha = report.get("base_sha")
    if base_sha is not None and not _is_sha1(base_sha):
        raise _refuse(report, "structural-context-invalid-base-sha")
    tree_sha = report.get("tree_sha")
    if tree_sha is not None and not _is_sha1(tree_sha):
        raise _refuse(report, "structural-context-invalid-tree-sha")
    files = report.get("files")
    if not isinstance(files, list):
        raise _refuse(report, "structural-context-malformed-files")

    findings: list[StructuralFinding] = []
    for record in files:
        if not isinstance(record, Mapping):
            raise _refuse(report, "structural-context-malformed-file")
        path = record.get("path")
        blob_sha1 = record.get("git_blob_sha1")
        if type(path) is not str or not _is_sha1(blob_sha1):
            raise _refuse(report, "structural-context-malformed-file")
        file_base_sha = record.get("base_git_blob_sha1")
        if file_base_sha is not None and not _is_sha1(file_base_sha):
            raise _refuse(report, "structural-context-malformed-file")
        file_findings = record.get("findings")
        if not isinstance(file_findings, list):
            raise _refuse(report, "structural-context-malformed-file")
        finding_count = record.get("finding_count")
        if type(finding_count) is not int or finding_count != len(file_findings):
            raise _refuse(report, "structural-context-finding-count-mismatch")
        for raw in file_findings:
            if not isinstance(raw, Mapping):
                raise _refuse(report, "structural-context-invalid-finding")
            try:
                findings.append(
                    StructuralFinding(
                        source_path=path,
                        kind=raw.get("kind"),
                        name=raw.get("name"),
                        line_start=raw.get("line_start"),
                        line_end=raw.get("line_end"),
                        column_start=raw.get("column_start"),
                        column_end=raw.get("column_end"),
                        blob_sha1=blob_sha1,
                        head_sha=head_sha,
                        base_sha=file_base_sha,
                    )
                )
            except (TypeError, ValueError) as exc:
                raise _refuse(
                    report, "structural-context-invalid-finding"
                ) from exc
    if len(findings) > MAX_STRUCTURAL_FINDINGS:
        raise _refuse(report, "structural-context-oversized")
    return tuple(findings)


def parse_structural_findings(value: object) -> tuple[StructuralFinding, ...]:
    """Parse the MCP tool's structural-findings parameter strictly.

    ``value`` must be a list of mappings whose keys are exactly the
    :class:`StructuralFinding` fields (``base_sha`` and ``support`` may be
    omitted). Any malformation or oversize raises :class:`ValueError`;
    ``support``, when present, must be ``"verified"``.
    """
    if type(value) is not list:
        raise ValueError("structural_findings must be a list of mappings")
    if len(value) > MAX_STRUCTURAL_FINDINGS:
        raise ValueError("structural_findings is oversized")
    findings: list[StructuralFinding] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError("structural_findings must be a list of mappings")
        keys = set(item)
        if not _REQUIRED_FINDING_FIELDS <= keys or not keys <= _FINDING_FIELDS:
            raise ValueError(
                "structural_findings entries must use StructuralFinding fields"
            )
        try:
            findings.append(StructuralFinding(**dict(item)))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"structural_findings entry is malformed: {exc}") from exc
    return tuple(findings)


__all__ = [
    "StructuralContextRefused",
    "parse_structural_findings",
    "structural_findings_from_report",
]
