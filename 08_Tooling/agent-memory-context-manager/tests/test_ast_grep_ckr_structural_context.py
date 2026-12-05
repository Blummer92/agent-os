"""AST-grep structural context: request validation, producer mapper, evaluator.

New contract tests only; no existing expectation is edited. The frozen
identities below are the mission's worked example (readiness.py,
_dependencies_check 971-1034); they are synthetic fixtures for the matcher,
not claims about any live lesson record.
"""

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    MAX_STRUCTURAL_FINDINGS,
    CodingKnowledgeCandidate,
    CodingKnowledgeRequest,
    KnowledgeCurrentness,
    StructuralFinding,
    SufficiencyStatus,
    _match_candidate,
    evaluate_applicability,
    select_coding_knowledge,
)
from agent_memory_context_manager.structural_context import (
    StructuralContextRefused,
    parse_structural_findings,
    structural_findings_from_report,
)

PATH = "scripts/agent_os_issue_acceptance/readiness.py"
BLOB = "c1e63f8b" + "a1b2c3d4" * 4
HEAD = "02cd142d" + "0123456789abcdef" * 2
BASE_BLOB = "a1dc84be" + "0123456789abcdef" * 2
POSITIVE_CASE = "deterministic lesson ranking review"
DEF_CASE = (
    f"definition:{PATH}:function_definition:_dependencies_check:971:1034:{BLOB}"
)


def _finding(**overrides):
    fields = {
        "source_path": PATH,
        "kind": "function_definition",
        "name": "_dependencies_check",
        "line_start": 971,
        "line_end": 1034,
        "column_start": 0,
        "column_end": 12,
        "blob_sha1": BLOB,
        "head_sha": HEAD,
        "base_sha": BASE_BLOB,
    }
    fields.update(overrides)
    return StructuralFinding(**fields)


def _request(findings=(), **overrides):
    fields = {
        "task_reference": "Review the frozen readiness change.",
        "capability_keywords": ("deterministic lesson ranking",),
        "specialized_knowledge_required": True,
        "structural_findings": tuple(findings),
    }
    fields.update(overrides)
    return CodingKnowledgeRequest(**fields)


def _candidate(cases, **overrides):
    fields = {
        "knowledge_id": "LL-900",
        "source_system": "notion-lessons-learned",
        "source_revision": "2026-11-29T00:00:00.000Z",
        "currentness": KnowledgeCurrentness.CURRENT,
        "name": "Deterministic lesson ranking review",
        "ecosystem": "agent-os",
        "library_name": None,
        "capability_kind": "lesson ranking",
        "keywords": (),
        "use_when": ("Review deterministic lesson ranking for bounded candidate selection.",),
        "avoid_when": (),
        "canonical_github_refs": ("https://github.com/Blummer92/agent-os/issues/1",),
        "applicability_cases": tuple(cases),
    }
    fields.update(overrides)
    return CodingKnowledgeCandidate(**fields)


# --- StructuralFinding validation ---


def test_finding_defaults_to_no_base_and_verified_support():
    finding = _finding(base_sha=None)
    assert finding.base_sha is None
    assert finding.support == "verified"
    assert _finding().support == "verified"


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_path": "/absolute/path.py"},
        {"source_path": "../escape.py"},
        {"source_path": "scripts//double.py"},
        {"source_path": "scripts/./dot.py"},
        {"source_path": "scripts/no-extension"},
        {"source_path": "scripts/bad.exe"},
        {"source_path": ""},
        {"source_path": 42},
        {"kind": "method_definition"},
        {"kind": "Function_Definition"},
        {"name": "9lives"},
        {"name": "has-hyphen"},
        {"name": ""},
        {"name": "x" * 129},
        {"name": "not an identifier"},
        {"line_start": 0},
        {"line_start": 1035},
        {"line_end": 970},
        {"line_start": "971"},
        {"column_start": -1},
        {"column_end": -1},
        {"column_start": 13},
        {"column_start": 1.5},
        {"blob_sha1": "C1E63F8B" + "A1B2C3D4" * 4},
        {"blob_sha1": "c1e63f8b"},
        {"blob_sha1": "g" * 40},
        {"head_sha": "02cd142d"},
        {"base_sha": "not-a-sha"},
        {"support": "observed"},
        {"support": "unverified"},
    ],
)
def test_finding_rejects_malformed_fields(overrides):
    with pytest.raises((TypeError, ValueError)):
        _finding(**overrides)


# --- CodingKnowledgeRequest validation ---


def test_request_default_findings_empty_and_valid():
    request = CodingKnowledgeRequest(task_reference="task")
    assert request.structural_findings == ()


