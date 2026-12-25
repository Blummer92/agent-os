"""#3386 — semantic visual-role fulfillment regression tests.

The 2026-10-07 "Fix This Photo" reproduction: a Photography worksheet
requesting weak photographic composition examples was delivered with four
embedded images that were schematic line illustrations, not photographs.
An image-count or placement-only check passes on that artifact; the
semantic role-fulfillment check must not.

Required-behavior matrix (from the issue):

- photographic-example role + schematic/diagram image -> not complete
- photographic-example role + verified photographic asset -> eligible
- diagram/illustration role + schematic image -> may pass when valid
- four image objects present but all role-mismatched -> cannot pass by
  count alone
- direct DOCX route preserves required visual-role evidence into
  terminal QA

Vocabulary note: the governed representation-class vocabulary is
``REPRESENTATION_CLASSES`` from
``instructional_workflow_contracts.visual_asset_compatibility``. The
issue's "schematic" maps to the governed ``diagram`` class (a schematic
line illustration).
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

import pytest

from instructional_materials_coach.artifact_content_qa import (
    QA_STATE_PLACEMENT_UNVERIFIED,
    QA_STATE_VERIFIED,
    QA_STATE_VISUAL_MISMATCH,
    QA_STATE_VISUAL_ROLE_MISMATCH,
    ArtifactObservation,
    DocsContentBlock,
    TerminalQAExpectations,
    VisualExpectation,
    evaluate_artifact_qa,
)
from instructional_materials_coach.image_provenance import ImageProvenance
from instructional_materials_coach.connected_visual_placement import (
    PlacementExecutionError,
    VisualPlacementBinding,
    plan_visual_placement_bindings,
)
from instructional_materials_coach.placement_receipts import (
    BATCH_PROOF_CONTRACT,
    batch_proof_fingerprint,
    build_placement_record,
    load_placement_records,
)
from instructional_materials_coach.visual_role_fulfillment import (
    UNCONSTRAINED_REPRESENTATION_CLASS,
    VisualRoleFulfillmentError,
    check_visual_role_fulfillment,
    observed_representation_class_from_compatibility,
    validate_representation_class,
)

KEY = "k" * 64
IDENTITY = {"sha256": "abc123"}

ROLE = "weak-photographic-composition-example"
DIAGRAM_ROLE = "weak-composition-diagram"

FOUR_SLOTS = ("angle", "distance", "framing", "composition")


# ---------------------------------------------------------------------------
# Unit: the pure fulfillment check
# ---------------------------------------------------------------------------

def test_photographic_required_diagram_observed_is_mismatch():
    result = check_visual_role_fulfillment(
        role_id=ROLE, slot_id="0",
        required_representation_class="photography",
        observed_representation_class="diagram",
    )
    assert result.status == "mismatch"
    message = result.message()
    assert "photography" in message and "diagram" in message
    assert ROLE in message


def test_photographic_required_photography_observed_fulfills():
    result = check_visual_role_fulfillment(
        role_id=ROLE, slot_id="0",
        required_representation_class="photography",
        observed_representation_class="photography",
    )
    assert result.status == "fulfilled"


def test_diagram_role_with_diagram_observed_may_pass():
    result = check_visual_role_fulfillment(
        role_id=DIAGRAM_ROLE, slot_id="0",
        required_representation_class="diagram",
        observed_representation_class="diagram",
    )
    assert result.status == "fulfilled"


def test_unconstrained_required_never_invents_a_constraint():
    # A plan that declared no kind constraint keeps its existing behavior:
    # any governed observed kind passes.
    for observed in ("diagram", "photography", "illustration", None):
        result = check_visual_role_fulfillment(
            role_id=ROLE, slot_id="0",
            required_representation_class=None,
            observed_representation_class=observed,
        )
        assert result.status == "fulfilled", observed
    assert UNCONSTRAINED_REPRESENTATION_CLASS == "unspecified"


def test_declared_kind_without_observed_evidence_is_unverifiable():
    # v1 evidence carries no representation class: the kind cannot be
    # proven. This is an explicit blocked state, never a pass.
    result = check_visual_role_fulfillment(
        role_id=ROLE, slot_id="0",
        required_representation_class="photography",
        observed_representation_class=None,
    )
    assert result.status == "unverifiable"
    assert "manual review" in result.message()


def test_invalid_kind_values_fail_closed():
    with pytest.raises(VisualRoleFulfillmentError):
        validate_representation_class("photo")
    with pytest.raises(VisualRoleFulfillmentError):
        check_visual_role_fulfillment(
            role_id=ROLE, slot_id="0",
            required_representation_class="photograph",  # not governed
            observed_representation_class="diagram",
        )
    with pytest.raises(VisualRoleFulfillmentError):
        check_visual_role_fulfillment(
            role_id=ROLE, slot_id="0",
            required_representation_class="photography",
            observed_representation_class="schematic",  # not governed
        )


def test_observed_kind_reads_from_governed_compatibility_evidence():
    evidence = {"cohesion_profile": {"representation_class": "diagram"}}
    assert observed_representation_class_from_compatibility(evidence) == "diagram"
    assert observed_representation_class_from_compatibility(None) is None
    assert observed_representation_class_from_compatibility({}) is None  # v1 shape
    with pytest.raises(VisualRoleFulfillmentError):
        observed_representation_class_from_compatibility(
            {"cohesion_profile": {"representation_class": "photo"}}
        )


# ---------------------------------------------------------------------------
# Binding fixtures: bindings -> terminal-QA expectations -> QA verdict
# ---------------------------------------------------------------------------

def _binding(role_id: str, slot_id: str, asset_id: str, *,
             expected: str = "photography",
             observed: str | None = "diagram") -> VisualPlacementBinding:
    return VisualPlacementBinding(
        role_id=role_id, asset_id=asset_id, drive_file_id="drive-1",
        content_identity=dict(IDENTITY), source_plan_id="plan-1",
        required=True, slot_id=slot_id,
        expected_representation_class=expected,
        observed_representation_class=observed,
        image_provenance=ImageProvenance("ai-generated"),
    )


def _record(role_id: str, slot_id: str, asset_id: str, observed: str | None,
            *, revision: str = "r1", inserted: str | None = None) -> dict[str, Any]:
    return build_placement_record(
        receipt={
            "asset_id": asset_id, "drive_file_id": "drive-1", "role_id": role_id,
            "artifact_type": "docs", "artifact_id": "doc-1",
            "artifact_revision_id": "r0", "marker": None, "container_id": "body",
            "inserted_element_id": inserted or f"img-{slot_id}", "state": "verified",
        },
        content_identity=dict(IDENTITY),
        slot_id=slot_id, source_plan_id="plan-1", required=True,
        eligibility_evidence=None, transport_name="test",
        post_insertion_revision=revision,
        observed_representation_class=observed,
        image_provenance={"origin_kind": "ai-generated"},
    )


def _observation(*, revision: str = "r1", images: tuple[str, ...] = ("img-0",),
                 text: str = "Fix This Photo worksheet") -> ArtifactObservation:
    # Give the semantic-role tests a real synthetic provenance disclosure,
    # so a semantic role mismatch is not masked by missing provenance. The
    # explicit missing-provenance refusal is covered by the #3389 suite.
    blocks = []
    for i, image_id in enumerate(images):
        blocks.append(DocsContentBlock(
            container=("body",), index=2 * i, text="", image_ids=(image_id,),
        ))
        blocks.append(DocsContentBlock(
            container=("body",), index=2 * i + 1,
            text="AI-generated image", image_ids=(),
        ))
    return ArtifactObservation(
        artifact_type="docs", artifact_id="doc-1", revision_id=revision,
        full_text=text + ("\n" + "AI-generated image" * len(images) if images else ""),
        token_hits=(), image_element_ids=images, docs_blocks=tuple(blocks),
    )


def _evaluate(bindings: tuple[VisualPlacementBinding, ...],
              records: tuple[dict[str, Any], ...],
              observation: ArtifactObservation,
              batch_proofs: tuple[dict[str, Any], ...] = ()):
    expectations = TerminalQAExpectations.build_from_requests(
        idempotency_key=KEY, visual_placements=bindings,
    )
    return evaluate_artifact_qa(
        artifact_type="docs", artifact_id="doc-1", expectations=expectations,
        observation=observation, placement_records=records, idempotency_key=KEY,
        batch_proofs=batch_proofs,
    )


def _batch_proof(records: tuple[dict[str, Any], ...]) -> dict[str, Any]:
    """Hand-attested reconciled batch proof for a multi-receipt batch.

    Current main (#3258/#3659) requires a reconciled batch proof before a
    multi-receipt batch can be admitted; the proof is attested here (not
    synthesized by placement) and its fingerprint is recomputed by the
    verifier, so tampering is still caught. Pattern follows
    tests/test_3566_worksheet_quality_regression.py on main.
    """
    members = [
        {
            "role_id": r["role_id"],
            "slot_id": r["slot_id"],
            "artifact_type": "docs",
            "artifact_id": "doc-1",
            "asset_id": r.get("asset_id"),
            "drive_file_id": r.get("drive_file_id"),
            "content_identity": dict(r["content_identity"]),
            "inserted_element_id": r["inserted_element_id"],
            "post_insertion_revision_id": r["post_insertion_revision_id"],
            "member_source": "recovered",
        }
        for r in records
    ]
    proof = {
        "proof_contract": BATCH_PROOF_CONTRACT,
        "idempotency_key": KEY,
        "artifact_type": "docs",
        "artifact_id": "doc-1",
        "initial_revision_id": "r1",
        "final_revision_id": "r1",
        "ordered_members": members,
        "insertion_continuity": [],
        "reconciled_at": "2026-10-20T00:00:00+00:00",
    }
    proof["proof_fingerprint"] = batch_proof_fingerprint(proof)
    return proof


def _codes(report) -> list[str]:
    return [finding.code for finding in report.findings]


def test_photographic_required_diagram_placed_fails_with_explicit_finding():
    """Issue required test 1: photographic-example role + diagram image ->
    not complete, with an explicit finding naming required and observed."""
    binding = _binding(ROLE, "0", "asset-1", expected="photography", observed="diagram")
    record = _record(ROLE, "0", "asset-1", "diagram")
    report = _evaluate((binding,), (record,), _observation())
    assert report.state == QA_STATE_VISUAL_ROLE_MISMATCH
    assert "qa-visual-role-kind-mismatch" in _codes(report)
    finding = next(f for f in report.findings if f.code == "qa-visual-role-kind-mismatch")
    assert finding.severity == "fail"
    assert finding.detail["required_representation_class"] == "photography"
    assert finding.detail["observed_representation_class"] == "diagram"
    assert "photography" in finding.message and "diagram" in finding.message


def test_photographic_required_photography_placed_is_eligible_to_complete():
    """Issue required test 2: photographic-example role + verified
    photographic asset -> eligible to complete."""
    binding = _binding(ROLE, "0", "asset-1", expected="photography", observed="photography")
    record = _record(ROLE, "0", "asset-1", "photography")
    report = _evaluate((binding,), (record,), _observation())
    assert report.state == QA_STATE_VERIFIED, [ (f.code, f.message) for f in report.findings ]


def test_diagram_role_with_diagram_placed_passes_when_otherwise_valid():
    """Issue required test 3: diagram/illustration role + schematic image ->
    may pass when otherwise valid."""
    binding = _binding(DIAGRAM_ROLE, "0", "asset-1", expected="diagram", observed="diagram")
    record = _record(DIAGRAM_ROLE, "0", "asset-1", "diagram")
    report = _evaluate((binding,), (record,), _observation())
    assert report.state == QA_STATE_VERIFIED


def test_four_role_mismatched_images_cannot_pass_by_count():
    """Issue required test 4 + the 2026-10-07 Fix This Photo regression
    fixture: four image objects are present, inserted, and verified-placed
    (count/placement checks pass), but every one is a diagram occupying a
    photographic-example role. The artifact cannot pass by count alone."""
    bindings = tuple(
        _binding(ROLE, slot, f"asset-{slot}", expected="photography", observed="diagram")
        for slot in FOUR_SLOTS
    )
    records = tuple(
        _record(ROLE, slot, f"asset-{slot}", "diagram")
        for slot in FOUR_SLOTS
    )
    images = tuple(f"img-{slot}" for slot in FOUR_SLOTS)
    report = _evaluate(
        bindings, records, _observation(images=images),
        batch_proofs=(_batch_proof(records),),
    )
    assert report.state == QA_STATE_VISUAL_ROLE_MISMATCH
    mismatches = [f for f in report.findings if f.code == "qa-visual-role-kind-mismatch"]
    assert len(mismatches) == 4
    assert {f.detail["slot_id"] for f in mismatches} == set(FOUR_SLOTS)


def test_unverifiable_kind_routes_to_manual_review_not_a_pass():
    """Declared photographic requirement but the placed asset carries no
    governed kind evidence (v1 evidence): terminal QA refuses a pass and
    routes the role to manual review with the role named."""
    binding = _binding(ROLE, "0", "asset-1", expected="photography", observed=None)
    record = _record(ROLE, "0", "asset-1", None)
    report = _evaluate((binding,), (record,), _observation())
    assert report.state != QA_STATE_VERIFIED
    assert "qa-visual-role-kind-unverifiable" in _codes(report)
    finding = next(f for f in report.findings if f.code == "qa-visual-role-kind-unverifiable")
    assert ROLE in finding.message


def test_unconstrained_role_keeps_existing_behavior():
    """Legacy bindings without a declared kind constraint pass as before."""
    binding = _binding(ROLE, "0", "asset-1",
                       expected=UNCONSTRAINED_REPRESENTATION_CLASS, observed="diagram")
    record = _record(ROLE, "0", "asset-1", "diagram")
    report = _evaluate((binding,), (record,), _observation())
    assert report.state == QA_STATE_VERIFIED


def test_direct_docx_route_preserves_required_kind_into_terminal_qa():
    """Issue required test 5: a direct-route binding carrying the required
    visual kind flows through build_from_requests into the expectations
    hash and into terminal QA evaluation."""
    binding = _binding(ROLE, "0", "asset-1", expected="photography", observed="diagram")
    plain = _binding(ROLE, "0", "asset-1",
                     expected=UNCONSTRAINED_REPRESENTATION_CLASS, observed="diagram")
    with_kind = TerminalQAExpectations.build_from_requests(
        idempotency_key=KEY, visual_placements=(binding,))
    without_kind = TerminalQAExpectations.build_from_requests(
        idempotency_key=KEY, visual_placements=(plain,))
    assert with_kind.visuals[0].expected_representation_class == "photography"
    # The required kind is part of the governed QA identity: changing it
    # changes the expectations hash.
    assert with_kind.expectations_hash() != without_kind.expectations_hash()
    record = _record(ROLE, "0", "asset-1", "diagram")
    report = evaluate_artifact_qa(
        artifact_type="docs", artifact_id="doc-1", expectations=with_kind,
        observation=_observation(), placement_records=(record,), idempotency_key=KEY,
    )
    assert report.state == QA_STATE_VISUAL_ROLE_MISMATCH


def test_invalid_expected_kind_on_binding_fails_closed():
    with pytest.raises(ValueError, match="invalid expected representation class"):
        TerminalQAExpectations.build_from_requests(
            idempotency_key=KEY,
            visual_placements=(_binding(ROLE, "0", "asset-1", expected="photo"),),
        )


# ---------------------------------------------------------------------------
# Plan -> binding -> receipt wiring
# ---------------------------------------------------------------------------

def _repo_fixture(name: str) -> dict[str, Any]:
    root = Path(__file__).parents[3]
    fixture = root / "tests" / "fixtures" / "instructional_workflow_contracts" / name
    return json.loads(fixture.read_text(encoding="utf-8"))


def test_real_governed_plan_binding_carries_observed_kind_and_no_invented_constraint():
    """The real reuse planner's assignments flow into bindings: the
    observed kind comes from the governed compatibility evidence, and no
    kind constraint is invented for plans that did not declare one."""
    from instructional_materials_coach.visual_reuse import plan_governed_visual_reuse
    plan = plan_governed_visual_reuse(
        _repo_fixture("valid_material_requirement_v2.json"),
        visual_candidates=[_repo_fixture("valid_visual_asset_compatibility_v2.json")],
        source_revision="visual-library-snapshot-v2",
        teacher_decisions=(),
    )
    assert plan.outcome == "visuals-ready"
    bindings = plan_visual_placement_bindings(plan)
    assert bindings
    for binding in bindings:
        assert binding.observed_representation_class == "illustration"
        assert binding.expected_representation_class == UNCONSTRAINED_REPRESENTATION_CLASS


def test_plan_binding_with_declared_required_kind_carries_it(tmp_path):
    """A plan assignment that explicitly declares required_representation_class
    (the governed field, validated against the governed vocabulary) carries
    it onto the binding; an invalid declaration fails closed."""
    from instructional_materials_coach.visual_reuse import plan_governed_visual_reuse
    plan = plan_governed_visual_reuse(
        _repo_fixture("valid_material_requirement_v2.json"),
        visual_candidates=[_repo_fixture("valid_visual_asset_compatibility_v2.json")],
        source_revision="visual-library-snapshot-v2",
        teacher_decisions=(),
    )
    payload = plan.cohesive_visual_plan_result.record.to_dict()
    payload["required_role_assignments"][0]["required_representation_class"] = "photography"

    class _FakeRecord:
        def __init__(self, payload): self._payload = payload
        def to_dict(self): return self._payload
    class _FakeResult:
        def __init__(self, payload): self._payload = payload
        @property
        def record(self): return _FakeRecord(self._payload)

    from instructional_materials_coach.visual_reuse import GovernedVisualReusePlan
    declared = GovernedVisualReusePlan(
        outcome=plan.outcome, final_production_blocked=False,
        selected_asset_ids=plan.selected_asset_ids,
        material_requirement_result=plan.material_requirement_result,
        visual_needs_result=plan.visual_needs_result,
        cohesive_visual_plan_result=_FakeResult(payload),
    )
    bindings = plan_visual_placement_bindings(declared)
    assert bindings[0].expected_representation_class == "photography"

    payload["required_role_assignments"][0]["required_representation_class"] = "photo"
    broken = GovernedVisualReusePlan(
        outcome=plan.outcome, final_production_blocked=False,
        selected_asset_ids=plan.selected_asset_ids,
        material_requirement_result=plan.material_requirement_result,
        visual_needs_result=plan.visual_needs_result,
        cohesive_visual_plan_result=_FakeResult(payload),
    )
    with pytest.raises(PlacementExecutionError, match="placement-visual-kind-evidence-invalid"):
        plan_visual_placement_bindings(broken)


def test_observed_kind_survives_receipt_store_round_trip(tmp_path):
    """The observed kind on the durable placement receipt is the evidence
    terminal QA evaluates -- never re-derived downstream."""
    record = _record(ROLE, "0", "asset-1", "diagram")
    from instructional_materials_coach.placement_receipts import append_placement_record
    stored = append_placement_record(tmp_path, KEY, record)
    assert stored["observed_representation_class"] == "diagram"
    loaded = load_placement_records(tmp_path, KEY)
    assert loaded[0]["observed_representation_class"] == "diagram"


def test_binding_defaults_keep_legacy_callers_working():
    """Existing callers that construct VisualPlacementBinding without the
    new fields keep the previous semantics: no invented constraint."""
    binding = VisualPlacementBinding(
        role_id=ROLE, asset_id="asset-1", drive_file_id="drive-1",
        content_identity=dict(IDENTITY), source_plan_id="plan-1",
    )
    assert binding.expected_representation_class == UNCONSTRAINED_REPRESENTATION_CLASS
    assert binding.observed_representation_class is None
    expectations = TerminalQAExpectations.build_from_requests(
        idempotency_key=KEY, visual_placements=(binding,))
    assert expectations.visuals[0].expected_representation_class == "unspecified"
    assert isinstance(expectations.visuals[0], VisualExpectation)
    assert QA_STATE_VISUAL_MISMATCH  # import sanity for the module surface


# ---------------------------------------------------------------------------
# End-to-end: authored declaration -> governed plan -> placement -> terminal QA
# ---------------------------------------------------------------------------
# These tests close the #3647 supply gap: the requirement author's
# ``required_representation_class`` declaration must survive the REAL
# producer chain (material requirement -> visual needs -> cohesive plan ->
# placement bindings -> placement receipt -> terminal QA) so the kind
# constraint is actually enforced. Faked plan payloads do not substitute.

def _signed_requirement(required_class: str | None) -> dict[str, Any]:
    """Author a requirement the way a real producer would: declare the
    role's required kind (or not), then re-sign the source fingerprint."""
    from instructional_workflow_contracts.material_requirement import (
        material_requirement_source_fingerprint,
    )
    req = _repo_fixture("valid_material_requirement_v2.json")
    if required_class is not None:
        for role in req["visual_direction"]["roles"]:
            role["required_representation_class"] = required_class
    req["identity"]["source_fingerprint"] = material_requirement_source_fingerprint(req)
    return req


def _diagram_candidate() -> dict[str, Any]:
    """A governed v2 candidate whose compatibility evidence assigns it the
    ``diagram`` class (the Fix This Photo reproduction: schematic line
    illustrations placed where photographs were required)."""
    cand = _repo_fixture("valid_visual_asset_compatibility_v2.json")
    cand["compatibility_evidence"]["cohesion_profile"]["representation_class"] = "diagram"
    return cand


def _plan_and_bind(requirement: dict[str, Any], candidates: list[dict[str, Any]]):
    from instructional_materials_coach.visual_reuse import plan_governed_visual_reuse
    plan = plan_governed_visual_reuse(
        requirement,
        visual_candidates=candidates,
        source_revision="visual-library-snapshot-v2",
        teacher_decisions=(),
    )
    assert plan.outcome == "visuals-ready"
    # Add synthetic provenance at the presentation/test boundary, never as an
    # undeclared field on a signed compatibility candidate. The separate
    # image-provenance suite verifies producer/selection evidence transport.
    return tuple(
        replace(binding, image_provenance=ImageProvenance("ai-generated"))
        for binding in plan_visual_placement_bindings(plan)
    )


def _receipt_from_binding(binding: VisualPlacementBinding, image_id: str) -> dict[str, Any]:
    """Build the durable receipt exactly the way _place_one_binding does:
    the binding's observed class is carried, never re-derived."""
    return build_placement_record(
        receipt={
            "asset_id": binding.asset_id, "drive_file_id": binding.drive_file_id,
            "role_id": binding.role_id, "artifact_type": "docs",
            "artifact_id": "doc-1", "artifact_revision_id": "r0",
            "marker": "{{visual:%s}}" % binding.role_id, "container_id": "body",
            "inserted_element_id": image_id, "state": "verified",
        },
        content_identity=dict(binding.content_identity),
        slot_id=binding.slot_id, source_plan_id=binding.source_plan_id,
        required=binding.required,
        eligibility_evidence=binding.eligibility_evidence,
        observed_representation_class=binding.observed_representation_class,
        transport_name="test", post_insertion_revision="r1",
        image_provenance=(binding.image_provenance.to_dict() if binding.image_provenance else None),
    )


def test_declared_required_class_is_enforced_end_to_end():
    """The 2026-10-07 Fix This Photo regression on the real path: the
    author declares ``photography``; the governed plan selects a
    ``diagram`` asset; terminal QA must refuse completion with an explicit
    kind-mismatch finding -- image count/placement alone cannot satisfy
    the kind-constrained roles."""
    bindings = _plan_and_bind(_signed_requirement("photography"), [_diagram_candidate()])
    assert bindings
    for binding in bindings:
        assert binding.expected_representation_class == "photography"
        assert binding.observed_representation_class == "diagram"
    records = tuple(
        _receipt_from_binding(binding, f"img-{i}") for i, binding in enumerate(bindings)
    )
    report = _evaluate(
        bindings, records,
        _observation(images=tuple(f"img-{i}" for i in range(len(bindings)))),
    )
    assert report.state == QA_STATE_VISUAL_ROLE_MISMATCH
    mismatches = [f for f in report.findings if f.code == "qa-visual-role-kind-mismatch"]
    assert len(mismatches) == len(bindings)
    for finding in mismatches:
        assert finding.detail["required_representation_class"] == "photography"
        assert finding.detail["observed_representation_class"] == "diagram"


def test_declared_required_class_matching_asset_completes_end_to_end():
    """A declared ``diagram`` constraint with a governed ``diagram`` asset
    on the real path is eligible to complete: no kind findings."""
    cand = _diagram_candidate()
    bindings = _plan_and_bind(_signed_requirement("diagram"), [cand])
    assert bindings
    for binding in bindings:
        assert binding.expected_representation_class == "diagram"
    records = tuple(
        _receipt_from_binding(binding, f"img-{i}") for i, binding in enumerate(bindings)
    )
    report = _evaluate(
        bindings, records,
        _observation(images=tuple(f"img-{i}" for i in range(len(bindings)))),
    )
    assert report.state == QA_STATE_VERIFIED, [(f.code, f.message) for f in report.findings]
    assert "qa-visual-role-kind-mismatch" not in _codes(report)
    assert "qa-visual-role-kind-unverifiable" not in _codes(report)


def test_invalid_declared_class_fails_closed_before_placement():
    """A declaration outside the governed vocabulary is rejected by the
    visual-needs planner with the stable material-invalid-visual-direction
    code -- the material-requirement contract cannot reference the
    vocabulary (its import surface is pinned by contract test to
    __future__/typing/common), so the membership check lives at the first
    layer that may legally import it. The plan is blocked before any
    placement can be produced."""
    from instructional_workflow_contracts import ValidationStatus
    from instructional_workflow_contracts.visual_needs import plan_visual_needs

    result = plan_visual_needs(_signed_requirement("photo"))
    assert result.status is ValidationStatus.INVALID
    assert "material-invalid-visual-direction" in result.reason_codes


def test_invalid_declared_class_blocks_production_on_real_path():
    """The invalid declaration never reaches placement on the real
    producer path: plan_governed_visual_reuse reports production blocked."""
    from instructional_materials_coach.visual_reuse import plan_governed_visual_reuse

    plan = plan_governed_visual_reuse(
        _signed_requirement("photo"),
        visual_candidates=[],
        source_revision="visual-library-snapshot-v2",
        teacher_decisions=(),
    )
    assert plan.final_production_blocked is True


def test_non_string_declared_class_fails_closed_at_authoring():
    """The authoring contract still enforces the declaration shape (must be
    a string) even though vocabulary membership is checked at planning."""
    from instructional_workflow_contracts import ValidationStatus
    from instructional_workflow_contracts.material_requirement import (
        validate_material_requirement,
    )

    req = _signed_requirement(None)
    for role in req["visual_direction"]["roles"]:
        role["required_representation_class"] = {"not": "a-string"}
    from instructional_workflow_contracts.material_requirement import (
        material_requirement_source_fingerprint,
    )
    req["identity"]["source_fingerprint"] = material_requirement_source_fingerprint(req)
    result = validate_material_requirement(req)
    assert result.status is ValidationStatus.INVALID
    assert "material-invalid-visual-direction" in result.reason_codes
