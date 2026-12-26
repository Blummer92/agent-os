from __future__ import annotations

import ast
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "scripts" / "agent_os_issue_acceptance"

DOMAIN_RULES: tuple[tuple[str, frozenset[str], tuple[str, ...]], ...] = (
    (
        "scanner",
        frozenset({"issueplan_scanner", "parse_issue"}),
        (),
    ),
    (
        "acceptance",
        frozenset(
            {
                "canonical",
                "legacy_preflight",
                "linked_issue",
                "merged_docs",
                "metadata_validation",
                "models",
                "parse_pr",
                "path_contract",
                "policy",
                "readiness",
                "report",
                "reuse_readiness",
                "validation_failure_classifier",
            }
        ),
        (),
    ),
    (
        "retrieval",
        frozenset({"github_issue_source", "issue_scanner"}),
        (),
    ),
    (
        "planning",
        frozenset(
            {
                "merge_candidate_evidence",
                "zero_job_validation_recovery",
            }
        ),
        ("batch_",),
    ),
    (
        "handoff",
        frozenset({"criterion_preservation", "scheduler_handoff"}),
        (),
    ),
    (
        "current_state",
        frozenset({"issueplan_current_state", "reason_code_dispositions"}),
        (),
    ),
    (
        "approval",
        frozenset(
            {
                "_connector_attribution",
                "authorization_drift_review",
                "approval_records",
                "approved_execution_projection",
                "comment_mutation_readback",
                "closure_admission_actions",
                "defect_evidence_mutation_guard",
                "evidence_compatibility",
                "exact_file_draft_route",
                "governed_merge_executor",
                "ready_for_review_compatibility",
                "issue_operational_state",
                "state_identity_validation",
                "lane_post_pr_issue_reconciliation",
                "lifecycle_mutation_authorization",
                "lifecycle_mutation_guard",
                "lifecycle_reconciliation",
                "merge_admission_actions",
                "merge_applicability",
                "merge_authorization",
                "merge_authorization_owner_console",
                "merge_authorization_source",
                "approval_source",
                "planning_binding",
                "primary_pr_creation_admission",
                "satisfaction_snapshot",
            }
        ),
        (),
    ),
    (
        "mode",
        frozenset({"executor_route", "operating_mode", "session_closure_adapter"}),
        (),
    ),
    (
        "reporting",
        frozenset(
            {
                "acceptance_report_transport",
                "build_merged_doc_evidence",
                "cli",
                "coding_command_center_handoff",
                "compute_control_projection",
                "criterion_satisfaction",
                "documentation_advisory",
                "documentation_gap_report",
                "github_closure_dispatch",
                "issue_operational_state_acquisition",
                "issue_operational_state_producer",
                "lifecycle_stage_acquisition",
                "live_candidate_evidence_reader",
                "live_compute_control_binding",
                "post_pr_state_audit",
                "pr_lineage_reader",
                "sprint_dashboard",
                "sprint_evidence_ingestion",
            }
        ),
        (),
    ),
    (
        "facade",
        frozenset({"__init__"}),
        (),
    ),
)

# The direction follows the merged #464 contract. Reporting is an output domain and
# may consume supplied immutable upstream evidence; upstream domains may not import it.
# Mode sits downstream of approval: it consumes canonical approval-domain contracts
# (the IssueOperationalState projection) and must not import reporting, and no domain
# upstream of it may import mode.
FORBIDDEN_DOMAIN_IMPORTS = {
    "scanner": frozenset({"planning", "handoff", "approval", "mode", "reporting"}),
    "retrieval": frozenset({"planning", "handoff", "approval", "mode", "reporting"}),
    "acceptance": frozenset({"planning", "handoff", "approval", "mode", "reporting"}),
    "planning": frozenset({"handoff", "approval", "mode", "reporting"}),
    "handoff": frozenset({"approval", "mode", "reporting"}),
    "current_state": frozenset({"approval", "mode", "reporting"}),
    "approval": frozenset({"mode", "reporting"}),
    "mode": frozenset({"reporting"}),
    "reporting": frozenset(),
}