def test_request_rejects_non_tuple_findings():
    with pytest.raises(TypeError):
        CodingKnowledgeRequest(task_reference="task", structural_findings=[_finding()])


def test_request_rejects_non_finding_items():
    with pytest.raises(TypeError):
        CodingKnowledgeRequest(task_reference="task", structural_findings=("not-a-finding",))


def test_request_accepts_exactly_max_findings_and_rejects_oversize():
    findings = tuple(_finding() for _ in range(MAX_STRUCTURAL_FINDINGS))
    assert len(CodingKnowledgeRequest(task_reference="task", structural_findings=findings).structural_findings) == MAX_STRUCTURAL_FINDINGS
    with pytest.raises(ValueError):
        CodingKnowledgeRequest(
            task_reference="task", structural_findings=findings + (_finding(),)
        )


# --- Producer mapper ---


def _raw_finding(**overrides):
    finding = {
        "line_start": 971,
        "column_start": 0,
        "line_end": 1034,
        "column_end": 12,
        "kind": "function_definition",
        "name": "_dependencies_check",
    }
    finding.update(overrides)
    return finding


def _file(path=PATH, blob=BLOB, findings=(), **extra):
    record = {
        "path": path,
        "git_blob_sha1": blob,
        "source_sha256": "a" * 64,
        "finding_count": len(findings),
        "findings": list(findings),
    }
    record.update(extra)
    return record


def _report(operation="definitions", files=(), **overrides):
    report = {
        "schema": "agent-os-ast-grep-advisory/1",
        "status": "observed",
        "operation": operation,
        "base_sha": None,
        "base_tree_sha": None,
        "advisory_only": True,
        "merge_authority": False,
        "ckr_integration": False,
        "engine": {"name": "ast-grep-py", "version": "0.51.3"},
        "head_sha": HEAD,
        "tree_sha": "f" * 40,
        "files": list(files) if isinstance(files, (list, tuple)) else files,
    }
    report.update(overrides)
    return report


def test_mapper_maps_definitions_report_exactly():
    raw = _raw_finding(
        enclosing_definition={"kind": "class_definition", "name": "Outer", "line_start": 10, "column_start": 0}
    )
    findings = structural_findings_from_report(
        _report(files=[_file(findings=[raw])])
    )
    assert findings == (_finding(base_sha=None),)


def test_mapper_maps_changed_definitions_with_base_sha():
    findings = structural_findings_from_report(
        _report(
            operation="changed-definitions",
            files=[_file(findings=[_raw_finding()], base_git_blob_sha1=BASE_BLOB)],
            base_sha="b" * 40,
            base_tree_sha="c" * 40,
        )
    )
    assert findings == (_finding(),)
    assert findings[0].base_sha == BASE_BLOB


def test_mapper_maps_sync_function_pattern_report():
    findings = structural_findings_from_report(
        _report(
            operation="sync-function-pattern",
            files=[_file(findings=[_raw_finding()])],
        )
    )
    assert findings == (_finding(base_sha=None),)


def test_mapper_maps_empty_files_to_empty_tuple():
    assert structural_findings_from_report(_report()) == ()


def test_mapper_refusal_payload_carries_its_reason_code():
    report = _report(status="blocked", reason_code="engine-unavailable")
    report.pop("operation")
    report.pop("engine")
    report.pop("head_sha")
    report.pop("files")
    with pytest.raises(StructuralContextRefused) as excinfo:
        structural_findings_from_report(report)
    assert excinfo.value.reason_code == "engine-unavailable"


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "blocked"},
        {"status": "unsupported"},
        {"schema": "agent-os-ast-grep-advisory/2"},
        {"operation": "bogus-operation"},
        {"advisory_only": False},
        {"merge_authority": True},
        {"ckr_integration": True},
        {"engine": {"name": "ast-grep-py", "version": "0.51.2"}},
        {"engine": {"name": "other-engine", "version": "0.51.3"}},
        {"head_sha": "02cd142d"},
        {"head_sha": "Z" * 40},
        {"base_sha": "not-a-sha"},
        {"files": {}},
        {"files": ["not-a-mapping"]},
        {"files": [_file(blob="short")]},
        {"files": [_file(findings=[_raw_finding(kind="bogus")])]},
        {"files": [_file(findings=[_raw_finding(line_start=0)])]},
        {"files": [_file(findings=[_raw_finding()], finding_count=2)]},
        {"files": [_file(findings=[_raw_finding()], base_git_blob_sha1="short")]},
    ],
)
def test_mapper_refuses_invalid_reports(overrides):
    with pytest.raises(StructuralContextRefused):
        structural_findings_from_report(_report(**overrides))


