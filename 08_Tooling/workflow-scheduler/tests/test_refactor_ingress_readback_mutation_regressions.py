"""Exact-readback tests for the workflow Scheduler ingress transport bridge.

Use synthetic payloads only; this module must remain a read-only evidence
loader with no execution, writer, Scheduler or authorization capability.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from workflow_scheduler.governance.github_issue_comment_ingress import (
    IssueCommentIngressResult,
    ingress_result_from_file,
)


def payload():
    return {
        "schema_version": "1",
        "status": "accepted",
        "reason": "accepted-envelope",
        "repository": "Blummer92/agent-os",
        "issue_number": 2024,
        "comment_id": 9001,
        "actor": "Blummer92",
        "handoff_id_or_none": "executor-handoff:" + "a" * 64,
        "logical_trigger_id_or_none": "issue-comment-trigger:" + "b" * 64,
        "run_attempt": 2,
        "dev_validation_branch_or_none": "agent/test-only",
        "dev_validation_sha_or_none": "c" * 40,
        "dev_validation_id_or_none": "synthetic-validation",
        "source_capsule_id_or_none": "pre-publication-evidence:" + "d" * 64,
        "first_run_candidate_sha_or_none": "e" * 40,
        "notion_read_request_id_or_none": "synthetic-notion-read",
        "diagnostic_id_or_none": "test-diagnostic",
        "diagnostic_request_id_or_none": "synthetic-request",
        "ruleset_prestate_sha256_or_none": "f" * 64,
    }


def test_all_supported_transport_fields_roundtrip_without_authority(tmp_path):
    values = payload()
    stored = tmp_path / "ingress.json"
    stored.write_text(json.dumps(values), encoding="utf-8")
    loaded = ingress_result_from_file(stored)
    assert type(loaded) is IssueCommentIngressResult
    for field, value in values.items():
        assert getattr(loaded, field) == value, field
    assert loaded.execution_authorized is False
    assert loaded.scheduler_invoked is False
    assert loaded.side_effects_performed is False


def test_explicit_utf8_file_read_is_preserved(tmp_path, monkeypatch):
    stored = tmp_path / "ingress.json"
    stored.write_text(json.dumps(payload()), encoding="utf-8")
    original = Path.read_text
    calls = []

    def observe(path, *args, **kwargs):
        calls.append((args, kwargs))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", observe)
    ingress_result_from_file(stored)
    assert calls == [((), {"encoding": "utf-8"})]


@pytest.mark.parametrize("bad", [[], "not-object", 0, None, False])
def test_non_object_json_never_yields_an_ingress_record(tmp_path, bad):
    stored = tmp_path / "not-object.json"
    stored.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        ingress_result_from_file(stored)
    assert str(error.value) == "transport evidence must be an object"


def test_broken_json_cannot_be_treated_as_transport_evidence(tmp_path):
    stored = tmp_path / "broken.json"
    stored.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        ingress_result_from_file(stored)


def test_empty_object_returns_only_non_authorizing_shape(tmp_path):
    stored = tmp_path / "empty.json"
    stored.write_text("{}", encoding="utf-8")
    # The existing readback only projects fields and does NOT validate
    # required identity. Do not misrepresent it as an authenticated receipt.
    loaded = ingress_result_from_file(stored)
    assert loaded.schema_version is None
    assert loaded.status is None
    assert loaded.execution_authorized is False
    assert loaded.scheduler_invoked is False
    assert loaded.side_effects_performed is False