EXPECTED_PUBLIC_FACADE = (
    "APPROVAL_INVALIDATION_REASON_CODES",
    "APPROVAL_RECORD_SCHEMA_VERSION",
    "APPROVAL_RECORD_SEMANTIC_SCHEMA_VERSION",
    "APPROVAL_RECORD_SUPPORTED_SCHEMA_VERSIONS",
    "SEMANTIC_APPROVAL_SUBJECT_SCHEMA_VERSION",
    "APPROVED_EXECUTION_PROJECTION_SCHEMA_VERSION",
    "MERGE_AUTHORIZATION_REASON_CODES",
    "MERGE_AUTHORIZATION_SCHEMA_VERSION",
    "MERGE_EXECUTION_OBSERVATION_SCHEMA_VERSION",
    "ApprovalApplicabilityResult",
    "ApprovalBinding",
    "ApprovalKind",
    "ApprovalRecord",
    "ApprovalState",
    "ApprovedExecutionProjection",
    "ApprovedExecutionProjectionResult",
    "BatchConflictRun",
    "BatchPlanningResult",
    "Compatibility",
    "DecisionEvidence",
    "FinalHandoff",
    "ForbiddenPathCrossing",
    "GraphCheck",
    "GraphCheckResult",
    "GraphCheckRun",
    "HandoffCohort",
    "HandoffValidationOutcome",
    "HandoffValidationResult",
    "AuthorityProjection",
    "AuthorizationState",
    "ClaimState",
    "DependencyState",
    "FreshnessState",
    "ISSUE_OPERATIONAL_STATE_SCHEMA_NAME",
    "ISSUE_OPERATIONAL_STATE_SCHEMA_VERSION",
    "IssueOperationalEvidence",
    "IssueOperationalState",
    "IssueState",
    "LifecycleStage",
    "OperationalOutcome",
    "OperationalReadinessState",
    "PrimaryIssueClaim",
    "PrimaryPrState",
    "SourceState",
    "TerminalDisposition",
    "ValidationState",
    "ISSUEPLAN_CURRENT_STATE_SCHEMA_VERSION",
    "IssueBatchGraph",
    "IssueBatchNode",
    "IssuePlanCurrentStateComparison",
    "IssuePlanCurrentStateEvidence",
    "IssuePlanCurrentStateOutcome",
    "IssuePlanSourceSnapshot",
    "MergeAuthorizationApplicabilityResult",
    "MergeAuthorizationBinding",
    "MergeAuthorizationRecord",
    "MergeAuthorizationState",
    "MergeCheckEvidence",
    "MergeExecutionObservation",
    "MergeReviewEvidence",
    "PROVISIONAL_SCHEMA_VERSION",
    "PlanningClassification",
    "PlanningCohort",
    "PullRequestMergeEvidence",
    "ReadinessOutcome",
    "ReadinessResult",
    "RecommendationAction",
    "RecommendationEvidence",
    "RiskCategory",
    "RiskEvidence",
    "RiskSeverity",
    "RiskStatus",
    "SCHEMA_VERSION",
    "SUPPORTED_CONTRACT_VERSIONS",
    "SUPPORTED_PLANNING_RESULT_VERSIONS",
    "SchedulerPlanningHandoff",
    "SourceEvidence",
    "SprintLaneEvidence",
    "SprintMode",
    "SuppliedSprintEvidence",
    "ValidationEvidence",
    "build_approval_candidate",
    "build_approved_execution_projection",
    "build_issue_batch_graph",
    "build_issue_operational_state",
    "build_issueplan_current_state_evidence",
    "canonical_sprint_payload",
    "compare_issueplan_current_state",
    "compute_current_approval_binding",
    "compute_graph_digest",
    "compute_handoff_digest",
    "compute_issueplan_current_state_fingerprint",
    "compute_planning_result_digest",
    "compute_semantic_approval_subject",
    "deserialize_issue_operational_state",
    "entity_id_collision_check",
    "evaluate_acceptance",
    "evaluate_approval_applicability",
    "evaluate_base_batch_conflict_run",
    "evaluate_base_batch_conflicts",
    "evaluate_batch_plan",
    "evaluate_input_scope_coverage",
    "evaluate_issue_readiness",
    "evaluate_issue_readiness_with_labels",
    "evaluate_merge_authorization_applicability",
    "load_issue_batch_fixture",
    "parse_issue_metadata",
    "project_issue_metadata",
    "reconstruct_approval_applicability_result",
    "reconstruct_approval_binding",
    "reconstruct_approval_record",
    "reconstruct_approved_execution_projection",
    "reconstruct_approved_execution_projection_result",
    "reconstruct_batch_planning_result",
    "reconstruct_handoff_validation_result",
    "reconstruct_issue_batch_graph",
    "reconstruct_issueplan_current_state_comparison",
    "record_approval_decision",
    "record_merge_authorization_decision",
    "record_merge_execution_observation",
    "recommended_merge_order",
    "render_execution_prompt",
    "render_report",
    "render_risk_review_prompt",
    "render_sprint_dashboard",
    "render_sprint_governance_report",
    "risk_delta",
    "run_graph_checks",
    "scan_issue_metadata",
    "scanner_manual_review_items",
    "serialize_approval_applicability_result",
    "serialize_approval_binding",
    "serialize_approval_record",
    "serialize_approved_execution_projection",
    "serialize_approved_execution_projection_result",
    "serialize_batch_planning_result",
    "serialize_handoff_validation_result",
    "serialize_issue_batch_graph",
    "serialize_issue_operational_state",
    "serialize_issueplan_current_state_comparison",
    "serialize_scheduler_planning_handoff",
    "serialize_sprint_evidence",
    "unresolved_dependency_check",
    "validate_scheduler_planning_handoff",
)


