"""Exact, side-effect-free repository and issue identity validation.

Shared by the execution-interface admission and preflight projections.

Identity here means *which* repository/issue a request names. It is not
host custody (who holds an approved execution, lease, or receipt — the
#3939 host-ingress vocabulary) and confers no custody, routing, or
execution authority.
"""
from __future__ import annotations

import re

_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", re.ASCII)


def is_repository_name(value: object) -> bool:
    return type(value) is str and _REPOSITORY_RE.fullmatch(value) is not None


def validate_repository_issue(repository: object, issue_number: object) -> None:
    if not is_repository_name(repository):
        raise ValueError("repository must be non-empty owner/name text")
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("issue_number must be a positive built-in integer")
