from __future__ import annotations

import copy

from instructional_workflow_contracts.common import ValidationStatus
from instructional_workflow_contracts.live_operation_subject import (
    CONTRACT_ID,
    SUBJECT_ID_PREFIX,
    validate_live_operation_subject,
)
from instructional_workflow_contracts.material_requirement import (
    material_requirement_source_fingerprint,
    validate_material_requirement,
)

from tests.fixtures.instructional_workflow_contracts import material_requirement_with_local_handoff


def _requirement() -> dict[str, object]:
    value = material_requirement_with_local_handoff()
    value["identity"]["created_at"] = "2026-09-06T00:00:00Z"  # type: ignore[index]
    value["instructional"].update(purpose="Guided practice", required_sections=["directions"])  # type: ignore[attr-defined]
    value["requirements"].update(  # type: ignore[attr-defined]
        accessibility_requirements=["plain-language"],
        content_requirements=["cite-sources"],
        classroom_use_requirements=["teacher-review"],
    )
    value["requirements"]["vocabulary_references"][0]["stable_id"] = "vocab-1"  # type: ignore[index]
    value["assets"] = []
    value["destination"]["exact_reference"] = "folder-evidence"  # type: ignore[index]
    value["provenance"]["citation_expectations"] = "Cite sources"  # type: ignore[index]
    value["identity"]["source_fingerprint"] = material_requirement_source_fingerprint(value)  # type: ignore[index]
    return value


def _subject() -> dict[str, object]:
    requirement = _requirement()
    validated = validate_material_requirement(requirement)
    assert validated.record is not None
    return {
        "contract_version": CONTRACT_ID,
        "source": {"stable_id": "lesson-content-1", "revision": 3, "content_fingerprint": "1" * 64},
        "material_requirement": {"contract_version": validated.record.contract_version, "requirement_id": validated.record.record_id, "record_revision": validated.record.record_revision, "record_fingerprint": validated.record.fingerprint, "record": requirement},
        "workspace": {"slides_template_id": "slides-template-1", "docs_template_id": "docs-template-1", "target_folder_id": "drive-folder-1"},
        "operation": {"idempotency_key": "materials-op-1", "slides_name": "Lesson Slides", "docs_name": "Lesson Worksheet", "operation_shape_fingerprint": "2" * 64},
        "gate_evidence_ids": ["gate-production-1", "gate-source-1"],
        "visual_reuse_evidence_ids": [],
        "authority": {"approval_authorized": False, "execution_authorized": False, "external_write_authorized": False, "production_authorized": False, "publication_authorized": False, "side_effects_performed": False},
    }


def _id(value: dict[str, object]) -> str:
    result = validate_live_operation_subject(value)
    assert result.status is ValidationStatus.VALID and result.record is not None
    assert result.record.record_id.startswith(SUBJECT_ID_PREFIX)
    return result.record.record_id


def test_subject_is_deterministic_canonical_and_authority_false() -> None:
    value = _subject()
    reversed_gates = copy.deepcopy(value)
    reversed_gates["gate_evidence_ids"] = list(reversed(reversed_gates["gate_evidence_ids"]))  # type: ignore[arg-type]
    first = validate_live_operation_subject(value)
    second = validate_live_operation_subject(reversed_gates)
    assert first.status is ValidationStatus.VALID
    assert first.record is not None and second.record is not None
    assert first.record.record_id == second.record.record_id
    assert first.record.authority.execution_authorized is False
    assert first.record.to_dict()["authority"] == value["authority"]


def test_every_live_semantic_binding_changes_subject_identity() -> None:
    base = _subject()
    base_id = _id(base)
    mutations = [
        (("source", "stable_id"), "lesson-content-2"),
        (("source", "revision"), 4),
        (("source", "content_fingerprint"), "3" * 64),
        (("workspace", "slides_template_id"), "slides-template-2"),
        (("workspace", "docs_template_id"), "docs-template-2"),
        (("workspace", "target_folder_id"), "drive-folder-2"),
        (("operation", "idempotency_key"), "materials-op-2"),
        (("operation", "slides_name"), "Changed Slides"),
        (("operation", "docs_name"), "Changed Worksheet"),
        (("operation", "operation_shape_fingerprint"), "4" * 64),
    ]
    for path, replacement in mutations:
        changed = copy.deepcopy(base)
        changed[path[0]][path[1]] = replacement  # type: ignore[index]
        assert _id(changed) != base_id
    changed_gate = copy.deepcopy(base)
    changed_gate["gate_evidence_ids"] = ["gate-production-2", "gate-source-1"]
    assert _id(changed_gate) != base_id


