"""Regression tests for mutation lane C+D+E survivors (family C: transport
and serialization), PR #4260.

Each test FAILS on its named mutant (MCDE-xxx) and PASSES on the unmodified
head. Production code is imported from the repository root.
"""
from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import fields as dc_fields
from pathlib import Path

import pytest

WT = Path(__file__).resolve().parents[2]
if str(WT) not in sys.path:
    sys.path.insert(0, str(WT))
if str(WT / "08_Tooling/workflow-scheduler/src") not in sys.path:
    sys.path.insert(0, str(WT / "08_Tooling/workflow-scheduler/src"))

import tests.agent_os_issue_acceptance.test_shared_binding_validation as shared  # noqa: E402
from scripts.agent_os_issue_acceptance import approved_execution_projection as proj_mod  # noqa: E402
from scripts.agent_os_issue_acceptance.approval_records import (  # noqa: E402
    _decode_transport_payload,
    _digest,
    reconstruct_approval_binding,
    serialize_approval_binding,
)
from scripts.agent_os_issue_acceptance.approved_execution_projection import (  # noqa: E402
    reconstruct_approved_execution_projection,
    reconstruct_approved_execution_projection_result,
    serialize_approved_execution_projection,
    serialize_approved_execution_projection_result,
)


def _binding(**over):
    return shared._build("binding", **over)


def _projection(**over):
    return shared._build("projection", **over)


def _proj_payload(**over):
    return json.loads(serialize_approved_execution_projection(_projection(**over)))


def _binding_payload(**over):
    return json.loads(serialize_approval_binding(_binding(**over)))


def test_mcde003_unicode_serializes_as_raw_utf8():
    raw = serialize_approved_execution_projection(_projection(allowed_files=("café.py",)))
    assert "café".encode("utf-8") in raw
    assert b"\\u00e9" not in raw


def test_mcde004_invalid_utf8_bytes_rejected():
    with pytest.raises(ValueError, match="must be UTF-8 JSON"):
        _decode_transport_payload(b'{"a": "caf\xff"}', "x")


def test_mcde005_top_level_json_list_rejected():
    with pytest.raises(ValueError, match="must contain a JSON object"):
        _decode_transport_payload(b'["schema_version"]', "x")


def test_mcde008_tuple_is_not_a_json_array():
    d = _binding_payload()
    d["supplied_node_ids"] = tuple(d["supplied_node_ids"])
    with pytest.raises(ValueError, match="must be a JSON array"):
        reconstruct_approval_binding(d)


def test_mcde009_non_string_cohort_reason_code_rejected():
    d = _binding_payload()
    d["cohort_summaries"] = [{"node_ids": ["issue-563"],
                              "classification": "parallel-candidate",
                              "reason_codes": [1]}]
    with pytest.raises(ValueError, match="must contain only strings"):
        reconstruct_approval_binding(d)


def test_mcde013_empty_cohort_classification_rejected():
    d = _binding_payload()
    d["cohort_summaries"] = [{"node_ids": ["issue-563"], "classification": "",
                              "reason_codes": ["covered-no-deterministic-conflict"]}]
    with pytest.raises(ValueError, match="cohort classification must be a non-empty string"):
        reconstruct_approval_binding(d)


def test_mcde014_extra_empty_cohort_rejected():
    d = _proj_payload()
    d["projection_id"] = ""  # isolate the cohort check from the id check
    d["cohort_summaries"] = list(d["cohort_summaries"]) + [
        {"node_ids": [], "classification": "parallel-candidate",
         "reason_codes": ["covered-no-deterministic-conflict"]}]
    with pytest.raises(ValueError, match="cohort node_ids must contain non-empty strings"):
        reconstruct_approved_execution_projection(d)


def test_mcde015_projection_payload_key_set_guard_fires():
    # Also killed by the workstream-C adversarial oracle
    # (test_projection_payload_key_set_guard_fires_on_missing_field);
    # the repo suite does not cover this guard.
    projection = _projection()
    orig_fields = proj_mod.fields
    try:
        proj_mod.fields = lambda t: tuple(f for f in dc_fields(t) if f.name != "repository")
        with pytest.raises(ValueError, match="unexpected fields"):
            proj_mod._projection_payload(projection)
    finally:
        proj_mod.fields = orig_fields


def test_mcde021_result_serialization_ends_with_newline():
    import tests.agent_os_issue_acceptance.test_approved_execution_projection as pt
    raw = serialize_approved_execution_projection_result(pt._build())
    assert raw.endswith(b"\n")


def test_mcde022_digest_is_key_order_independent():
    assert _digest({"b": 1, "a": 2}) == _digest({"a": 2, "b": 1})


def test_mcde023_digest_uses_compact_separators():
    assert _digest({"a": 1}) == hashlib.sha256(b'{"a":1}').hexdigest()


def test_mcde028_binding_cohort_tuple_is_not_a_json_array():
    d = _binding_payload()
    d["cohort_summaries"] = tuple(d["cohort_summaries"])
    with pytest.raises(ValueError, match="must be a JSON array"):
        reconstruct_approval_binding(d)


def test_mcde029_projection_cohort_tuple_is_not_a_json_array():
    d = _proj_payload()
    d["cohort_summaries"] = tuple(d["cohort_summaries"])
    with pytest.raises(ValueError, match="must be a JSON array"):
        reconstruct_approved_execution_projection(d)


def test_mcde032_serialize_binding_reverifies_forged_binding():
    binding = _binding()
    object.__setattr__(binding, "handoff_digest", "not-a-digest")
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        serialize_approval_binding(binding)


def test_mcde035_non_object_json_raises_value_error():
    with pytest.raises(ValueError, match="must contain a JSON object"):
        _decode_transport_payload(b"[1, 2]", "x")


def test_mcde036_empty_detail_string_accepted():
    import tests.agent_os_issue_acceptance.test_approved_execution_projection as pt
    from scripts.agent_os_issue_acceptance.approval_records import (
        reconstruct_approval_applicability_result,
        serialize_approval_applicability_result,
    )
    _, applicability = pt._approved()[0], pt._approved()[1]
    d = json.loads(serialize_approval_applicability_result(applicability))
    d["details"] = [""]
    reconstruct_approval_applicability_result(d)  # must be accepted on original


def test_mcde106_unicode_survives_canonical_encoding():
    raw = serialize_approved_execution_projection(_projection(allowed_files=("café.py",)))
    assert "café".encode("utf-8") in raw
    assert b"?" not in raw
