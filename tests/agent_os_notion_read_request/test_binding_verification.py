"""Focused regression coverage for the #2283 live binding bootstrap."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scripts.agent_os_notion_read_request import binding_verification as binding_verification_module
from scripts.agent_os_notion_read_request import parse_catalog
from scripts.agent_os_notion_read_request.binding_verification import (
    CANONICAL_REGISTRY_DATABASE_ID,
    CANONICAL_REGISTRY_TITLE,
    BINDING_VERIFICATION_REQUEST_IDS,
    CANDY_BRANDING_STABLE_ID,
    CANDY_BRANDING_TITLE,
    CANDY_BRANDING_VERIFICATION_ISSUE_NUMBER,
    CANDY_BRANDING_VERIFICATION_REQUEST_ID,
    LESSONS_LEARNED_REFERENCE_PAGE_ID,
    LESSONS_LEARNED_VERIFICATION_ISSUE_NUMBER,
    LESSONS_LEARNED_VERIFICATION_REQUEST_ID,
    PHOTOGRAPHY_FOUNDATIONS_PAGE_ID,
    TEACHER_MODELING_CANDIDATE_DATA_SOURCE_ID,
    TEACHER_MODELING_VERIFICATION_ISSUE_NUMBER,
    TEACHER_MODELING_VERIFICATION_REQUEST_ID,
    VERIFICATION_REQUEST_ID,
    VISUAL_ASSET_LIBRARY_DATABASE_ID,
    VISUAL_ASSET_LIBRARY_TITLE,
    admit_binding_verification_request,
    verify_additional_unit_binding,
    verify_candy_branding_binding,
    verify_lessons_learned_binding,
    verify_reviewed_lesson_revision,
    verify_live_bindings,
    verify_teacher_modeling_binding,
)
from scripts.agent_os_notion_read_request.models import NotionReadRequestError
from tests.agent_os_notion_read_request.notion_read_support import ACTOR, REPOSITORY, transport


@pytest.fixture
def staged_candy_catalog(monkeypatch):
    """Recreate the pre-promotion Candy state for verifier regression tests."""

    catalog_path = (
        Path(__file__).resolve().parents[2]
        / "scripts"
        / "agent_os_notion_read_request"
        / "notion_read_catalog.json"
    )
    payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    staged = copy.deepcopy(payload)
    for unit in staged["canonical_units"]:
        if unit["canonical_unit_key"] == "candy-branding":
            unit["provider_page_id"] = None
            unit["verification_state"] = "unverified"
    catalog = parse_catalog(staged)
    monkeypatch.setattr(binding_verification_module, "load_catalog", lambda: catalog)
    return catalog


class VerificationAdapter:
    def __init__(self, *, visual_sources=None):
        self.calls = []
        self.visual_sources = visual_sources or [
            {"id": "visual-data-source-current", "name": VISUAL_ASSET_LIBRARY_TITLE}
        ]

    def execute(self, task):
        self.calls.append(dict(task.payload))
        action = task.payload["action"]
        if action == "get_database":
            database_id = task.payload["database_id"]
            if database_id == CANONICAL_REGISTRY_DATABASE_ID:
                output = {
                    "id": CANONICAL_REGISTRY_DATABASE_ID,
                    "title": CANONICAL_REGISTRY_TITLE,
                    "archived": False,
                    "in_trash": False,
                    "data_sources": [
                        {"id": "canonical-data-source-current", "name": CANONICAL_REGISTRY_TITLE}
                    ],
                }
            elif database_id == VISUAL_ASSET_LIBRARY_DATABASE_ID:
                output = {
                    "id": VISUAL_ASSET_LIBRARY_DATABASE_ID,
                    "title": VISUAL_ASSET_LIBRARY_TITLE,
                    "archived": False,
                    "in_trash": False,
                    "data_sources": self.visual_sources,
                }
            else:  # pragma: no cover - fixed vocabulary must make this unreachable
                raise AssertionError(database_id)
            return {"status": "success", "output": output}
        if action == "get_page":
            return {
                "status": "success",
                "output": {
                    "id": PHOTOGRAPHY_FOUNDATIONS_PAGE_ID,
                    "archived": False,
                    "in_trash": False,
                },
            }
        raise AssertionError(action)


def test_verification_request_is_exact_and_authority_stays_false() -> None:
    decision = admit_binding_verification_request(
        transport(request_id=VERIFICATION_REQUEST_ID),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "admitted"
    assert decision["secret_dispatch_authorized"] is True
    assert decision["allowed_read_actions"] == ["get_database", "get_page"]
    assert decision["write_allowed"] is False
    assert decision["production_authorized"] is False
    assert decision["notion_write_reachable"] is False
    assert decision["gce_required"] is False


def test_verification_request_rejects_wrong_actor_or_issue() -> None:
    wrong_actor = admit_binding_verification_request(
        transport(request_id=VERIFICATION_REQUEST_ID, actor="someone-else"),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    wrong_issue = admit_binding_verification_request(
        transport(request_id=VERIFICATION_REQUEST_ID, issue_number=999),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert wrong_actor["secret_dispatch_authorized"] is False
    assert wrong_actor["reason_codes"] == ["actor-not-allowed"]
    assert wrong_issue["secret_dispatch_authorized"] is False
    assert wrong_issue["reason_codes"] == ["issue-target-mismatch"]


def test_live_verification_uses_exactly_two_databases_and_one_page() -> None:
    adapter = VerificationAdapter()
    evidence = verify_live_bindings(adapter, generated_at="run:1")

    assert [call["action"] for call in adapter.calls] == [
        "get_database",
        "get_database",
        "get_page",
    ]
    assert evidence["canonical_registry"]["data_source_id"] == "canonical-data-source-current"
    assert evidence["visual_asset_library"]["data_source_id"] == "visual-data-source-current"
    assert evidence["photography_foundations"]["provider_page_id"] == PHOTOGRAPHY_FOUNDATIONS_PAGE_ID
    assert evidence["notion_writes_performed"] is False
    assert evidence["drive_writes_performed"] is False
    assert evidence["gce_invoked"] is False


class LessonsVerificationAdapter:
    def __init__(
        self,
        *,
        source_name="Current Lessons Knowledge",
        parent_id="lessons-source-current",
        returned_source_id=None,
    ):
        self.calls = []
        self.source_name = source_name
        self.parent_id = parent_id
        self.returned_source_id = returned_source_id or parent_id

    def execute(self, task):
        self.calls.append(dict(task.payload))
        if task.payload["action"] == "get_page":
            return {
                "status": "success",
                "output": {
                    "id": LESSONS_LEARNED_REFERENCE_PAGE_ID,
                    "parent": {"type": "data_source_id", "data_source_id": self.parent_id},
                    "archived": False,
                    "in_trash": False,
                },
            }
        if task.payload["action"] == "get_data_source":
            return {
                "status": "success",
                "output": {
                    "id": self.returned_source_id,
                    "name": self.source_name,
                    "archived": False,
                    "in_trash": False,
                    "properties": {},
                },
            }
        raise AssertionError(task.payload["action"])


class TeacherModelingVerificationAdapter:
    def __init__(self, *, returned_id=TEACHER_MODELING_CANDIDATE_DATA_SOURCE_ID, archived=False):
        self.calls = []
        self.returned_id = returned_id
        self.archived = archived

    def execute(self, task):
        self.calls.append(dict(task.payload))
        assert task.payload["action"] == "get_data_source"
        return {
            "status": "success",
            "output": {
                "id": self.returned_id,
                "archived": self.archived,
                "in_trash": False,
                "properties": {},
            },
        }


def test_teacher_modeling_verification_is_finite_and_read_only() -> None:
    decision = admit_binding_verification_request(
        transport(
            request_id=TEACHER_MODELING_VERIFICATION_REQUEST_ID,
            issue_number=TEACHER_MODELING_VERIFICATION_ISSUE_NUMBER,
        ),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "admitted"
    assert decision["canonical_unit_key"] == "teacher-modeling"
    assert decision["allowed_read_actions"] == ["get_data_source"]
    assert decision["secret_dispatch_authorized"] is True
    assert decision["write_allowed"] is False
    assert decision["notion_write_reachable"] is False


def test_teacher_modeling_verifier_target_migration_rejects_historical_and_unrelated_issues() -> None:
    """Only the newly approved open issue can admit this finite verifier."""
    assert TEACHER_MODELING_VERIFICATION_ISSUE_NUMBER == 2816
    for issue_number in (2756, 9999):
        decision = admit_binding_verification_request(
            transport(
                request_id=TEACHER_MODELING_VERIFICATION_REQUEST_ID,
                issue_number=issue_number,
            ),
            expected_repository=REPOSITORY,
            expected_actor=ACTOR,
        )
        assert decision["status"] == "rejected"
        assert decision["reason_codes"] == ["issue-target-mismatch"]
        assert decision["secret_dispatch_authorized"] is False


@pytest.mark.parametrize(
    ("overrides", "expected_reason"),
    [
        ({"actor": "someone-else"}, "actor-not-allowed"),
        ({"run_attempt": 2}, "run-attempt-replay"),
        ({"status": "blocked"}, "transport-not-accepted"),
        ({"reason": "wrong-reason"}, "transport-reason-mismatch"),
        ({"repository": "someone/else"}, "repository-mismatch"),
        ({"execution_authorized": True}, "transport-claims-authority"),
        ({"scheduler_invoked": True}, "transport-claims-authority"),
        ({"side_effects_performed": True}, "transport-claims-authority"),
    ],
)
def test_teacher_modeling_verifier_migration_preserves_admission_guards(
    overrides: dict[str, object], expected_reason: str
) -> None:
    decision = admit_binding_verification_request(
        transport(
            request_id=TEACHER_MODELING_VERIFICATION_REQUEST_ID,
            issue_number=2816,
            **overrides,
        ),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "rejected"
    assert decision["reason_codes"] == [expected_reason]
    assert decision["secret_dispatch_authorized"] is False
    assert decision["write_allowed"] is False
    assert decision["notion_write_reachable"] is False


def test_teacher_modeling_verifier_migration_rejects_unknown_request() -> None:
    decision = admit_binding_verification_request(
        transport(request_id="verify-unknown-binding", issue_number=2816),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "rejected"
    assert decision["reason_codes"] == ["verification-request-mismatch"]
    assert decision["secret_dispatch_authorized"] is False


def test_teacher_modeling_binding_verifies_only_fixed_candidate() -> None:
    adapter = TeacherModelingVerificationAdapter()
    evidence = verify_teacher_modeling_binding(adapter, generated_at="run:2756")
    assert adapter.calls == [{
        "action": "get_data_source",
        "data_source_id": TEACHER_MODELING_CANDIDATE_DATA_SOURCE_ID,
    }]
    assert evidence["teacher_modeling"] == {
        "data_source_id": TEACHER_MODELING_CANDIDATE_DATA_SOURCE_ID,
        "verification_state": "verified-current",
    }
    assert evidence["notion_writes_performed"] is False
    assert evidence["drive_writes_performed"] is False
    assert evidence["classroom_artifact_writes_performed"] is False
    assert evidence["gce_invoked"] is False


def test_teacher_modeling_binding_fails_closed_on_identity_or_lifecycle_mismatch() -> None:
    with pytest.raises(NotionReadRequestError, match="identity mismatch"):
        verify_teacher_modeling_binding(
            TeacherModelingVerificationAdapter(returned_id="different-source"),
            generated_at="run:2756",
        )
    with pytest.raises(NotionReadRequestError, match="archived or trashed"):
        verify_teacher_modeling_binding(
            TeacherModelingVerificationAdapter(archived=True),
            generated_at="run:2756",
        )


def test_lessons_learned_verification_is_finite_and_read_only() -> None:
    decision = admit_binding_verification_request(
        transport(
            request_id=LESSONS_LEARNED_VERIFICATION_REQUEST_ID,
            issue_number=LESSONS_LEARNED_VERIFICATION_ISSUE_NUMBER,
        ),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "admitted"
    assert decision["canonical_unit_key"] == "lessons-learned"
    assert decision["allowed_read_actions"] == ["get_page", "get_data_source"]
    assert decision["secret_dispatch_authorized"] is True
    assert decision["write_allowed"] is False
    assert decision["notion_write_reachable"] is False


def test_lessons_learned_binding_is_live_derived_from_reference_page_parent() -> None:
    adapter = LessonsVerificationAdapter()
    evidence = verify_lessons_learned_binding(adapter, generated_at="run:2854")

    assert [call["action"] for call in adapter.calls] == ["get_page", "get_data_source"]
    assert adapter.calls[0]["page_id"] == LESSONS_LEARNED_REFERENCE_PAGE_ID
    assert adapter.calls[1]["data_source_id"] == "lessons-source-current"
    assert evidence["lessons_learned"] == {
        "data_source_id": "lessons-source-current",
        "verification_state": "verified-current",
    }
    assert evidence["notion_writes_performed"] is False
    assert evidence["drive_writes_performed"] is False
    assert evidence["gce_invoked"] is False


def test_lessons_learned_binding_accepts_renamed_current_source() -> None:
    evidence = verify_lessons_learned_binding(
        LessonsVerificationAdapter(source_name="Renamed Lessons Source"),
        generated_at="run:2854",
    )

    assert evidence["lessons_learned"]["data_source_id"] == "lessons-source-current"
    assert evidence["lessons_learned"]["verification_state"] == "verified-current"


def test_lessons_learned_binding_rejects_source_identity_mismatch() -> None:
    with pytest.raises(NotionReadRequestError, match="identity mismatch"):
        verify_lessons_learned_binding(
            LessonsVerificationAdapter(returned_source_id="different-source"),
            generated_at="run:2854",
        )


def test_public_exports_resolve_after_title_contract_removal() -> None:
    missing = [
        name
        for name in binding_verification_module.__all__
        if not hasattr(binding_verification_module, name)
    ]

    assert missing == []
    assert "LESSONS_LEARNED_TITLE" not in binding_verification_module.__all__


def test_ambiguous_data_source_identity_fails_closed() -> None:
    adapter = VerificationAdapter(
        visual_sources=[
            {"id": "one", "name": "Other"},
            {"id": "two", "name": "Also Other"},
        ]
    )
    with pytest.raises(NotionReadRequestError, match="data source identity is ambiguous"):
        verify_live_bindings(adapter, generated_at="run:1")


class CandyVerificationAdapter:
    def __init__(
        self,
        results,
        *,
        title_properties=("Canonical Unit Name",),
        data_source_id="canonical-data-source-current",
    ):
        self.calls = []
        self.results = results
        self.title_properties = title_properties
        self.data_source_id = data_source_id

    def execute(self, task):
        self.calls.append(dict(task.payload))
        action = task.payload["action"]
        if action == "get_data_source":
            return {
                "status": "success",
                "output": {
                    "id": self.data_source_id,
                    "properties": {
                        **{
                            name: {"id": f"title-{index}", "type": "title"}
                            for index, name in enumerate(self.title_properties)
                        },
                        "Aliases": {"id": "aliases", "type": "rich_text"},
                    },
                },
            }
        if action == "query_data_source":
            return {
                "status": "success",
                "output": {
                    "results": self.results,
                    "has_more": False,
                    "next_cursor": None,
                },
            }
        raise AssertionError(action)



def test_candy_binding_is_discovered_by_exact_registered_title_only(staged_candy_catalog) -> None:
    adapter = CandyVerificationAdapter(
        [
            {
                "id": "33333333-3333-3333-3333-333333333333",
                "archived": False,
                "in_trash": False,
            }
        ]
    )
    evidence = verify_candy_branding_binding(
        adapter,
        canonical_registry_data_source_id="canonical-data-source-current",
        generated_at="run:2816",
    )

    assert [call["action"] for call in adapter.calls] == [
        "get_data_source",
        "query_data_source",
    ]
    schema_call, query_call = adapter.calls
    assert schema_call["data_source_id"] == "canonical-data-source-current"
    assert query_call["data_source_id"] == "canonical-data-source-current"
    assert query_call["filter"] == {
        "property": "Canonical Unit Name",
        "title": {"equals": CANDY_BRANDING_TITLE},
    }
    assert query_call["max_pages"] == 1
    assert query_call["max_results"] == 2
    assert evidence["canonical_unit"] == {
        "canonical_unit_key": "candy-branding",
        "stable_id": CANDY_BRANDING_STABLE_ID,
        "provider_page_id": "33333333-3333-3333-3333-333333333333",
        "verification_state": "verified-current",
    }
    assert evidence["notion_writes_performed"] is False
    assert evidence["drive_writes_performed"] is False
    assert evidence["gce_invoked"] is False


@pytest.mark.parametrize(
    "title_properties",
    (
        (),
        ("First Title", "Second Title"),
    ),
)
def test_candy_binding_fails_closed_when_title_schema_is_missing_or_ambiguous(title_properties, staged_candy_catalog) -> None:
    with pytest.raises(
        NotionReadRequestError,
        match="exactly one title property",
    ):
        verify_candy_branding_binding(
            CandyVerificationAdapter(
                [],
                title_properties=title_properties,
            ),
            canonical_registry_data_source_id="canonical-data-source-current",
            generated_at="run:2816",
        )


def test_candy_binding_fails_closed_on_registry_data_source_identity_mismatch(staged_candy_catalog) -> None:
    with pytest.raises(
        NotionReadRequestError,
        match="data source identity mismatch",
    ):
        verify_candy_branding_binding(
            CandyVerificationAdapter(
                [],
                data_source_id="different-data-source",
            ),
            canonical_registry_data_source_id="canonical-data-source-current",
            generated_at="run:2816",
        )


@pytest.mark.parametrize(
    "results",
    (
        [],
        [
            {"id": "one", "archived": False, "in_trash": False},
            {"id": "two", "archived": False, "in_trash": False},
        ],
    ),
)
def test_candy_binding_missing_or_ambiguous_fails_closed(results, staged_candy_catalog) -> None:
    with pytest.raises(
        NotionReadRequestError,
        match="identity is missing or ambiguous",
    ):
        verify_candy_branding_binding(
            CandyVerificationAdapter(results),
            canonical_registry_data_source_id="canonical-data-source-current",
            generated_at="run:2816",
        )


def test_candy_verification_admission_is_finite_and_read_only(staged_candy_catalog) -> None:
    decision = admit_binding_verification_request(
        transport(
            request_id=CANDY_BRANDING_VERIFICATION_REQUEST_ID,
            issue_number=CANDY_BRANDING_VERIFICATION_ISSUE_NUMBER,
        ),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "admitted"
    assert decision["canonical_unit_key"] == "candy-branding"
    assert decision["allowed_read_actions"] == ["get_data_source", "query_data_source"]
    assert decision["secret_dispatch_authorized"] is True
    assert decision["write_allowed"] is False
    assert decision["production_authorized"] is False
    assert decision["notion_write_reachable"] is False
    assert decision["gce_required"] is False


@pytest.mark.parametrize(
    ("overrides", "reason"),
    (
        ({"issue_number": 2283}, "issue-target-mismatch"),
        ({"actor": "someone-else"}, "actor-not-allowed"),
        ({"run_attempt": 2}, "run-attempt-replay"),
        ({"execution_authorized": True}, "transport-claims-authority"),
        ({"request_id": "verify-something-else"}, "verification-request-mismatch"),
    ),
)
def test_candy_verification_admission_rejects_broadened_envelopes(overrides, reason, staged_candy_catalog) -> None:
    payload = {
        "request_id": CANDY_BRANDING_VERIFICATION_REQUEST_ID,
        "issue_number": CANDY_BRANDING_VERIFICATION_ISSUE_NUMBER,
        **overrides,
    }
    decision = admit_binding_verification_request(
        transport(**payload),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "rejected"
    assert decision["reason_codes"] == [reason]
    assert decision["secret_dispatch_authorized"] is False


def test_candy_binding_archived_or_trashed_fails_closed(staged_candy_catalog) -> None:
    for state in (
        {"archived": True, "in_trash": False},
        {"archived": False, "in_trash": True},
    ):
        with pytest.raises(
            NotionReadRequestError,
            match="canonical page is archived or trashed",
        ):
            verify_candy_branding_binding(
                CandyVerificationAdapter(
                    [{"id": "33333333-3333-3333-3333-333333333333", **state}]
                ),
                canonical_registry_data_source_id="canonical-data-source-current",
                generated_at="run:2816",
            )


def test_motion_typography_reuses_general_additional_unit_verifier() -> None:
    adapter = CandyVerificationAdapter(
        [
            {
                "id": "44444444-4444-4444-4444-444444444444",
                "archived": False,
                "in_trash": False,
            }
        ]
    )

    decision = admit_binding_verification_request(
        transport(
            request_id="verify-motion-typography-binding",
            issue_number=2816,
        ),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "admitted"
    assert decision["canonical_unit_key"] == "motion-typography"
    assert decision["allowed_read_actions"] == ["get_data_source", "query_data_source"]

    evidence = verify_additional_unit_binding(
        adapter,
        canonical_unit_key="motion-typography",
        canonical_registry_data_source_id="canonical-data-source-current",
        generated_at="run:motion",
    )
    assert adapter.calls[1]["filter"] == {
        "property": "Canonical Unit Name",
        "title": {"equals": "Motion Typography"},
    }
    assert evidence["canonical_unit"] == {
        "canonical_unit_key": "motion-typography",
        "stable_id": "canonical-unit-motion-typography",
        "provider_page_id": "44444444-4444-4444-4444-444444444444",
        "verification_state": "verified-current",
    }


@pytest.mark.parametrize(
    "request_id",
    (
        "verify-photography-foundations-binding",
        "verify-unknown-unit-binding",
        "verify-candy-branding-anything",
    ),
)
def test_unregistered_or_ineligible_general_verifier_ids_fail_closed(request_id) -> None:
    decision = admit_binding_verification_request(
        transport(request_id=request_id, issue_number=2816),
        expected_repository=REPOSITORY,
        expected_actor=ACTOR,
    )
    assert decision["status"] == "rejected"
    assert decision["reason_codes"] == ["verification-request-mismatch"]
    assert decision["secret_dispatch_authorized"] is False


def test_shipped_catalog_promotes_only_freshly_verified_candy_binding() -> None:
    catalog = binding_verification_module.load_catalog()

    candy = catalog.canonical_unit("candy-branding")
    assert candy is not None
    assert candy.provider_page_id == "3907ac78-3131-8132-8f84-f9fd633acba5"
    assert candy.verification_state == "verified-current"
    assert candy.dispatchable is True

    motion = catalog.canonical_unit("motion-typography")
    assert motion is not None
    assert motion.provider_page_id is None
    assert motion.verification_state == "unverified"
    assert motion.dispatchable is False


def test_binding_verification_workflow_routes_only_finite_verifier_ids() -> None:
    assert BINDING_VERIFICATION_REQUEST_IDS == (
        VERIFICATION_REQUEST_ID,
        LESSONS_LEARNED_VERIFICATION_REQUEST_ID,
        "verify-ll-87-current-revision",
        "verify-ll-93-current-revision",
        TEACHER_MODELING_VERIFICATION_REQUEST_ID,
        "verify-motion-typography-binding",
    )
    assert CANDY_BRANDING_VERIFICATION_REQUEST_ID not in BINDING_VERIFICATION_REQUEST_IDS
    workflow = (
        Path(__file__).resolve().parents[2]
        / ".github"
        / "workflows"
        / "agent-os-notion-read.yml"
    ).read_text(encoding="utf-8")
    assert "BINDING_VERIFICATION_REQUEST_IDS" in workflow
    assert (
        'transport.get("notion_read_request_id_or_none") '
        "in BINDING_VERIFICATION_REQUEST_IDS"
    ) in workflow
    assert (
        'decision.get("request_id") in BINDING_VERIFICATION_REQUEST_IDS'
        in workflow
    )


def test_candy_cli_uses_existing_adapter_and_verified_registry_source(tmp_path, monkeypatch, staged_candy_catalog) -> None:
    canonical_source = binding_verification_module.load_catalog().source("canonical-unit")
    assert canonical_source is not None
    assert canonical_source.data_source_id is not None

    adapter = CandyVerificationAdapter(
        [
            {
                "id": "33333333-3333-3333-3333-333333333333",
                "archived": False,
                "in_trash": False,
            }
        ],
        data_source_id=canonical_source.data_source_id,
    )
    monkeypatch.setattr(binding_verification_module, "new_read_adapter", lambda: adapter)
    transport_path = tmp_path / "transport.json"
    transport_path.write_text(
        json.dumps(
            transport(
                request_id=CANDY_BRANDING_VERIFICATION_REQUEST_ID,
                issue_number=CANDY_BRANDING_VERIFICATION_ISSUE_NUMBER,
            )
        ),
        encoding="utf-8",
    )
    output_path = tmp_path / "result.json"

    exit_code = binding_verification_module.main(
        [
            "--transport",
            str(transport_path),
            "--repository",
            REPOSITORY,
            "--allowed-actor",
            ACTOR,
            "--generated-at",
            "run:2816",
            "--output",
            str(output_path),
        ]
    )

    assert exit_code == 0
    evidence = json.loads(output_path.read_text(encoding="utf-8"))
    assert evidence["admission"]["status"] == "admitted"
    assert evidence["dispatch_status"] == "completed"
    assert evidence["canonical_unit"]["canonical_unit_key"] == "candy-branding"
    assert evidence["canonical_unit"]["provider_page_id"] == (
        "33333333-3333-3333-3333-333333333333"
    )
    assert [call["action"] for call in adapter.calls] == [
        "get_data_source",
        "query_data_source",
    ]
    assert evidence["notion_writes_performed"] is False
    assert evidence["drive_writes_performed"] is False
    assert evidence["classroom_artifact_writes_performed"] is False
    assert evidence["gce_invoked"] is False


REVISION = "2026-10-06T23:07:00.000Z"
ANCHOR = "3c67ac78-3131-8130-94dd-da66213ca42b"
SOURCE = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
PAGE = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


class ReviewedAdapter:
    def __init__(self, number=93, *, missing=False, duplicate=False,
                 archived=False, wrong_parent=False, schema_mismatch=False,
                 revision=REVISION, surface=False, source_link=None):
        self.calls = []
        self.number = number
        self.missing = missing
        self.duplicate = duplicate
        self.archived = archived
        self.wrong_parent = wrong_parent
        self.schema_mismatch = schema_mismatch
        self.revision = revision
        self.surface = surface
        self.source_link = source_link

    def execute(self, task):
        call = dict(task.payload)
        self.calls.append(call)
        action = call["action"]
        if action == "get_page":
            if call["page_id"] == ANCHOR:
                output = {"id": ANCHOR, "archived": False,
                          "parent": {"data_source_id": SOURCE}}
            else:
                output = {"id": PAGE, "archived": self.archived,
                          "last_edited_time": self.revision,
                          "parent": {"type": "data_source_id",
                                     "data_source_id": PAGE if self.wrong_parent else SOURCE},
                          "properties": {
                              "Lesson ID": {"type": "unique_id", "unique_id": {"number": self.number, "prefix": "LL"}},
                              "Status": {"type": "select", "select": None},
                              "Surface Before Work?": {"type": "checkbox", "checkbox": self.surface},
                              "Source Link": {"type": "url", "url": self.source_link},
                              "Lesson Learned": {"type": "title", "title": [{"plain_text": "SECRET GUIDANCE"}]},
                          }}
        elif action == "get_data_source":
            types = {"Lesson ID": "unique_id", "Status": "select",
                     "Surface Before Work?": "checkbox", "Source Link": "url",
                     "Lesson Learned": "title", "What Happened": "rich_text",
                     "What To Do Next Time": "rich_text", "Guardrail": "rich_text",
                     "Area": "select", "Learning Type": "select", "Applies To": "multi_select"}
            if self.schema_mismatch:
                types["Surface Before Work?"] = "rich_text"
            output = {"id": SOURCE, "archived": False,
                      "properties": {k: {"type": v} for k, v in types.items()}}
        elif action == "query_data_source":
            rows = [] if self.missing else [{
                "id": PAGE, "archived": self.archived,
                "last_edited_time": self.revision,
                "parent": {"type": "data_source_id", "data_source_id": PAGE if self.wrong_parent else SOURCE},
                "properties": {"Lesson ID": {"type": "unique_id", "unique_id": {"number": self.number, "prefix": "LL"}}},
            }]
            if self.duplicate:
                rows.append({"id": "cccccccc-cccc-cccc-cccc-cccccccccccc"})
            output = {"results": rows, "has_more": False}
        else:
            raise AssertionError("write method reached: " + action)
        return {"status": "success", "output": output}


@pytest.mark.parametrize("number", [87, 93])
def test_reviewed_lesson_inspection_reuses_implementation(number):
    adapter = ReviewedAdapter(number, surface=False)
    result = verify_reviewed_lesson_revision(
        adapter, request_id=f"verify-ll-{number}-current-revision",
        generated_at="run:test")
    assert result["lesson"]["lesson_id"] == f"LL-{number}"
    assert result["lesson"]["source_revision"] == REVISION
    assert result["lesson"]["surface_before_work"] is False
    assert [c["action"] for c in adapter.calls] == [
        "get_page", "get_data_source", "query_data_source", "get_page"]
    assert "SECRET GUIDANCE" not in json.dumps(result)
    assert result["notion_writes_performed"] is False


def test_unapproved_catalogue_entry_cannot_grant_new_read_request(monkeypatch):
    from types import MappingProxyType
    from scripts.agent_os_notion_lessons_write import catalog
    from scripts.agent_os_notion_read_request import binding_verification as bv
    entries = dict(catalog.LESSONS)
    entries["synthetic-reviewed"] = MappingProxyType({
        "target_lesson_id": "LL-123",
        "properties": MappingProxyType({"Guardrail": "Synthetic"}),
    })
    monkeypatch.setattr(catalog, "LESSONS", MappingProxyType(entries))
    assert "verify-ll-123-current-revision" not in bv._binding_verification_request_ids()
    result = bv.admit_binding_verification_request(
        transport(request_id="verify-ll-123-current-revision", issue_number=3418),
        expected_repository=REPOSITORY, expected_actor=ACTOR,
    )
    assert result["status"] == "rejected"


def test_removed_approved_target_cannot_grant_stale_read_request(monkeypatch):
    from types import MappingProxyType
    from scripts.agent_os_notion_lessons_write import catalog
    from scripts.agent_os_notion_read_request import binding_verification as bv
    entries = {
        key: entry for key, entry in catalog.LESSONS.items()
        if entry["target_lesson_id"] != "LL-93"
    }
    monkeypatch.setattr(catalog, "LESSONS", MappingProxyType(entries))
    with pytest.raises(NotionReadRequestError, match="approved lesson inspection target unavailable"):
        bv._reviewed_inspection_requests()


@pytest.mark.parametrize("issue", [1, 3417, 3418])
def test_reviewed_inspection_admits_ordinary_issue(issue):
    decision = admit_binding_verification_request(
        transport(request_id="verify-ll-93-current-revision", issue_number=issue),
        expected_repository=REPOSITORY, expected_actor=ACTOR)
    assert decision["status"] == "admitted"
    assert decision["write_allowed"] is False
    assert decision["notion_write_reachable"] is False


@pytest.mark.parametrize("request_id", ["verify-ll-91-current-revision", "verify-ll-67-current-revision"])
def test_unreviewed_lesson_refused(request_id):
    decision = admit_binding_verification_request(
        transport(request_id=request_id, issue_number=3418),
        expected_repository=REPOSITORY, expected_actor=ACTOR)
    assert decision["status"] == "rejected"


@pytest.mark.parametrize("kwargs,match", [
    ({"missing": True}, "reviewed-lesson-missing"),
    ({"duplicate": True}, "ambiguous-lesson"),
    ({"archived": True}, "inactive-page"),
    ({"wrong_parent": True}, "page-destination-mismatch"),
    ({"schema_mismatch": True}, "live-schema-drift"),
    ({"revision": ""}, "page-revision-required"),
    ({"revision": "not-a-timestamp"}, "writer-incompatible-revision"),
    ({"number": 87}, "query-identity-mismatch"),
])
def test_reviewed_inspection_fails_closed(kwargs, match):
    with pytest.raises(NotionReadRequestError, match=match):
        verify_reviewed_lesson_revision(
            ReviewedAdapter(**kwargs), request_id="verify-ll-93-current-revision",
            generated_at="test")


@pytest.mark.parametrize("source_link,present,format_valid", [
    (None, False, False),
    ("https://example.com/anything", True, False),
    ("https://github.com/Blummer92/agent-os/issues/3305", True, True),
])
def test_reviewed_lesson_source_link_format_is_not_provenance(source_link, present, format_valid):
    result = verify_reviewed_lesson_revision(
        ReviewedAdapter(93, source_link=source_link),
        request_id="verify-ll-93-current-revision", generated_at="test")
    assert result["lesson"]["source_link_present"] is present
    assert result["lesson"]["source_link_format_valid"] is format_valid
    if source_link is not None:
        assert source_link not in json.dumps(result)
    assert result["notion_writes_performed"] is False


def test_transport_reader_uses_one_bounded_regular_file_snapshot(tmp_path):
    path = tmp_path / "transport.json"
    path.write_text('{"status":"accepted"}', encoding="utf-8")
    assert binding_verification_module._read_transport(path) == {"status": "accepted"}


def test_transport_reader_refuses_symlink_even_to_valid_json(tmp_path):
    source = tmp_path / "valid.json"
    source.write_text('{"status":"accepted"}', encoding="utf-8")
    link = tmp_path / "untrusted.json"
    link.symlink_to(source)
    with pytest.raises(NotionReadRequestError, match="transport evidence unavailable"):
        binding_verification_module._read_transport(link)


def test_transport_reader_refuses_oversized_file_and_malformed_json(tmp_path):
    from scripts.agent_os_notion_read_request.runner import MAX_TRANSPORT_BYTES

    path = tmp_path / "transport.json"
    path.write_bytes(b" " * (MAX_TRANSPORT_BYTES + 1))
    with pytest.raises(NotionReadRequestError, match="byte bound"):
        binding_verification_module._read_transport(path)
    path.write_text('{"incomplete":', encoding="utf-8")
    with pytest.raises(NotionReadRequestError, match="malformed"):
        binding_verification_module._read_transport(path)


def test_transport_reader_refuses_nonregular_fifo_without_blocking(tmp_path):
    import os

    path = tmp_path / "untrusted.fifo"
    os.mkfifo(path)
    with pytest.raises(NotionReadRequestError, match="not a regular file"):
        binding_verification_module._read_transport(path)
