"""Fail an advisory CI job visibly when scanner evidence is not trustworthy (#3759/#3761).

The jscpd and pyan3 producers deliberately exit 0 and record ``scanner-error`` in
their JSON, and the upload step ignores missing files, so a broken scanner used to
leave a green job. This guard only *classifies* the producer's evidence file. It
grants no authority, changes no requiredness, and never gates the aggregate.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import re
import sys
from pathlib import Path

MAX_EVIDENCE_BYTES = 8_000_000
PREVIEW_LIMIT = 100
MAX_CANDIDATE_COUNT = 250_000
_SHA = re.compile(r"^[0-9a-f]{40}$")
ADVISORY_SCHEMAS = {"jscpd": "agent-os-jscpd-advisory/1", "pyan3": "agent-os-pyan3-advisory/1"}
PASSING = frozenset({"ok", "ok-zero-findings"})
_PROFILES = {
    "jscpd": frozenset({"pilot", "production", "test", "configuration"}),
    "pyan3": frozenset({"pilot", "production", "production-with-tests"}),
}
_CANDIDATE_KEYS = {
    "jscpd": frozenset({"firstFile", "secondFile", "format", "lines", "tokens"}),
    "pyan3": frozenset({"id", "kind", "file", "line"}),
}


MAX_ANNOTATION_CHARS = 200


def escape_workflow_command_value(detail: str) -> str:
    """Produce one bounded printable annotation, with literal percent escaped."""
    chunks = []
    remaining = MAX_ANNOTATION_CHARS
    for char in detail:
        if not char.isprintable():
            continue
        part = "%25" if char == "%" else char
        if len(part) > remaining:
            break
        chunks.append(part)
        remaining -= len(part)
    return "".join(chunks)


# Rows the jscpd producer lists apart from line clones: field -> (native mode, label).
_SEPARATE_MATCHES = {
    "verified_token_match_count": ("mild", "verified token-only"),
    "embedded_expression_match_count": ("strict", "embedded-expression"),
}


def _candidates_consistent(kind: str, data: dict, count: int) -> bool:
    """Check the ``candidates`` payload against ``candidate_count``.

    Both real producers always emit ``candidates`` as a list of objects
    truncated to 100 entries, flagged by ``truncated`` (jscpd) or
    ``candidates_truncated`` (pyan3). An untruncated report must list exactly
    ``count`` entries; a truncated report must list exactly the preview
    limit and declare a larger bounded count.
    Missing, non-list, non-object, or count-inconsistent payloads are not
    trustworthy evidence, even when ``status`` is ``ok``.
    """
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or any(
        not isinstance(entry, dict) or not _CANDIDATE_KEYS[kind].intersection(entry)
        for entry in candidates
    ):
        return False
    flag = "truncated" if kind == "jscpd" else "candidates_truncated"
    other_flag = "candidates_truncated" if flag == "truncated" else "truncated"
    truncated = data.get(flag, False)
    if type(truncated) is not bool or other_flag in data:
        return False
    if truncated:
        return len(candidates) == PREVIEW_LIMIT and count > PREVIEW_LIMIT
    return len(candidates) == count <= PREVIEW_LIMIT


def parse_evidence(raw: bytes) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate evidence key")
            result[key] = value
        return result

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


def classify(kind: str, path: Path, expected_sha: str) -> tuple[str, str]:
    """Validate one advisory report on disk; failures are report-only."""
    if not isinstance(kind, str) or kind not in ADVISORY_SCHEMAS:
        return "invalid-evidence", "unknown advisory kind"
    if not isinstance(expected_sha, str) or not _SHA.fullmatch(expected_sha):
        return "invalid-evidence", "expected head SHA is not a 40-hex commit"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return "invalid-evidence", "evidence must be a regular non-symlink file"
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as evidence:
            opened = os.fstat(evidence.fileno())
            if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
                return "invalid-evidence", "evidence file changed before it could be read"
            raw = evidence.read(MAX_EVIDENCE_BYTES + 1)
        if len(raw) > MAX_EVIDENCE_BYTES:
            return "invalid-evidence", "evidence exceeds the size cap"
        data = parse_evidence(raw)
    except FileNotFoundError:
        return "artifact-missing", f"{path} was not produced"
    except (OSError, ValueError, RecursionError):
        return "invalid-evidence", "evidence is unreadable or not JSON"
    return classify_payload(kind, data, expected_sha)


def classify_payload(kind: str, data: object, expected_sha: str) -> tuple[str, str]:
    """Shared report contract for the on-disk guard, health, and ZIP collector."""
    if not isinstance(kind, str) or kind not in ADVISORY_SCHEMAS:
        return "invalid-evidence", "unknown advisory kind"
    if not isinstance(expected_sha, str) or not _SHA.fullmatch(expected_sha):
        return "invalid-evidence", "expected head SHA is not a 40-hex commit"
    if not isinstance(data, dict) or data.get("schema") != ADVISORY_SCHEMAS[kind] or data.get("tool") != kind:
        return "invalid-evidence", "schema or tool does not match the producer contract"
    if data.get("head_sha") != expected_sha:
        return "stale-sha", "evidence head_sha does not match the pull request head"
    status = data.get("status")
    if status == "scanner-error":
        detail = str(data.get("detail") or "producer reported scanner-error")
        # Producer text reaches a ``::error::`` workflow command; control characters
        # (notably newlines) would let it inject further commands.
        return "scanner-error", "".join(c if c.isprintable() else " " for c in detail)[:200]
    if status != "ok":
        return "invalid-evidence", "status is not a recognized value"
    completeness_field, completed_value = (
        ("scan_status", "complete") if kind == "jscpd"
        else ("analysis_completeness", "complete-scoped-input")
    )
    # All success reports must declare completion; old missing evidence stays red.
    if data.get(completeness_field) != completed_value:
        return "invalid-evidence", f"{completeness_field} does not indicate completed analysis"
    profile = data.get("profile")
    if not isinstance(profile, str) or profile not in _PROFILES[kind]:
        return "invalid-evidence", "scan profile is missing or unsupported"
    count = data.get("candidate_count")
    if type(count) is not int or not 0 <= count <= MAX_CANDIDATE_COUNT:
        return "invalid-evidence", "candidate_count is invalid or exceeds the count cap"
    if not _candidates_consistent(kind, data, count):
        return "invalid-evidence", "candidates payload is missing or inconsistent with candidate_count"
    population = data.get("scanned_files" if kind == "jscpd" else "parsed_files")
    if count == 0 and (type(population) is not int or population <= 0):
        return "invalid-evidence", "zero findings require a nonempty scanned scope"
    extra = [field for field in _SEPARATE_MATCHES if kind == "jscpd" and field in data]
    if extra:
        mode, label = _SEPARATE_MATCHES[extra[0]]
        matches = data[extra[0]]
        duplicates = data.get("duplicate_clone_count")
        native = data.get("native_candidate_count")
        if (len(extra) != 1 or data.get("mode") != mode
            or type(matches) is not int or not 0 < matches <= MAX_CANDIDATE_COUNT
            or type(duplicates) is not int or duplicates < 0
            or type(native) is not int or native != count + matches + duplicates):
            return "invalid-evidence", f"{label} counts do not reconcile with the native report"
        return "ok", f"{count} line candidate(s), {matches} {label} match(es)"
    return ("ok-zero-findings" if count == 0 else "ok"), f"{count} advisory candidate(s)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", required=True)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args(argv)
    state, detail = classify(args.kind, args.file, args.sha)
    print(json.dumps({"kind": args.kind, "state": state, "detail": detail, "head_sha": args.sha}, sort_keys=True))
    if state in PASSING:
        return 0
    # Escape at the output boundary only: the JSON above keeps the readable
    # detail, while the workflow command can never carry a decoded newline,
    # carriage return, or percent-escape injection from producer text.
    safe_detail = escape_workflow_command_value(detail)
    safe_kind = escape_workflow_command_value(args.kind)
    print(f"::error::{safe_kind} advisory evidence is {state}: {safe_detail}. Advisory only; no merge authority is changed.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
