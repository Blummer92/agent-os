"""Bounded independent-QA repair findings, shared by repair and learning.

Dependency-free on purpose: the learning intake must run in the packaged
layout, where ``qa_repair_evidence`` (which reaches unshipped ``scripts.*``
packages) cannot be imported. Both consumers use these exact bounds.
"""
from __future__ import annotations

from copy import deepcopy
import re

_IDENTITY = re.compile(r"[A-Za-z0-9_.:/\[\],=+@ ()-]{1,160}\Z", re.ASCII)


def summarize_qa_findings(findings: object) -> str | None:
    """Atomic all-or-none batch; never truncate away or forward unknown findings."""
    if type(findings) is not list or not 0 < len(findings) <= 12:
        return None
    rows = []
    for row in findings:
        if (type(row) is not dict or set(row) != {"kind", "suite", "test_id"}
                or row["kind"] not in ("failed-test", "missing-test")
                or any(type(row[k]) is not str or _IDENTITY.fullmatch(row[k]) is None
                       for k in ("suite", "test_id"))):
            return None
        rows.append(f"{row['kind']} {row['suite']} {row['test_id']}")
    if len(set(rows)) != len(rows):
        return None
    summary = "; ".join(sorted(rows))
    return summary if len(summary) <= 480 else None


def bounded_repair_findings(findings: object) -> list[dict[str, str]] | None:
    """The signed fail's actionable batch, or None; never truncated or widened."""
    if summarize_qa_findings(findings) is None:
        return None
    return deepcopy(findings)