def test_material_requirement_binding_mismatch_fails_closed() -> None:
    value = _subject()
    value["material_requirement"]["record_fingerprint"] = "f" * 64  # type: ignore[index]
    result = validate_live_operation_subject(value)
    assert result.status is ValidationStatus.INVALID
    assert "material-incompatible-fingerprint" in result.reason_codes


def test_unknown_and_invocation_audit_fields_are_rejected() -> None:
    for field in ("run_id", "attempt", "correlation_id", "executor", "credential_id", "provider_response_id", "produced_file_id"):
        value = _subject()
        value[field] = "not-approval-semantic"
        result = validate_live_operation_subject(value)
        assert result.status is ValidationStatus.INVALID
        assert "handoff-unknown-field" in result.reason_codes


def test_duplicate_evidence_and_authority_escalation_fail_closed() -> None:
    duplicate = _subject()
    duplicate["gate_evidence_ids"] = ["gate-source-1", "gate-source-1"]
    assert validate_live_operation_subject(duplicate).status is ValidationStatus.INVALID
    authority = _subject()
    authority["authority"]["approval_authorized"] = True  # type: ignore[index]
    result = validate_live_operation_subject(authority)
    assert result.status is ValidationStatus.INVALID
    assert "authority-invalid" in result.reason_codes


def test_visual_reuse_identity_is_semantic_when_supplied() -> None:
    base = _subject()
    first = copy.deepcopy(base)
    first["visual_reuse_evidence_ids"] = ["visual-plan-1"]
    second = copy.deepcopy(base)
    second["visual_reuse_evidence_ids"] = ["visual-plan-2"]
    assert _id(first) != _id(second)


def test_typed_approval_reference_binds_the_canonical_subject():
    from scripts.agent_os_issue_acceptance.typed_subject_approval import (
        INSTRUCTIONAL_LIVE_SUBJECT_KIND,
        validate_typed_subject_reference,
    )

    value = _subject()
    reference = validate_typed_subject_reference(value)
    assert reference.subject_kind == INSTRUCTIONAL_LIVE_SUBJECT_KIND
    assert reference.subject_schema_version == value["contract_version"]
    assert reference.subject_id == _id(value)


def test_typed_approval_reference_rejects_claimed_kind_id_and_old_version():
    import pytest
    from scripts.agent_os_issue_acceptance.typed_subject_approval import (
        validate_typed_subject_reference,
    )

    for key, claim in (
        ("subject_id", SUBJECT_ID_PREFIX + "f" * 64),
        ("subject_kind", "different-kind"),
        ("contract_version", "instructional-materials-live-operation-subject-v0"),
    ):
        with pytest.raises(ValueError, match="typed approval subject is invalid"):
            validate_typed_subject_reference({**_subject(), key: claim})


def test_malformed_dependency_failures_return_invalid_and_suppress_raw_details(monkeypatch):
    from instructional_workflow_contracts import live_operation_subject as module

    original = _subject()
    for failure in (KeyError, AttributeError, RecursionError):
        def fail(_value):
            raise failure("raw synthetic detail")

        monkeypatch.setattr(module, "validate_material_requirement", fail)
        result = module.validate_live_operation_subject(original)
        assert result.status == ValidationStatus.INVALID
        assert result.reason_codes == ("handoff-invalid",)
        assert "raw synthetic detail" not in str(result.details)


def test_oversized_raw_mapping_refuses_before_collecting_top_level_keys():
    from instructional_workflow_contracts.common import MAX_JSON_ITEMS

    result = validate_live_operation_subject({str(key): True for key in range(MAX_JSON_ITEMS + 1)})
    assert result.status == ValidationStatus.INVALID
    assert result.reason_codes == ("handoff-oversized",)