def test_mapper_never_returns_partial_findings():
    report = _report(
        files=[
            _file(findings=[_raw_finding()]),
            _file(path="scripts/other.py", findings=[_raw_finding(kind="bogus")]),
        ]
    )
    with pytest.raises(StructuralContextRefused):
        structural_findings_from_report(report)


def test_mapper_refuses_oversize_total_instead_of_truncating():
    findings = [_raw_finding(line_start=i + 1, line_end=i + 1) for i in range(101)]
    with pytest.raises(StructuralContextRefused) as excinfo:
        structural_findings_from_report(_report(files=[_file(findings=findings)]))
    assert excinfo.value.reason_code == "structural-context-oversized"


def test_mapper_refuses_non_mapping_report():
    with pytest.raises(StructuralContextRefused):
        structural_findings_from_report("not-a-report")  # type: ignore[arg-type]
    with pytest.raises(StructuralContextRefused):
        structural_findings_from_report(None)  # type: ignore[arg-type]


# --- parse_structural_findings ---


def _finding_dict(**overrides):
    mapping = {
        "source_path": PATH,
        "kind": "function_definition",
        "name": "_dependencies_check",
        "line_start": 971,
        "line_end": 1034,
        "column_start": 0,
        "column_end": 12,
        "blob_sha1": BLOB,
        "head_sha": HEAD,
    }
    mapping.update(overrides)
    return mapping


def test_parse_accepts_list_of_mappings_with_optional_fields():
    assert parse_structural_findings([_finding_dict()]) == (_finding(base_sha=None),)
    assert parse_structural_findings(
        [_finding_dict(base_sha=BASE_BLOB, support="verified")]
    ) == (_finding(),)


def test_parse_rejects_malformed_input():
    good = _finding_dict()
    cases = [
        None,
        {},
        "not-a-list",
        (_finding_dict(),),
        [42],
        [{**good, "support": "observed"}],
        [{k: v for k, v in good.items() if k != "blob_sha1"}],
        [{**good, "unexpected": 1}],
        [{**good, "line_start": "971"}],
        [{**good, "line_end": 0}],
        [_finding_dict() for _ in range(101)],
    ]
    for value in cases:
        with pytest.raises(ValueError):
            parse_structural_findings(value)


# --- Evaluator: definition cases ---


def test_definition_match_promotes_with_positive_case():
    candidate = _candidate((POSITIVE_CASE, DEF_CASE))
    request = _request([_finding()])
    evaluation = evaluate_applicability(request, candidate)
    assert evaluation.matched is True
    assert evaluation.reason_codes == ("applicability-evidence-text-match",)
    assert evaluation.satisfied == (0, 1)
    assert evaluation.unsatisfied == ()
    assert evaluation.abstained == ()
    assert _match_candidate(request, candidate) == (
        2,
        ("applicability-evidence-text-match", "definition-case-matched"),
    )
    result = select_coding_knowledge(request, (candidate,))
    assert result.sufficiency_status is SufficiencyStatus.SUFFICIENT
    assert result.knowledge_refs == ("LL-900",)
    assert result.selected[0].reason_codes == (
        "applicability-evidence-text-match",
        "definition-case-matched",
    )


def test_definition_case_matches_class_definition():
    class_case = (
        f"definition:{PATH}:class_definition:Readiness:10:20:{BLOB}"
    )
    candidate = _candidate((POSITIVE_CASE, class_case))
    finding = _finding(
        kind="class_definition", name="Readiness", line_start=10, line_end=20
    )
    evaluation = evaluate_applicability(_request([finding]), candidate)
    assert evaluation.matched is True
    assert evaluation.satisfied == (0, 1)


def test_definition_only_lesson_abstains_without_findings():
    candidate = _candidate((DEF_CASE,))
    evaluation = evaluate_applicability(_request(), candidate)
    assert evaluation.matched is False
    assert evaluation.reason_codes == ("applicability-definition-cases-abstained",)
    assert evaluation.satisfied == ()
    assert evaluation.unsatisfied == ()
    assert evaluation.abstained == (0,)
    assert _match_candidate(_request(), candidate) == (
        0,
        ("applicability-definition-cases-abstained",),
    )


def test_definition_only_lesson_never_promotes_with_findings():
    candidate = _candidate((DEF_CASE,))
    evaluation = evaluate_applicability(_request([_finding()]), candidate)
    assert evaluation.matched is False
    assert evaluation.reason_codes == ("applicability-positive-case-missing",)
    assert evaluation.satisfied == (0,)