def _production_modules() -> dict[str, Path]:
    return {path.stem: path for path in sorted(PACKAGE_ROOT.glob("*.py"))}


def _domain_matches(module_name: str) -> list[str]:
    return [
        domain
        for domain, exact_names, prefixes in DOMAIN_RULES
        if module_name in exact_names
        or any(module_name.startswith(prefix) for prefix in prefixes)
    ]


def _classification_violation(module_name: str, matches: list[str]) -> str:
    """Render the single canonical unclassified/ambiguous-module message.

    The message names DOMAIN_RULES because that tuple is the only place a module
    is classified. A new production module in the package is unclassified until
    it is registered there, so the failure has to point the author at the
    registry rather than only reporting that a rule is missing.
    """
    return (
        f"{module_name}.py must have exactly one architecture-domain classification; "
        f"found {matches or 'none'}. Register it in DOMAIN_RULES in "
        f"tests/agent_os_issue_acceptance/test_architecture_boundaries.py."
    )


def _domain_for(module_name: str) -> str:
    matches = _domain_matches(module_name)
    assert len(matches) == 1, _classification_violation(module_name, matches)
    return matches[0]


def _classification_violations(module_names) -> list[str]:
    violations: list[str] = []
    for module_name in module_names:
        matches = _domain_matches(module_name)
        if len(matches) != 1:
            violations.append(_classification_violation(module_name, matches))
    return violations


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _local_imports(tree: ast.AST) -> set[str]:
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            if node.module:
                imports.add(node.module.split(".", 1)[0])
            else:
                imports.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                prefix = "scripts.agent_os_issue_acceptance."
                if alias.name.startswith(prefix):
                    imports.add(alias.name[len(prefix) :].split(".", 1)[0])
    return imports


def _external_imports(tree: ast.AST) -> set[str]:
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imports.add(node.module)
    return imports


def _yaml_load_calls(tree: ast.AST) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if isinstance(function, ast.Attribute):
            if (
                isinstance(function.value, ast.Name)
                and function.value.id in {"yaml", "pyyaml"}
                and function.attr in {"load", "safe_load"}
            ):
                calls.append(node)
        elif isinstance(function, ast.Name) and function.id in {"safe_load", "yaml_load"}:
            calls.append(node)
    return calls


def _assigned_string_sequence(tree: ast.Module, name: str) -> tuple[str, ...]:
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            continue
        assert isinstance(node.value, (ast.List, ast.Tuple)), (
            f"{name} must be a literal sequence"
        )
        values: list[str] = []
        for element in node.value.elts:
            assert isinstance(element, ast.Constant) and isinstance(element.value, str), (
                f"{name} must contain only string literals"
            )
            values.append(element.value)
        return tuple(values)
    raise AssertionError(f"{name} assignment not found")


def test_every_production_module_has_one_domain_classification() -> None:
    modules = _production_modules()
    assert modules, "issue-automation production modules were not found"

    violations = _classification_violations(modules)
    assert not violations, "Architecture classification violations:\n- " + "\n- ".join(violations)


def test_dependency_direction_and_scheduler_runtime_boundary() -> None:
    modules = _production_modules()
    violations = _classification_violations(modules)

    for module_name, path in modules.items():
        source_matches = _domain_matches(module_name)
        tree = _parse(path)

        if len(source_matches) == 1 and source_matches[0] != "facade":
            source_domain = source_matches[0]
            for imported_module in sorted(_local_imports(tree)):
                if imported_module not in modules:
                    continue
                target_matches = _domain_matches(imported_module)
                if len(target_matches) != 1:
                    continue
                target_domain = target_matches[0]
                if target_domain in FORBIDDEN_DOMAIN_IMPORTS.get(
                    source_domain, frozenset()
                ):
                    violations.append(
                        f"{module_name}.py ({source_domain}) imports "
                        f"{imported_module}.py ({target_domain})"
                    )

        for imported_name in sorted(_external_imports(tree)):
            normalized = imported_name.replace("-", "_").lower()
            if "workflow_scheduler" in normalized:
                violations.append(
                    f"{module_name}.py imports Workflow Scheduler runtime module "
                    f"{imported_name!r}"
                )

    assert not violations, "Architecture dependency violations:\n- " + "\n- ".join(
        violations
    )


