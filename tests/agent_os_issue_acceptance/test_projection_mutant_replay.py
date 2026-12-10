"""Behavioral mutation replay for PR #4260 projection serialization.

These are isolated, in-process faults in production functions. They re-run
the existing independent regression assertions against the four wire mutants
reported as survivors at PR #4260 comment 7500872601. A mutant is KILLED
when the regression assertion fails, while the unmodified regression is
already executed separately in the normal focused suite.

This is not a claim that an entire source-level mutation corpus has run.
No production file, environment, credential, or external service is changed.
"""

from __future__ import annotations

import json

import pytest

from scripts.agent_os_issue_acceptance import approved_execution_projection as projection
from tests.agent_os_issue_acceptance import test_approved_execution_projection as oracles


@pytest.mark.parametrize(
    ("mutant", "oracle"),
    (
        ("duplicate-allowed-files", "test_projection_wire_allowed_files_keeps_exact_array"),
        ("duplicate-supplied-node-ids", "test_projection_wire_supplied_node_ids_keeps_exact_array"),
        ("reverse-required-tests", "test_projection_wire_required_tests_preserves_multiple_command_order"),
        ("spaced-json", "test_projection_wire_has_independent_canonical_bytes_and_content_id"),
    ),
)
def test_prior_serialization_survivor_is_killed(monkeypatch, mutant, oracle):
    """Each mutant must fail the existing unmodified-code oracle assertion."""
    test_oracle = getattr(oracles, oracle)
    if mutant == "spaced-json":
        def broken_canonical_bytes(payload):
            return json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(", ", ": ")
            ).encode("utf-8")

        monkeypatch.setattr(projection, "_canonical_transport_bytes", broken_canonical_bytes)
    else:
        original_payload = projection._projection_payload

        def broken_projection_payload(record):
            payload = original_payload(record)
            if mutant == "duplicate-allowed-files":
                payload["allowed_files"].extend(payload["allowed_files"][:1])
            elif mutant == "duplicate-supplied-node-ids":
                payload["supplied_node_ids"].extend(payload["supplied_node_ids"][:1])
            elif mutant == "reverse-required-tests":
                payload["required_tests"].reverse()
            else:
                raise AssertionError(f"unknown mutation: {mutant}")
            return payload

        monkeypatch.setattr(projection, "_projection_payload", broken_projection_payload)

    # A baseline oracle passing here would mean the mutant survived.
    with pytest.raises(AssertionError):
        test_oracle()