def test_abstention_leaves_prior_behavior_intact():
    with_definition = _candidate((POSITIVE_CASE, DEF_CASE))
    without_definition = _candidate((POSITIVE_CASE,))
    request = _request()
    abstained = evaluate_applicability(request, with_definition)
    plain = evaluate_applicability(request, without_definition)
    assert abstained.matched is True
    assert abstained.satisfied == (0,)
    assert abstained.abstained == (1,)
    assert abstained.unsatisfied == ()
    assert (abstained.matched, abstained.reason_codes, abstained.satisfied, abstained.unsatisfied) == (
        plain.matched,
        plain.reason_codes,
        plain.satisfied,
        plain.unsatisfied,
    )
    assert _match_candidate(request, with_definition) == _match_candidate(
        request, without_definition
    )


def test_unsatisfied_definition_case_blocks():
    candidate = _candidate((POSITIVE_CASE, DEF_CASE))
    wrong_blob = _finding(blob_sha1="d" * 40)
    evaluation = evaluate_applicability(_request([wrong_blob]), candidate)
    assert evaluation.matched is False
    assert evaluation.reason_codes == ("applicability-conditions-unsatisfied",)
    assert evaluation.satisfied == (0,)
    assert evaluation.unsatisfied == (1,)


@pytest.mark.parametrize(
    "overrides",
    [
        {"blob_sha1": "d" * 40},
        {"line_start": 972},
        {"line_end": 1035},
        {"kind": "class_definition"},
        {"name": "_other_check"},
        {"source_path": "scripts/other_module.py"},
    ],
)
def test_wrong_identity_does_not_match_definition_case(overrides):
    candidate = _candidate((POSITIVE_CASE, DEF_CASE))
    evaluation = evaluate_applicability(_request([_finding(**overrides)]), candidate)
    assert evaluation.matched is False
    assert evaluation.unsatisfied == (1,)
    assert evaluation.abstained == ()


def test_malformed_definition_prose_stays_positive():
    candidate = _candidate(("definition: deterministic lesson ranking review",))
    evaluation = evaluate_applicability(_request(), candidate)
    assert evaluation.matched is True
    assert evaluation.satisfied == (0,)
    assert evaluation.abstained == ()


def test_malformed_definition_like_case_falls_through_to_path_classification():
    malformed = (
        f"definition:{PATH}:function_definition:_dependencies_check:971:1034:short"
    )
    candidate = _candidate((malformed,))
    evaluation = evaluate_applicability(_request([_finding()]), candidate)
    assert evaluation.matched is False
    assert evaluation.abstained == ()
    assert evaluation.unsatisfied == (0,)
    assert evaluation.reason_codes == ("applicability-positive-case-missing",)


def test_exclusion_still_wins_over_definition_match():
    exclusion = "Do not apply deterministic lesson ranking review to unrelated work."
    candidate = _candidate((POSITIVE_CASE, DEF_CASE, exclusion))
    evaluation = evaluate_applicability(_request([_finding()]), candidate)
    assert evaluation.matched is False
    assert evaluation.reason_codes == ("applicability-exclusion-fired",)
    assert evaluation.exclusions_fired == (2,)


def test_contradicted_guidance_still_wins_over_definition_match():
    candidate = _candidate(
        (POSITIVE_CASE, DEF_CASE),
        avoid_when=("Never apply deterministic lesson ranking review without a budget cap.",),
    )
    evaluation = evaluate_applicability(_request([_finding()]), candidate)
    assert evaluation.matched is False
    assert evaluation.reason_codes == ("applicability-contradicted-guidance",)
    assert evaluation.contradicted == (0,)


def test_evaluation_to_dict_and_explanation_record_abstention():
    candidate = _candidate((POSITIVE_CASE, DEF_CASE))
    evaluation = evaluate_applicability(_request(), candidate)
    payload = evaluation.to_dict()
    assert payload["abstained"] == [1]
    assert payload["satisfied"] == [0]
    assert "abstained=[1]" in evaluation.explanation
    assert "abstained=[-]" in evaluate_applicability(
        _request([_finding()]), candidate
    ).explanation


def test_empty_findings_probe_reproduces_prior_selection():
    with_definition = _candidate((POSITIVE_CASE, DEF_CASE))
    without_definition = _candidate((POSITIVE_CASE,))
    request = _request()
    enriched = select_coding_knowledge(request, (with_definition,))
    plain = select_coding_knowledge(request, (without_definition,))
    assert enriched.knowledge_refs == plain.knowledge_refs
    assert [item.reason_codes for item in enriched.selected] == [
        item.reason_codes for item in plain.selected
    ]
    assert enriched.sufficiency_status == plain.sufficiency_status