def test_dependency_sweep_reports_all_unclassified_modules() -> None:
    violations = _classification_violations(("unclassified_alpha", "unclassified_beta"))
    registry = (
        "Register it in DOMAIN_RULES in "
        "tests/agent_os_issue_acceptance/test_architecture_boundaries.py."
    )
    assert violations == [
        "unclassified_alpha.py must have exactly one architecture-domain classification; "
        f"found none. {registry}",
        "unclassified_beta.py must have exactly one architecture-domain classification; "
        f"found none. {registry}",
    ]


def test_issueplan_scanner_is_the_only_yaml_parser() -> None:
    parser_owners = {
        module_name
        for module_name, path in _production_modules().items()
        if _yaml_load_calls(_parse(path))
    }
    assert parser_owners == {"issueplan_scanner"}, (
        "The canonical IssuePlan scanner must remain the sole YAML parser; "
        f"found {sorted(parser_owners)}"
    )

    compatibility_tree = _parse(PACKAGE_ROOT / "parse_issue.py")
    assert not _yaml_load_calls(compatibility_tree), (
        "parse_issue.py is a compatibility facade and must not contain a second parser"
    )


def test_public_facade_matches_reviewed_baseline() -> None:
    facade = _assigned_string_sequence(_parse(PACKAGE_ROOT / "__init__.py"), "__all__")
    assert facade == EXPECTED_PUBLIC_FACADE, (
        "Package facade changed without explicit compatibility evidence. "
        "Update the governed baseline only through a separately authorized facade "
        "decision."
    )


def test_supported_evaluate_acceptance_facade_remains_exported() -> None:
    facade = _assigned_string_sequence(_parse(PACKAGE_ROOT / "__init__.py"), "__all__")
    assert "evaluate_acceptance" in facade


# Phase 0 (Shadow Admission): the whole-population scan is the only governed
# population-enumeration path. GitHub's search API truncates at 100 results
# (#2696), so no production module may build a candidate population from
# search results. This boundary fails on any production reference to the
# search-enumeration surface, whether as code, attribute, or string literal.
_SEARCH_ENUMERATION_NAMES = frozenset({"search_issues", "incomplete_results"})
_SEARCH_ENUMERATION_LITERAL = "/search/issues"


def _search_enumeration_hits(tree: ast.Module) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _SEARCH_ENUMERATION_NAMES:
            hits.append(f"name {node.id!r} at line {node.lineno}")
        elif isinstance(node, ast.Attribute) and node.attr in _SEARCH_ENUMERATION_NAMES:
            hits.append(f"attribute {node.attr!r} at line {node.lineno}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _SEARCH_ENUMERATION_LITERAL in node.value or any(
                name in node.value for name in _SEARCH_ENUMERATION_NAMES
            ):
                hits.append(f"string literal at line {node.lineno}")
    return hits


def _phase0_production_modules() -> dict[str, Path]:
    repo = REPO_ROOT
    roots = [repo / "scripts", *(p for p in (repo / "08_Tooling").glob("*/src") if p.is_dir())]
    modules: dict[str, Path] = {}
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            if any(part in {"tests", "test"} for part in path.parts):
                continue
            if path.name.startswith("test_") or path.name.endswith("_test.py"):
                continue
            if path.name == "conftest.py":
                continue
            modules[str(path.relative_to(repo))] = path
    return modules


def test_no_production_module_enumerates_populations_from_search() -> None:
    modules = _phase0_production_modules()
    assert modules, "production modules under scripts/ and 08_Tooling/*/src/ were not found"
    violations: list[str] = []
    for name, path in modules.items():
        try:
            hits = _search_enumeration_hits(_parse(path))
        except SyntaxError as exc:
            violations.append(f"{name}: unparseable ({exc})")
            continue
        if hits:
            violations.append(
                f"{name} references the search-enumeration surface "
                f"({'; '.join(hits)}); population enumeration must use the "
                f"paginated scanner, never GitHub search"
            )
    assert not violations, "Search-based population enumeration violations:\n- " + "\n- ".join(
        violations
    )
