"""Exact approval-binding reason projection regression tests."""
from scripts.agent_os_issue_acceptance import approval_records as module


def test_each_binding_field_maps_to_its_ratified_failure_reason():
    mapping = {
        "handoff_digest": "handoff.changed",
        "graph_digest": "graph.changed",
        "planning_result_digest": "graph.changed",
        "allowed_files": "contract.allowlist-changed",
        "required_tests": "contract.required-tests-changed",
        "forbidden_paths": "contract.scope-changed",
        "implementation_contract_fingerprint": "contract.scope-changed",
        "repository": "source.revision-changed",
        "base_branch": "source.revision-changed",
        "evaluated_repository_sha": "source.revision-changed",
        "source_snapshot_fingerprint": "source.revision-changed",
        "proposal_version": "version.unsupported",
    }
    for field, reason in mapping.items():
        assert module._binding_reasons([field]) == (reason,)
    assert module._binding_reasons([]) == ()
    assert module._binding_reasons(["unexpected"]) == ("candidate.changed",)
    assert module._binding_reasons(["graph_digest", "planning_result_digest"]) == ("graph.changed",)
    assert module._binding_reasons(["unexpected", "required_tests", "allowed_files"]) == tuple(sorted([
        "candidate.changed", "contract.required-tests-changed", "contract.allowlist-changed"
    ]))
