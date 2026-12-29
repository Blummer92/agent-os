"""Exact, side-effect-free repository and issue identity validation.

Shared by the execution-interface admission and preflight projections.

Identity here means *which* repository/issue a request names. It is not
host custody (who holds an approved execution, lease, or receipt — the
#3939 host-ingress vocabulary) and confers no custody, routing, or
execution authority.
"""
from __future__ import annotations

import re

_REPOSITORY_RE = re.compile(r"[A-Za-z0-9_.-]{1,39}/[A-Za-z0-9_.-]{1,100}", re.ASCII)


def is_repository_name(value: object) -> bool:
    if type(value) is not str or _REPOSITORY_RE.fullmatch(value) is None:
        return False
    owner, name = value.split("/", 1)
    # A standalone dot segment changes URL paths, even with no extra slash.
    return owner not in {".", ".."} and name not in {".", ".."}


def validate_repository_issue(repository: object, issue_number: object) -> None:
    if not is_repository_name(repository):
        raise ValueError("repository must use bounded owner/name syntax")
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("issue_number must be a positive built-in integer")
