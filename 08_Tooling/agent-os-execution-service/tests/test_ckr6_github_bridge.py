from __future__ import annotations

import json
from contextlib import nullcontext
import re
import tomllib
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge


def payload(**changes):
    value = {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 2851,
        "task_reference": "issue:#2851",
        "ecosystem_hints": ["python"],
        "language_hints": ["python"],
        "library_hints": [],
        "capability_keywords": ["ckr6"],
        "target_path_hints": ["08_Tooling/agent-os-execution-service"],
        "canonical_rule_refs": ["#2851"],
        "known_knowledge_refs": [],
        "specialized_knowledge_required": False,
    }
    value.update(changes)
    return value


def event(envelope=None, **changes):
    body = bridge.COMMAND_PREFIX + json.dumps(envelope or payload())
    value = {
        "repository": {"full_name": "Blummer92/agent-os"},
        "issue": {"number": 2851},
        "comment": {"body": body, "user": {"login": "Blummer92"}},
    }
    value.update(changes)
    return value


def test_event_parser_binds_repo_issue_actor_and_strict_json_envelope():
    result = bridge.envelope_from_event(
        event(), expected_repository="Blummer92/agent-os", allowed_actor="Blummer92"
    )
    assert result.operation == "issue-start"
    assert result.issue_number == 2851
    assert result.specialized_knowledge_required is False
    assert result.target_kind == "issue"


def _pr_event(envelope=None, **changes):
    """Top-level PR Conversation comment: issue_comment event whose issue
    record carries a "pull_request" mapping; the event number is the PR."""
    value = event(envelope)
    value["issue"] = {
        "number": 2851,
        "pull_request": {
            "url": "https://api.github.com/repos/Blummer92/agent-os/pulls/2851"
        },
    }
    value.update(changes)
    return value


def test_event_parser_accepts_top_level_pr_conversation_comment():
    result = bridge.envelope_from_event(
        _pr_event(), expected_repository="Blummer92/agent-os", allowed_actor="Blummer92"
    )
    assert result.operation == "issue-start"
    assert result.issue_number == 2851
    assert result.target_kind == "pr"


def test_event_parser_accepts_failed_repair_on_pr_conversation():
    envelope = payload(
        operation="failed-repair",
        attempt_id="attempt-42",
        failed_hypothesis="first repair failed",
        result_summary="CI still red",
        repair_context="failed-pr-repair",
    )
    result = bridge.envelope_from_event(
        _pr_event(envelope),
        expected_repository="Blummer92/agent-os",
        allowed_actor="Blummer92",
    )
    assert result.operation == "failed-repair"
    assert result.attempt_id == "attempt-42"
    assert result.target_kind == "pr"


@pytest.mark.parametrize("bad_pull_request", ["https://example.invalid/pr", 123, True])
def test_event_parser_rejects_malformed_pull_request_value(bad_pull_request):
    bad = _pr_event()
    bad["issue"] = {"number": 2851, "pull_request": bad_pull_request}
    with pytest.raises(ValueError, match="CKR6 ingress accepts issue comments only"):
        bridge.envelope_from_event(
            bad, expected_repository="Blummer92/agent-os", allowed_actor="Blummer92"
        )


@pytest.mark.parametrize(
    "bad",
    [
        _pr_event(
            comment={"body": "/agent-os ckr6 {}", "user": {"login": "SomebodyElse"}}
        ),
        _pr_event(
            {
                "operation": "issue-start",
                "repository": "Other/repo",
                "issue_number": 2851,
                "task_reference": "issue:#2851",
            }
        ),
        _pr_event(payload(issue_number=9999)),
    ],
)
def test_event_parser_rejects_mismatched_pr_comment(bad):
    with pytest.raises(ValueError):
        bridge.envelope_from_event(
            bad, expected_repository="Blummer92/agent-os", allowed_actor="Blummer92"
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"unexpected": True},
        {"repository": "Other/repo"},
        {"issue_number": 1},
    ],
)
def test_event_parser_fails_closed_on_unknown_or_mismatched_input(bad):
    envelope = payload(**bad)
    with pytest.raises(ValueError):
        bridge.envelope_from_event(
            event(envelope),
            expected_repository="Blummer92/agent-os",
            allowed_actor="Blummer92",
        )


def test_issue_start_opt_out_still_reads_complete_canonical_snapshot(monkeypatch):
    envelope = bridge.parse_envelope(payload(specialized_knowledge_required=False))
    classification = bridge.classify_envelope(envelope)
    assert classification["retrieval_required"] is True
    assert classification["notion_read_performed"] is False

    reads = []
    monkeypatch.setattr(
        bridge,
        "resolve_lesson_read_route",
        lambda: type("Route", (), {"execute_read": staticmethod(
            lambda query: reads.append(query) or {"results": [], "has_more": False}
        )})(),
    )
    executed = bridge.execute_envelope(envelope, retrieval_required=False)
    assert reads
    assert executed["status"] == "not-needed"
    assert executed["selected_lesson_ids"] == []
    assert executed["retrieval_required"] is True
    assert executed["notion_read_performed"] is True
    assert executed["side_effects_performed"] is False


def test_3032_issue_start_projects_bounded_rejected_candidate_provenance(monkeypatch):
    envelope = bridge.parse_envelope(payload(specialized_knowledge_required=True))
    monkeypatch.setattr(
        bridge,
        "resolve_lesson_read_route",
        lambda: type("Route", (), {"execute_read": lambda query: {"results": []}})(),
    )
    monkeypatch.setattr(
        bridge,
        "activate_issue_start_lesson_preflight",
        lambda **kwargs: {
            "lesson_retrieval_status": "manual-review",
            "selection_reason_codes": ["unverifiable-relevant-candidate"],
            "selected_lesson_ids": [],
            "selected_lessons": [],
            "materiality_source": "caller-asserted-material",
            "canonical_github_refs": [],
            "rejected_candidate_provenance": [{
                "lesson_id": "LL-42",
                "source_revision": "2026-09-29T12:00:00Z",
                "currentness": "unverifiable",
                "provenance": "canonical-github-ref-missing-or-rejected",
            }],
            "handoff_projection": {
                "known_facts": ["coding-knowledge-sufficiency:manual-review"],
                "prior_decisions": [],
                "allowed_inspect_first": [],
                "stop_conditions": ["coding-knowledge:unverifiable-relevant-candidate"],
            },
            "substantial_hypothesis_admissible": False,
        },
    )
    result = bridge.execute_envelope(envelope, retrieval_required=True)
    assert result["rejected_candidate_provenance"] == [{
        "lesson_id": "LL-42",
        "source_revision": "2026-09-29T12:00:00Z",
        "currentness": "unverifiable",
        "provenance": "canonical-github-ref-missing-or-rejected",
    }]
    assert result["mutation_admissible"] is False
    assert result["side_effects_performed"] is False


def test_3032_issue_start_carries_provider_failure_detail_in_ckr6_reason_codes(monkeypatch):
    # #3032: the full CKR6 call graph (bridge -> route -> canonical reader ->
    # preflight -> orchestration) must project the actual provider cause in the
    # bounded result instead of only the generic unavailable reason.
    from agent_os_execution_service.lesson_reader_composition import (
        resolve_lesson_read_route,
    )

    class RaisingAdapter:
        def execute(self, task):
            raise RuntimeError("Notion API returned HTTP 403: Forbidden")

    route = resolve_lesson_read_route(
        data_source_id="2dfd0def-fa42-4c61-992e-c977a1fcaaf4",
        adapter=RaisingAdapter(),
    )
    assert route.execute_read is not None
    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: route)
    envelope = bridge.parse_envelope(payload(specialized_knowledge_required=True))
    result = bridge.execute_envelope(envelope, retrieval_required=True)

    assert result["status"] == "insufficient"
    assert "lesson-retrieval-unavailable-specialized-knowledge-required" in result["reason_codes"]
    assert "notion-http-403" in result["reason_codes"]
    assert result["mutation_admissible"] is False
    assert result["side_effects_performed"] is False


def test_failed_repair_rejects_unsupported_repair_context_at_ingress():
    with pytest.raises(ValueError, match="repair_context must be failed-pr-repair or ci-diagnosis"):
        bridge.parse_envelope(
            payload(
                operation="failed-repair",
                attempt_id="attempt-1",
                failed_hypothesis="bounded hypothesis",
                result_summary="bounded result",
                repair_context="failed-ci-diagnosis",
            )
        )


@pytest.mark.parametrize("repair_context", ["failed-pr-repair", "ci-diagnosis"])
def test_failed_repair_accepts_supported_repair_contexts(repair_context):
    envelope = bridge.parse_envelope(
        payload(
            operation="failed-repair",
            attempt_id="attempt-1",
            failed_hypothesis="bounded hypothesis",
            result_summary="bounded result",
            repair_context=repair_context,
        )
    )
    assert envelope.repair_context == repair_context


def test_failed_repair_uses_existing_repair_context_to_force_material_retrieval():
    envelope = bridge.parse_envelope(
        payload(
            operation="failed-repair",
            specialized_knowledge_required=None,
            # Sparse signals: CKR2 alone would report not-needed, so only the
            # repair context can make retrieval material.
            ecosystem_hints=[],
            language_hints=[],
            capability_keywords=[],
            target_path_hints=[],
            attempt_id="attempt-1",
            failed_hypothesis="label convergence was already complete",
            result_summary="refresh still reported blocked",
            repair_context="failed-pr-repair",
        )
    )
    result = bridge.classify_envelope(envelope)
    assert result["retrieval_required"] is True
    assert "failed-pr-repair" in result["reason_codes"][0]


def test_explicit_failed_repair_opt_out_is_transported_not_reclassified():
    envelope = bridge.parse_envelope(
        payload(
            operation="failed-repair",
            specialized_knowledge_required=False,
            attempt_id="attempt-1",
            failed_hypothesis="bounded hypothesis",
            result_summary="bounded result",
            repair_context="failed-pr-repair",
        )
    )
    assert bridge.classify_envelope(envelope)["retrieval_required"] is True


@pytest.mark.parametrize(
    ("status", "retry_outcome", "lesson_disposition", "admissible", "needs_reader"),
    [
        ("sufficient", "consumed", "sufficient", True, True),
        ("insufficient", "unavailable-or-failed", "insufficient", False, True),
        ("manual-review", "unavailable-or-failed", "manual-review", False, True),
        ("not-needed", "not-material", "not-needed", False, True),
    ],
)
def test_2851_failed_repair_diagnostics_survive_bounded_result_postback(
    monkeypatch, status, retry_outcome, lesson_disposition, admissible, needs_reader
):
    # The bridge is transport only: it must not infer either diagnostic
    # or convert a retry disposition into GitHub/write/merge authority.
    envelope = bridge.parse_envelope(
        payload(
            operation="failed-repair",
            attempt_id="attempt-2851",
            failed_hypothesis="prior repair returned only coarse reason codes",
            result_summary="canonical retry diagnostic was lost at postback",
            repair_context="failed-pr-repair",
        )
    )
    canonical = {
        "attempt_id": "attempt-2851",
        "lesson_retrieval_status": status,
        "retry_reentry_outcome": retry_outcome,
        "lesson_disposition": lesson_disposition,
        "reason_codes": ["canonical-retry-reason"],
        "selected_lesson_ids": [],
        "selected_lessons": [],
        "canonical_github_refs": ["#2851"],
        "handoff_projection": {
            "known_facts": ["coding-knowledge-sufficiency:" + status],
            "prior_decisions": [],
            "allowed_inspect_first": [],
            "stop_conditions": [],
        },
        "mutation_admissible": admissible,
        "blocking_attempt_id": None if admissible else "attempt-2851",
    }
    monkeypatch.setattr(bridge, "activate_agent_os_failed_repair", lambda **kwargs: canonical)
    if needs_reader:
        monkeypatch.setattr(
            bridge,
            "resolve_lesson_read_route",
            lambda: type("Route", (), {"execute_read": lambda query: {"results": []}})(),
        )
    else:
        monkeypatch.setattr(
            bridge,
            "resolve_lesson_read_route",
            lambda: (_ for _ in ()).throw(AssertionError("zero-read path must not resolve")),
        )
    result = bridge.execute_envelope(envelope, retrieval_required=needs_reader)
    assert result["status"] == status
    assert result["retry_reentry_outcome"] == retry_outcome
    assert result["lesson_disposition"] == lesson_disposition
    assert result["mutation_admissible"] is admissible
    assert result["reason_codes"] == ["canonical-retry-reason"]
    body = bridge.serialize_ckr6_result_comment(result, request_comment_id=2851001)
    parsed = bridge.parse_ckr6_result_comment(body)
    assert parsed["retry_reentry_outcome"] == retry_outcome
    assert parsed["lesson_disposition"] == lesson_disposition
    assert parsed["status"] == status
    assert parsed["mutation_admissible"] is admissible
    assert parsed["request_comment_id"] == 2851001
    assert not body.startswith(bridge.COMMAND_PREFIX)
    for flag in (
        "execution_authorized", "github_writes_authorized", "merge_authorized",
        "closure_authorized", "side_effects_performed",
    ):
        assert parsed[flag] is False


def test_retrieval_required_fails_closed_when_canonical_route_is_unbound(monkeypatch):
    class Route:
        execute_read = None
        reason_code = "connector-surface-unavailable"

    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: Route())
    envelope = bridge.parse_envelope(payload(specialized_knowledge_required=True))
    result = bridge.execute_envelope(envelope, retrieval_required=True)
    assert result["status"] == "manual-review"
    assert result["reason_codes"] == ["connector-surface-unavailable"]
    assert result["execution_authorized"] is False
    assert result["github_writes_authorized"] is False


def _local_runtime_closure(root: Path) -> set[str]:
    """Repository-relative project paths of every first-party distribution the
    execution service needs, derived from the declared ``pyproject.toml``
    dependencies so a newly declared local distribution (#3197, #3502) cannot
    be missed by a hand-maintained list."""
    def canonical(name: str) -> str:
        return re.sub(r"[-_.]+", "-", name).lower()

    excluded = {"06_Archive", "03_Templates", "node_modules", "build", "dist", ".venv", "venv", ".git"}
    projects: dict[str, tuple[str, list[str]]] = {}
    for path in root.rglob("pyproject.toml"):
        relative = path.parent.relative_to(root)
        if excluded & set(relative.parts):
            continue
        project = tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})
        if project.get("name"):
            projects[canonical(project["name"])] = (relative.as_posix(), list(project.get("dependencies", [])))
    closure: set[str] = set()
    pending = [canonical("agent-os-execution-service")]
    while pending:
        location, requirements = projects[pending.pop()]
        if location in closure:
            continue
        closure.add(location)
        for requirement in requirements:
            name = canonical(re.match(r"[A-Za-z0-9._-]+", requirement).group(0))
            if name in projects:
                pending.append(name)
    return closure


def test_workflow_installs_repository_local_agent_os_runtime_graph_before_ckr6():
    root = Path(__file__).resolve().parents[3]
    text = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    local_projects = _local_runtime_closure(root)
    assert {"08_Tooling/workflow-scheduler", "08_Tooling/agent-os-execution-service"} <= local_projects
    install_blocks = text.split("- name: Install existing Agent OS runtime")[1:]
    assert len(install_blocks) == 2
    for block in install_blocks:
        bounded = block.split("\n\n", 1)[0]
        installed = set(re.findall(r"^\s*-e\s+(\S+?)\s*\\?$", bounded, re.MULTILINE))
        assert local_projects <= installed, sorted(local_projects - installed)
        assert bounded.index("reusable-capability-registry") < bounded.index("workflow-scheduler")
        assert bounded.index("agent-memory-context-manager") < bounded.index("agent-os-execution-service")
        assert bounded.index("workflow-scheduler") < bounded.index("agent-os-execution-service")
    assert "pip install -e 08_Tooling/agent-os-execution-service" not in text

def test_workflow_keeps_secret_post_classification_and_avoids_gce():
    root = Path(__file__).resolve().parents[3]
    text = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in text
    assert "id-token: write" not in text
    assert "gcloud" not in text.lower()
    assert "NOTION_TOKEN: ${{ secrets.NOTION_TOKEN }}" in text
    assert "needs.classify.outputs.retrieval_required == 'true'" in text
    assert text.index("needs.classify.outputs.retrieval_required == 'true'") < text.index(
        "NOTION_TOKEN: ${{ secrets.NOTION_TOKEN }}"
    )
    assert "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID: ${{ vars.AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID }}" in text


def test_2984_bridge_contract_distinguishes_transport_from_retrieval_activation() -> None:
    root = Path(__file__).resolve().parents[3]
    contract = (root / "08_Tooling/agent-os-execution-service/CKR6_GITHUB_BRIDGE.md").read_text(encoding="utf-8")
    for phrase in (
        "merged/callable transport is not evidence",
        "retrieval-required CKR6 path is usable",
        "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID",
        "finite retrieval-required canary",
        "activation incomplete / binding pending",
        "do not guess a source identity",
        "#2854 as the binding owner",
    ):
        assert phrase in contract


def _result(**changes):
    value = {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 2851,
        "status": "not-needed",
        "reason_codes": ["knowledge-not-needed"],
        "selected_lesson_ids": [],
        "canonical_github_refs": [],
        "handoff_projection": {
            "known_facts": ["coding-knowledge-sufficiency:not-needed"],
            "prior_decisions": [],
            "allowed_inspect_first": [],
            "stop_conditions": [],
        },
        "substantial_hypothesis_admissible": True,
        "mutation_admissible": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }
    value.update(changes)
    return value


def test_2851_result_comment_serializes_marker_plus_canonical_json():
    body = bridge.serialize_ckr6_result_comment(_result(), request_comment_id=777)
    assert body.startswith(bridge.CKR6_RESULT_MARKER + "\n")
    assert body.count("\n") == 1
    parsed = bridge.parse_ckr6_result_comment(body)
    assert parsed["status"] == "not-needed"
    assert parsed["request_comment_id"] == 777
    assert parsed["substantial_hypothesis_admissible"] is True
    assert parsed["handoff_projection"]["known_facts"] == [
        "coding-knowledge-sufficiency:not-needed"
    ]


def test_2851_result_comment_never_starts_with_command_prefix():
    # The postback must not retrigger the ingress workflow.
    body = bridge.serialize_ckr6_result_comment(_result(), request_comment_id=1)
    assert not body.startswith(bridge.COMMAND_PREFIX)
    assert bridge.COMMAND_PREFIX not in body.split("\n")[0]


def test_2851_result_comment_rejects_unexpected_fields():
    with pytest.raises(ValueError):
        bridge.serialize_ckr6_result_comment(
            _result(surprise_field=True), request_comment_id=1
        )


@pytest.mark.parametrize(
    "bad",
    [
        "no marker at all",
        bridge.CKR6_RESULT_MARKER + "\n" + '{"a":1}\n' + '{"b":2}',
        bridge.CKR6_RESULT_MARKER + "\nnot json",
    ],
)
def test_2851_result_comment_parse_rejects_non_canonical(bad):
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(bad)


def test_2851_execute_envelope_carries_handoff_projection(monkeypatch):
    # The host-consumable projection must reflect a completed actual read.
    reads = []
    monkeypatch.setattr(
        bridge,
        "resolve_lesson_read_route",
        lambda: type("Route", (), {"execute_read": staticmethod(
            lambda query: reads.append(query) or {"results": [], "has_more": False}
        )})(),
    )
    envelope = bridge.parse_envelope(payload(specialized_knowledge_required=False))
    result = bridge.execute_envelope(envelope, retrieval_required=False)
    assert reads
    assert result["status"] == "not-needed"
    assert result["notion_read_performed"] is True
    facts = result["handoff_projection"]["known_facts"]
    assert "coding-knowledge-sufficiency:not-needed" in facts
    assert "coding-knowledge-materiality:independent-assessment-required" in facts
    assert "coding-knowledge-selection-basis:no-relevant-signal" in facts
    assert result["side_effects_performed"] is False


def _postback_event():
    return {
        "repository": {"full_name": "Blummer92/agent-os"},
        "issue": {"number": 2851},
        "comment": {"id": 777, "body": "ignored", "user": {"login": "Blummer92"}},
    }


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self, size=-1):
        data = json.dumps(self._payload).encode("utf-8")
        return data if size is None or size < 0 else data[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_2851_postback_posts_bounded_comment_to_originating_issue(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=30):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))["body"]
        captured["auth"] = request.headers.get("Authorization")
        return _FakeResponse({"id": 888})

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    posted = bridge.postback_result_comment(
        event=_postback_event(),
        repository="Blummer92/agent-os",
        result=_result(),
        api_url="https://api.github.com",
        token="token-value",
    )
    assert captured["url"] == (
        "https://api.github.com/repos/Blummer92/agent-os/issues/2851/comments"
    )
    assert captured["url"].startswith("https://")
    assert captured["auth"] == "Bearer token-value"
    assert "token-value" not in captured["body"]
    parsed = bridge.parse_ckr6_result_comment(captured["body"])
    assert parsed["request_comment_id"] == 777
    assert posted["posted_comment_id"] == 888
    assert posted["result_status"] == "not-needed"


def test_2851_postback_falls_back_to_manual_review_when_result_missing(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=30):
        captured["body"] = json.loads(request.data.decode("utf-8"))["body"]
        return _FakeResponse({"id": 889})

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    posted = bridge.postback_result_comment(
        event=_postback_event(),
        repository="Blummer92/agent-os",
        result=None,
        api_url="https://api.github.com",
        token="token-value",
    )
    parsed = bridge.parse_ckr6_result_comment(captured["body"])
    assert parsed["status"] == "manual-review"
    assert parsed["reason_codes"] == ["ckr6-result-unavailable"]
    assert parsed["substantial_hypothesis_admissible"] is False
    assert parsed["execution_authorized"] is False
    assert posted["result_status"] == "manual-review"


def test_2851_postback_fails_closed_on_transport_error(monkeypatch):
    def fake_urlopen(request, timeout=30):
        raise OSError("connection refused")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError):
        bridge.postback_result_comment(
            event=_postback_event(),
            repository="Blummer92/agent-os",
            result=_result(),
            api_url="https://api.github.com",
            token="token-value",
        )


# --- #3951 post-merge live failure: diagnosable, sanitized 403s ----------


def _http_403(
    *,
    message="Resource not accessible by integration",
    accepted="pull-requests=write",
    request_id="E7A1:2B3C:4D5E:6F70",
):
    import email.message
    import io
    import urllib.error

    headers = email.message.Message()
    headers["X-Accepted-GitHub-Permissions"] = accepted
    headers["X-GitHub-Request-Id"] = request_id
    body = json.dumps(
        {
            "message": message,
            "documentation_url": "https://docs.github.com/rest/issues/comments#create-an-issue-comment",
        }
    ).encode("utf-8")
    return urllib.error.HTTPError(
        "https://api.github.com/repos/Blummer92/agent-os/issues/3951/comments",
        403,
        "Forbidden",
        headers,
        io.BytesIO(body),
    )


def test_3951_postback_403_surfaces_sanitized_diagnostics(monkeypatch):
    # Live defect (run 43340181423, 2026-11-13): the first PR-conversation
    # postback failed with a bare "HTTP Error 403: Forbidden" and the
    # refusal was undiagnosable from the log. The transport must surface
    # the status, GitHub's message field, and the accepted-permissions and
    # request-id headers - and must never leak the token.
    def fake_urlopen(request, timeout=30):
        raise _http_403()

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError) as excinfo:
        bridge.postback_result_comment(
            event=_postback_event(),
            repository="Blummer92/agent-os",
            result=_result(),
            api_url="https://api.github.com",
            token="token-value",
        )
    detail = str(excinfo.value)
    assert "HTTP 403" in detail
    assert "Resource not accessible by integration" in detail
    assert "x-accepted-github-permissions='pull-requests=write'" in detail
    assert "x-github-request-id='E7A1:2B3C:4D5E:6F70'" in detail
    assert "documentation_url" not in detail
    assert "token-value" not in detail


def test_3951_postback_diagnostics_redact_token_shaped_echoes(monkeypatch):
    # The surfaced GitHub message/header fields are GitHub-authored, but a
    # reflecting server could echo caller-supplied text. The exact credential
    # and token-shaped substrings must be redacted before logging.
    def fake_urlopen(request, timeout=30):
        raise _http_403(
            message="refused for credential token-value and ghp_a1b2c3d4e5f60708 echo",
            request_id="req-ghp_zzyyxxwwvvuuttss twelve",
        )

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError) as excinfo:
        bridge.postback_result_comment(
            event=_postback_event(),
            repository="Blummer92/agent-os",
            result=_result(),
            api_url="https://api.github.com",
            token="token-value",
        )
    detail = str(excinfo.value)
    assert detail.count("[redacted]") == 3
    assert "token-value" not in detail
    assert "ghp_a1b2c3d4e5f60708" not in detail
    assert "ghp_zzyyxxwwvvuuttss" not in detail


def test_3951_postback_diagnostics_never_parse_oversized_body(monkeypatch):
    # The response body is read with a hard bound: an oversized body is not
    # consumed unboundedly and its message field is never surfaced.
    import email.message
    import io
    import urllib.error

    def fake_urlopen(request, timeout=30):
        headers = email.message.Message()
        headers["X-GitHub-Request-Id"] = "A1B2:0001"
        body = json.dumps({"message": "x" * 20000}).encode("utf-8")
        raise urllib.error.HTTPError(
            "https://api.github.com/repos/Blummer92/agent-os/issues/3951/comments",
            403,
            "Forbidden",
            headers,
            io.BytesIO(body),
        )

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError) as excinfo:
        bridge.postback_result_comment(
            event=_postback_event(),
            repository="Blummer92/agent-os",
            result=_result(),
            api_url="https://api.github.com",
            token="token-value",
        )
    detail = str(excinfo.value)
    assert "HTTP 403" in detail
    assert "x-github-request-id='A1B2:0001'" in detail
    assert "message=" not in detail
    assert len(detail) < 1000


def test_3951_postback_targets_issues_endpoint_for_pr_conversation(monkeypatch):
    # A top-level PR Conversation request (issue_comment event whose issue
    # record carries "pull_request") posts to the same /issues/N/comments
    # endpoint as an ordinary issue. Open vs merged PR state is invisible
    # to this transport layer; the endpoint and binding must not drift.
    captured = {}

    def fake_urlopen(request, timeout=30):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["body"] = json.loads(request.data.decode("utf-8"))["body"]
        return _FakeResponse({"id": 890})

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    pr_event = _postback_event()
    pr_event["issue"] = {
        "number": 3951,
        "pull_request": {
            "url": "https://api.github.com/repos/Blummer92/agent-os/pulls/3951"
        },
    }
    posted = bridge.postback_result_comment(
        event=pr_event,
        repository="Blummer92/agent-os",
        result=_result(),
        api_url="https://api.github.com",
        token="token-value",
    )
    assert captured["method"] == "POST"
    assert captured["url"] == (
        "https://api.github.com/repos/Blummer92/agent-os/issues/3951/comments"
    )
    parsed = bridge.parse_ckr6_result_comment(captured["body"])
    assert parsed["request_comment_id"] == 777
    assert posted["posted_comment_id"] == 890
    assert posted["issue_number"] == 3951



@pytest.mark.parametrize("dedupe_payload", [
    b"x" * (bridge._MAX_RESPONSE_BYTES + 1),
    b"not-json",
    bytes([255]),
])
def test_postback_dedupe_get_is_bounded_and_falls_back_to_post(
    monkeypatch, capsys, dedupe_payload,
):
    import urllib.request

    calls = []
    class Response:
        status = 201

        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            calls.append(("read", size))
            return self.body if size is None or size < 0 else self.body[:size]

    def fake_urlopen(request, timeout=30):
        method = request.get_method()
        calls.append(("method", method))
        if method == "GET":
            return Response(dedupe_payload)
        return Response(b'{"id":891}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    event = _postback_event()
    event["comment"]["created_at"] = "2026-11-13T00:49:54Z"
    result = bridge.postback_result_comment(
        event=event,
        repository="Blummer92/agent-os",
        result=_result(),
        api_url="https://api.github.com",
        token="never-log-this-token",
    )
    assert result["posted_comment_id"] == 891
    assert [value for kind, value in calls if kind == "method"] == ["GET", "POST"]
    assert ("read", bridge._MAX_RESPONSE_BYTES + 1) in calls
    assert "never-log-this-token" not in capsys.readouterr().err


def test_3951_dedupe_lookup_failure_is_diagnosed_and_post_still_attempted(
    monkeypatch, capsys
):
    # The dedupe GET may fail independently of the POST. Its failure must be
    # diagnosed in the job log (so a live 403 shows whether GET and POST
    # fail together) without suppressing the post: a duplicate receipt is
    # preferable to silence.
    calls = []

    def fake_urlopen(request, timeout=30):
        calls.append(request.get_method())
        if request.get_method() == "GET":
            raise _http_403(accepted="issues=read")
        return _FakeResponse({"id": 891})

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    event = _postback_event()
    event["comment"]["created_at"] = "2026-11-13T00:49:54Z"
    posted = bridge.postback_result_comment(
        event=event,
        repository="Blummer92/agent-os",
        result=_result(),
        api_url="https://api.github.com",
        token="token-value",
    )
    assert calls == ["GET", "POST"]
    assert posted["posted_comment_id"] == 891
    err = capsys.readouterr().err
    assert "dedupe lookup failed" in err
    assert "HTTP 403" in err
    assert "issues=read" in err
    assert "token-value" not in err


def test_2851_workflow_posts_bounded_result_with_least_privilege():
    root = Path(__file__).resolve().parents[3]
    text = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    # Top-level stays read-only. PR-conversation result posting has the two
    # bounded write scopes granted only to the postback-capable jobs.
    assert "permissions:\n  contents: read" in text
    execute_block = text.split("name: Execute finite CKR6 request", 1)[1]
    execute_permissions = execute_block.split("steps:", 1)[0]
    assert "issues: write" in execute_permissions
    assert "pull-requests: write" in execute_permissions
    # The postback always runs so the host gets a terminal signal, and it
    # cannot retrigger the ingress.
    assert "Post bounded CKR6 result to issue" in text
    assert "if: ${{ always() }}" in text
    assert "--phase postback" in text
    postback_step = text.split("Post bounded CKR6 result to issue", 1)[1]
    assert "/agent-os ckr6" not in postback_step.split("- name:", 1)[0]


def test_2851_unbound_route_carries_admission_flag_and_stop_conditions(monkeypatch):
    # CASE C: the blocked result must be machine-readable as blocked and tell
    # the host why it must stop.
    route = type("Route", (), {"execute_read": None, "reason_code": "current-surface-unbound"})()
    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: route)
    envelope = bridge.parse_envelope(payload(specialized_knowledge_required=True))
    result = bridge.execute_envelope(envelope, retrieval_required=True)
    assert result["status"] == "manual-review"
    assert result["reason_codes"] == ["current-surface-unbound"]
    assert result["substantial_hypothesis_admissible"] is False
    assert result["selected_lesson_ids"] == []
    assert result["handoff_projection"]["stop_conditions"] == [
        "coding-knowledge:current-surface-unbound"
    ]
    assert result["handoff_projection"]["known_facts"] == [
        "coding-knowledge-sufficiency:manual-review"
    ]
    # The blocked result must still serialize through the postback contract.
    body = bridge.serialize_ckr6_result_comment(result, request_comment_id=5)
    parsed = bridge.parse_ckr6_result_comment(body)
    assert parsed["substantial_hypothesis_admissible"] is False


# --- #2851: host attribution trailer and bounded rejection receipts -------

FOOTER = "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_\n"


def _body_event(body, *, login="Blummer92", comment_id=6061066366):
    return {
        "repository": {"full_name": "Blummer92/agent-os"},
        "issue": {"number": 2851},
        "comment": {"id": comment_id, "body": body, "user": {"login": login}},
    }


def test_2851_known_host_attribution_trailer_is_tolerated():
    # Exact shape that failed run 37785572464: compact JSON + appended footer.
    body = bridge.COMMAND_PREFIX + json.dumps(payload(), separators=(",", ":")) + FOOTER
    result = bridge.envelope_from_event(
        _body_event(body), expected_repository="Blummer92/agent-os", allowed_actor="Blummer92"
    )
    assert result.issue_number == 2851


@pytest.mark.parametrize(
    "suffix",
    [
        FOOTER + "extra",
        "\nnot json",
        json.dumps(payload()),
        "\n\n---\n_Generated by [Other](https://claude.ai/code)_",
        "\n---\n_Generated by [Claude Code](https://evil.example)_",
    ],
)
def test_2851_any_other_trailing_text_still_fails_closed(suffix):
    body = bridge.COMMAND_PREFIX + json.dumps(payload()) + suffix
    with pytest.raises(ValueError, match="one JSON object"):
        bridge.envelope_from_event(
            _body_event(body), expected_repository="Blummer92/agent-os", allowed_actor="Blummer92"
        )


def _run_main(monkeypatch, tmp_path, body, phase, *extra):
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_body_event(body)), encoding="utf-8")
    output = tmp_path / f"{phase}.json"
    argv = ["ckr6", "--phase", phase, "--event", str(event_path),
            "--repository", "Blummer92/agent-os", "--allowed-actor", "Blummer92",
            "--output", str(output), *extra]
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr(
        bridge, "resolve_lesson_read_route",
        lambda: (_ for _ in ()).throw(AssertionError("no read for rejected request")),
    )
    assert bridge.main() == 0
    return json.loads(output.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (bridge.COMMAND_PREFIX + "{not json", "payload-not-one-json-object"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(unexpected="private text")), "envelope-field-unsupported"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(operation="write-notion")), "operation-unsupported"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(issue_number=1)), "issue-number-mismatch"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(specialized_knowledge_required="maybe")), "materiality-invalid"),
        # #3598: type narrowing must keep these existing rejection codes.
        (bridge.COMMAND_PREFIX + json.dumps(payload(operation=1)), "operation-unsupported"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(operation=["issue-start"])), "invalid"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(issue_number="2851")), "issue-number-invalid"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(language_hints="python")), "field-invalid"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(capability_keywords=["x"] * 21)), "field-invalid"),
        (bridge.COMMAND_PREFIX + json.dumps(payload(target_path_hints=[1])), "field-invalid"),
    ],
)
def test_2851_malformed_request_produces_bounded_rejection_receipt(monkeypatch, tmp_path, body, code):
    classification = _run_main(monkeypatch, tmp_path, body, "classify")
    assert classification["retrieval_required"] is False
    result = _run_main(monkeypatch, tmp_path, body, "execute", "--retrieval-required", "false")
    assert result["status"] == "rejected"
    assert result["reason_codes"] == ["envelope-rejected:" + code]
    assert result["substantial_hypothesis_admissible"] is False
    assert result["notion_read_performed"] is False
    assert not any(result[key] for key in (
        "execution_authorized", "github_writes_authorized", "merge_authorized",
        "closure_authorized", "side_effects_performed", "mutation_admissible"))
    serialized = bridge.serialize_ckr6_result_comment(result, request_comment_id=6061066366)
    assert "private text" not in serialized and "write-notion" not in serialized
    assert not serialized.startswith(bridge.COMMAND_PREFIX)
    assert bridge.parse_ckr6_result_comment(serialized)["status"] == "rejected"


def test_2851_postback_is_idempotent_per_request_comment(monkeypatch):
    existing = bridge.serialize_ckr6_result_comment(_result(), request_comment_id=777)
    calls = []

    def fake_urlopen(request, timeout=30):
        calls.append(request.get_method())
        if request.get_method() == "GET":
            assert "since=2026-10-08T13%3A35%3A35Z" in request.full_url
            return _FakeResponse([{"id": 1, "body": "unrelated"}, {"id": 990, "body": existing}])
        return _FakeResponse({"id": 991})

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    event_value = _postback_event()
    event_value["comment"]["created_at"] = "2026-10-08T13:35:35Z"
    posted = bridge.postback_result_comment(
        event=event_value, repository="Blummer92/agent-os", result=_result(),
        api_url="https://api.github.com", token="token-value",
    )
    assert calls == ["GET"]
    assert (posted["posted_comment_id"], posted["deduplicated"]) == (990, True)


def test_2851_postback_lookup_failure_still_returns_a_receipt(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=30):
        calls.append(request.get_method())
        if request.get_method() == "GET":
            raise OSError("lookup unavailable")
        return _FakeResponse({"id": 992})

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    event_value = _postback_event()
    event_value["comment"]["created_at"] = "2026-10-08T13:35:35Z"
    posted = bridge.postback_result_comment(
        event=event_value, repository="Blummer92/agent-os", result=_result(),
        api_url="https://api.github.com", token="token-value",
    )
    assert calls == ["GET", "POST"]
    assert posted["posted_comment_id"] == 992


def test_3598_hint_validation_still_precedes_task_reference_validation():
    with pytest.raises(ValueError, match="^language_hints must be a bounded list$"):
        bridge.parse_envelope(payload(language_hints="python", task_reference=""))


def _failed_repair_envelope(**changes):
    value = {
        "operation": "failed-repair",
        "repository": "Blummer92/agent-os",
        "issue_number": 3598,
        "task_reference": "issue:#3598",
        "attempt_id": "attempt-1",
        "failed_hypothesis": "hypothesis",
        "result_summary": "summary",
    }
    value.update(changes)
    return bridge.Ckr6Envelope(**value)


@pytest.mark.parametrize(
    ("field", "error", "message"),
    [
        ("attempt_id", ValueError, "attempt_id must be non-empty exact text"),
        ("failed_hypothesis", TypeError, "failed_hypothesis must be a string"),
        ("result_summary", TypeError, "result_summary must be a string"),
    ],
)
def test_3598_directly_built_failed_repair_without_detail_fails_closed(field, error, message):
    # parse_envelope always sets these; a hand-built envelope keeps the
    # rejection the downstream failed-repair owner raises.
    envelope = _failed_repair_envelope(**{field: None})
    with pytest.raises(error, match=f"^{message}$"):
        bridge.execute_envelope(envelope, retrieval_required=False)


@pytest.mark.parametrize(
    ("operation", "code"),
    [
        ("lesson-candidate", "candidate-detail-invalid"),
        ("lesson-refinement", "refinement-detail-invalid"),
    ],
)
def test_3598_learning_envelope_without_detail_is_a_bounded_rejection(operation, code):
    envelope = bridge.Ckr6Envelope(
        operation=operation,
        repository="Blummer92/agent-os",
        issue_number=3598,
        task_reference="issue:#3598",
    )
    result = bridge._execute_learning(envelope, None)
    assert result["status"] == "rejected"
    assert result["reason_codes"] == ["envelope-rejected:" + code]
    assert result["notion_read_performed"] is False
    assert not any(result[key] for key in (
        "execution_authorized", "github_writes_authorized", "merge_authorized",
        "closure_authorized", "side_effects_performed", "mutation_admissible"))


@pytest.mark.parametrize("returned_attempt", [None, "attempt-from-another-repair"])
def test_failed_repair_activation_rejects_missing_or_cross_attempt_identity(monkeypatch, returned_attempt):
    envelope = bridge.parse_envelope(payload(
        operation="failed-repair", attempt_id="current-attempt",
        failed_hypothesis="prior repair failed", result_summary="CI red",
        repair_context="failed-pr-repair",
    ))
    monkeypatch.setattr(bridge, "resolve_lesson_read_route",
                        lambda: type("Route", (), {"execute_read": staticmethod(lambda query: {"results": []})})())
    raw = {} if returned_attempt is None else {"attempt_id": returned_attempt}
    monkeypatch.setattr(bridge, "activate_agent_os_failed_repair", lambda **kwargs: raw)
    with pytest.raises(ValueError, match="does not match the requested attempt"):
        bridge.execute_envelope(envelope, retrieval_required=True)


def test_result_card_separates_admission_and_later_qa_without_changing_receipt():
    result = {
        **_result(), "status": "sufficient", "selected_lesson_ids": ["LL-69"],
        "selected_lessons": [{
            "lesson_id": "LL-69",
            "selection_reason_codes": ["applicability-evidence-text-match"],
        }],
        "canonical_github_refs": ["https://github.com/Blummer92/agent-os/pull/4308"],
    }
    legacy = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    parsed = bridge.parse_ckr6_result_comment(legacy)
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert bridge.parse_ckr6_result_comment(card) == parsed
    assert card.startswith(bridge.CKR6_RESULT_MARKER + "\n<!-- agent-os-ckr6-card-data:v4 ")
    assert '"request_comment_id"' not in card
    assert "<summary>📚 Lessons and match reasons</summary>" in card
    assert "#### 🗂️ Lesson LL-69 · Affected code area" in card
    assert "**Why selected:** The lesson's documented applicability evidence matched this task." in card
    assert "[PR #4308](https://github.com/Blummer92/agent-os/pull/4308)" in card
    assert "<summary>🧪 QA and next steps</summary>" in card
    assert "**Independent QA:** Not verified" in card


@pytest.mark.parametrize("edit", [
    lambda card: card.replace("Applicable guidance selected", "Gate passed"),
    lambda card: card.replace("card-data:v4 ", "card-data:v4 !"),
    lambda card: card + "\nUntrusted linked text",
])
def test_result_card_parser_rejects_changed_presentation_or_hidden_data(edit):
    card = bridge.serialize_ckr6_result_comment(
        {**_result(), "status": "sufficient", "selected_lesson_ids": ["LL-69"]},
        request_comment_id=777, presentation_card=True,
    )
    changed = edit(card)
    assert changed != card
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(changed)


def test_result_card_shows_no_raw_provider_text_or_unvalidated_lesson_ids():
    result = {
        **_result(), "status": "<script>fake status</script>",
        "reason_codes": ["credential-looking-marker"],
        "selected_lesson_ids": ["<details>bad</details>", "LL-69"],
        "canonical_github_refs": [
            "https://github.com/Blummer92/agent-os/blob/deadbeef/private.py#L2",
            "https://github.com/untrusted/source/pull/22",
            "https://github.com/Blummer92/agent-os/issues/4190",
        ],
    }
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert "fake status" not in card
    assert "credential-looking-marker" not in card and "<details>bad</details>" not in card
    assert sum(line.startswith("#### ") and "Lesson LL-69 · " in line for line in card.splitlines()) == 1
    assert "private.py" not in card and "untrusted/source" not in card
    assert "[Issue #4190]" in card


@pytest.mark.parametrize(("switch", "expected"), [
    (None, False),
    ("", False),
    ("true", False),
    ("ENABLED", False),
    ("enabled ", False),
    (" enabled", False),
    ("on", False),
    ("1", False),
    ("enabled\n", False),
    ("enabled; echo unexpected", False),
    ("enabled", True),
])
def test_workflow_postback_card_is_explicit_and_default_off(tmp_path, switch, expected):
    import subprocess
    from textwrap import dedent

    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Post bounded CKR6 result to issue", 1)[1].split(
        "      - name: Bind CKR6 result to exact producer and posted comment", 1,
    )[0]
    assert "AGENT_OS_CKR6_RESULT_CARD: ${{ vars.AGENT_OS_CKR6_RESULT_CARD }}" in step
    script = dedent(step.split("        run: |\n", 1)[1])
    (tmp_path / "agent-os-ckr6").mkdir()
    env = {
        "PATH": "/usr/bin:/bin",
        "RUNNER_TEMP": str(tmp_path),
        "AGENT_OS_EVENT": str(tmp_path / "event.json"),
        "AGENT_OS_REPOSITORY": "Blummer92/agent-os",
        "GITHUB_API_URL": "https://api.github.com",
    }
    if switch is not None:
        env["AGENT_OS_CKR6_RESULT_CARD"] = switch
    # Exercise the real shell step, without running Python or calling GitHub.
    subprocess.run(
        ["bash", "-c", "python() { printf '%s\\n' \"$@\"; }\n" + script],
        env=env, check=True, timeout=10,
    )
    args = (tmp_path / "agent-os-ckr6/postback.json").read_text().splitlines()
    assert args[:4] == ["-m", "agent_os_execution_service.ckr6_github_bridge", "--phase", "postback"]
    assert args.count("--result-card") == int(expected)
    options = ["--api-url", "https://api.github.com"]
    if expected:
        options += ["--result-card", "--card-evidence", str(tmp_path / "agent-os-ckr6/card-evidence.json")]
    assert args[-len(options):] == options


def test_admission_card_does_not_require_qa_or_expose_raw_reason_text():
    result = {
        **_result(), "operation": "failed-repair", "status": "sufficient",
        "selected_lesson_ids": ["LL-69"], "selected_lessons": [{
            "lesson_id": "LL-69", "selection_reason_codes": ["<em>do not display</em>"],
        }],
    }
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert bridge.parse_ckr6_result_comment(card)["status"] == "sufficient"
    assert "did not include a displayable reason" in card
    assert "<em>do not display</em>" not in card
    assert "**Independent QA:** Not verified" in card


def test_learning_proposal_card_does_not_claim_a_coding_admission():
    result = {**_result(), "operation": "lesson-candidate"}
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert bridge.parse_ckr6_result_comment(card)["operation"] == "lesson-candidate"
    assert "Before coding" not in card
    assert "After coding" not in card


@pytest.mark.parametrize(("updates", "heading", "can_propose"), [
    ({}, "No applicable lesson found", True),
    ({"notion_read_performed": False, "retrieval_required": False,
      "reason_codes": []}, "Lesson lookup not needed", False),
    ({"status": "insufficient", "notion_read_performed": False,
      "reason_codes": ["lesson-read-incomplete"]}, "Lesson lookup incomplete", False),
    ({"status": "unavailable-safe-fallback", "notion_read_performed": False,
      "reason_codes": ["lesson-read-timeout"]}, "Lesson lookup unavailable", False),
    ({"status": "manual-review", "reason_codes": ["untrusted rationale"]}, "Manual review needed", False),
    ({"status": "insufficient", "reason_codes": ["no-relevant-candidate"]}, "No lesson selected", False),
    ({"notion_read_performed": False}, "No lesson selected", False),
])
def test_no_lesson_card_explains_outcome_and_only_offers_proposal_for_complete_no_match(
    updates, heading, can_propose,
):
    result = {
        **_result(), "operation": "issue-start", "status": "not-needed",
        "selected_lesson_ids": [], "selected_lessons": [], "retrieval_required": True,
        "notion_read_performed": True, "materiality_source": "independent-assessment-required",
        "reason_codes": ["no-applicable-lesson-after-complete-snapshot"], **updates,
    }
    legacy = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    parsed = bridge.parse_ckr6_result_comment(legacy)
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert bridge.parse_ckr6_result_comment(card) == parsed
    assert f"CKR6 · {heading}" in card
    assert "<summary>📚 Lessons and match reasons</summary>" in card
    assert "[Request #777]" in card
    assert ("[Review how to propose a lesson]" in card) is can_propose
    assert "untrusted rationale" not in card


@pytest.mark.parametrize("scenario", [
    "match", "stale", "revision", "unrelated", "prose", "wrong-blob", "no-pr",
    "no-patch", "outside-edit",
])
def test_v4_card_links_only_readback_verified_structural_matches(monkeypatch, scenario):
    import base64
    import importlib.metadata
    import sys
    from hashlib import sha1
    from types import SimpleNamespace

    from agent_os_execution_service import ckr6_card_evidence as evidence
    from agent_os_execution_service.ckr_guidance_delivery import DeliveryRefused
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    from ckr_v2_fixtures import notion_page, notion_row
    from scripts import agent_os_ast_grep_advisory as advisory

    repo = "Blummer92/agent-os"
    head = "a" * 40
    base = "b" * 40
    path = "08_Tooling/agent-os-execution-service/src/example.py"
    text = b"def refresh():\n    return 1\n"
    blob = sha1(f"blob {len(text)}\0".encode() + text, usedforsecurity=False).hexdigest()
    positive = "scheduler fixture teardown clock"
    condition = f"definition:{path}:function_definition:refresh:1:2:{blob}"
    row = notion_row(69, title="Clock fixture", next_time=positive, guardrail="PRIVATE_TEST_GUIDANCE")
    row["properties"]["Supporting Cases"] = {
        "type": "rich_text",
        "rich_text": [
            {"type": "text", "text": {"content": positive if scenario == "prose" else f"{positive}\n{condition}"}}
        ],
    }
    revision = row["last_edited_time"]
    row["id"] = "01234567-89ab-cdef-0123-456789abcdef"
    row["url"] = "https://www.notion.so/Clock-fixture-0123456789abcdef0123456789abcdef"
    task_reference = "Continue authorized issue #4190."
    if scenario != "no-pr":
        task_reference = f"PR #2851 at {head}, linked issue #4190."
    request = _pr_event(payload(task_reference=task_reference, capability_keywords=[positive]))
    request["comment"]["id"] = 777
    envelope = bridge.envelope_from_event(request, expected_repository=repo, allowed_actor="Blummer92")
    result = _result(
        status="sufficient", selected_lesson_ids=["LL-69"],
        selected_lessons=[{
            "lesson_id": "LL-69", "source_revision": revision,
            "guidance_sha256": guidance_digest("LL-69", revision, positive, "PRIVATE_TEST_GUIDANCE"),
        }],
    )
    if scenario == "revision":
        row["last_edited_time"] = "2026-11-21T10:00:00.000Z"

    node = {
        "kind": "function_definition", "name": "refresh", "line_start": 1, "line_end": 2,
        "column_start": 0, "column_end": 12,
    }
    native_calls = []

    def inspect(source, *, path, blob, root_factory, allowed_roots):
        native_calls.append((source, path, blob))
        return {"path": path, "git_blob_sha1": blob, "finding_count": 1, "findings": [node]}

    # Exercise the GitHub/Notion handoff and real reviewed-case matcher.
    # Separately tested native AST discovery is a stand-in at this unit seam.
    monkeypatch.setitem(sys.modules, "ast_grep_py", SimpleNamespace(SgRoot=object))
    monkeypatch.setattr(importlib.metadata, "version", lambda _: advisory.ENGINE_VERSION)
    monkeypatch.setattr(advisory, "inspect_python", inspect)

    def read_pull(number):
        assert scenario != "no-pr"
        assert number == 2851
        return {
            "number": number, "state": "open", "body": "Part of #4190\nNon-closing: #4190",
            "head": {"sha": "d" * 40 if scenario == "stale" else head, "ref": "agent/card", "repo": {"full_name": repo}},
            "base": {"sha": base, "ref": "main", "repo": {"full_name": repo}},
        }

    def compare(old, new):
        assert (old, new) == (base, head)
        changed = "unrelated.py" if scenario == "unrelated" else path
        patch = "@@ -1,2 +1,2 @@\n def refresh():\n-    return 0\n+    return 1\n"
        if scenario == "no-patch":
            patch = None
        elif scenario == "outside-edit":
            patch = "@@ -4 +4 @@\n-old\n+new\n"
        return {"files": [{"filename": changed, "sha": blob, "status": "modified", "patch": patch}]}

    def read_contents(endpoint, params):
        assert endpoint == f"/repos/{repo}/contents/{path}" and params == {"ref": head}
        source = b"unrelated bytes" if scenario == "wrong-blob" else text
        return {"type": "file", "path": path, "sha": blob, "encoding": "base64",
                "content": base64.b64encode(source).decode()}

    github = SimpleNamespace(
        read_pull=read_pull, read_base_comparison=compare, read_json=read_contents,
        read_issue=lambda number: {"number": number},
    )
    arguments = (request, envelope, bridge._request(envelope), result, github, lambda _: notion_page(row))
    if scenario == "stale":
        with pytest.raises(ValueError, match="pr-head-not-current"):
            evidence.build_projection(*arguments)
        return
    if scenario == "revision":
        with pytest.raises(DeliveryRefused, match="stale-lesson-revision"):
            evidence.build_projection(*arguments)
        return
    projection = evidence.build_projection(*arguments)
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True, card_projection=projection,
    )
    legacy = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    assert bridge.parse_ckr6_result_comment(card) == bridge.parse_ckr6_result_comment(legacy)
    assert "PRIVATE_TEST_GUIDANCE" not in card
    if scenario != "no-pr":
        assert '"request_comment_id"' not in card
    assert "**Independent QA:** Not verified" in card
    if scenario == "match":
        assert native_calls == [(text.decode(), path, blob)]
        assert evidence.projection_is_current(request, envelope, projection, github)
        assert not evidence.projection_is_current(
            request, envelope, {**projection, "head": "c" * 40}, github,
        )
        assert f"/blob/{head}/{path}#L1-L2" in card
        assert f"/blob/{head}/{path}#L2" in card
        assert "[Code line 2]" in card
        assert "[Lesson LL-69 · Notion](https://www.notion.so/0123456789abcdef0123456789abcdef)" in card
        assert "access required" in card
        assert f"/commit/{head}" in card
        assert "/pull/2851#issuecomment-777" in card
        assert "[PR #1](https://github.com/Blummer92/agent-os/pull/1)" in card
        record = {
            "id": 778, "body": card,
            "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
            "html_url": f"https://github.com/{repo}/pull/2851#issuecomment-778",
            "created_at": "2026-12-12T05:00:02Z", "updated_at": "2026-12-12T05:00:02Z",
        }
        expected = dict(
            expected_request_comment_id=777, expected_request_created_at="2026-12-12T05:00:01Z",
            expected_issue_number=2851, expected_repository=repo, expected_operation="issue-start",
            expected_target_kind="pr",
        )
        assert bridge.consume_ckr6_result_comment(record, **expected) == bridge.parse_ckr6_result_comment(legacy)
        with pytest.raises(ValueError, match="trusted producer"):
            bridge.consume_ckr6_result_comment({**record, "user": {"login": "someone", "id": 99}}, **expected)
    else:
        if scenario == "outside-edit":
            assert native_calls == [(text.decode(), path, blob)]
        else:
            assert not native_calls
        assert "No changed code line has been verified" in card
        assert "Potentially applies" not in card


def test_v4_presentation_failure_preserves_original_machine_receipt(monkeypatch):
    from agent_os_execution_service import ckr6_card_evidence as evidence

    result = _result(status="sufficient", selected_lesson_ids=["LL-53"])
    legacy = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)

    def broken_renderer(*args, **kwargs):
        raise RuntimeError("native renderer unavailable")

    monkeypatch.setattr(evidence, "validate_projection", broken_renderer)
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
        card_projection={"invalid": True},
    )
    assert card == legacy
    assert bridge.parse_ckr6_result_comment(card) == bridge.parse_ckr6_result_comment(legacy)


@pytest.mark.parametrize(("patch", "expected"), [
    ("@@ -1,2 +1,2 @@\n def a():\n-    return 0\n+    return 1\n", {2}),
    ("@@ -1 +1 @@\n-before\n+after\n", {1}),
    ("@@ -1 +1,0 @@\n-before\n", set()),
    ("@@ -1 +1 @@\n-before\n", set()),
    ("@@ -1 +1 @@\n+changed\n", set()),
    (None, set()),
])
def test_v4_only_complete_added_diff_lines_support_code_anchors(patch, expected):
    from agent_os_execution_service.ckr6_card_evidence import _added_lines

    assert _added_lines(patch) == frozenset(expected)


def test_v4_notion_source_link_fails_closed_on_unverified_url():
    from agent_os_execution_service.ckr6_card_evidence import _original_notion_link

    row = {"object": "page", "id": "01234567-89ab-cdef-0123-456789abcdef"}
    assert _original_notion_link([row]) is None
    row["url"] = "https://evil.example/Clock-fixture-0123456789abcdef0123456789abcdef"
    assert _original_notion_link([row]) is None
    row["url"] = "https://www.notion.so/Clock-fixture-ffffffffffffffffffffffffffffffff"
    assert _original_notion_link([row]) is None
    row["url"] = "https://www.notion.so/Clock-fixture-0123456789abcdef0123456789abcdef"
    assert _original_notion_link([row]) == "https://www.notion.so/0123456789abcdef0123456789abcdef"


def test_only_v4_public_cards_emit_while_legacy_machine_receipts_still_read():
    result = _result()
    legacy = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert card.startswith(bridge.CKR6_RESULT_MARKER + "\n<!-- agent-os-ckr6-card-data:v4 ")
    assert bridge.parse_ckr6_result_comment(legacy) == bridge.parse_ckr6_result_comment(card)
    for version in (1, 2, 3):
        with pytest.raises(ValueError):
            bridge.parse_ckr6_result_comment(card.replace("card-data:v4 ", f"card-data:v{version} "))


def test_v4_git_diff_unicode_line_separator_does_not_split_hunk(tmp_path):
    """Git counts LF boundaries, not Unicode separators inside Python text."""
    import subprocess
    from agent_os_execution_service.ckr6_card_evidence import _added_lines

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = tmp_path / "fixture.py"
    source.write_text('def f():\n    return "old\u2028value"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "fixture.py"], check=True)
    source.write_text('def f():\n    return "new\u2028value"\n', encoding="utf-8")
    patch = subprocess.check_output(
        ["git", "-C", str(tmp_path), "diff", "--unified=1", "--", "fixture.py"],
        text=True, encoding="utf-8",
    )
    assert "\u2028" in patch
    assert _added_lines(patch[patch.index("@@ -"):]) == frozenset({2})


def test_result_card_install_and_execute_steps_remain_unmodified_by_opt_in():
    """Baseline invariant: opt-in card wiring leaves the default execution path intact.

    #4310 deliberately changes the opt-in read phase, superseding #4190's
    former postback-only restriction. Default-off and zero-read are unchanged.
    """
    import yaml

    root = Path(__file__).resolve().parents[3]
    workflow_text = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(workflow_text)
    steps = workflow["jobs"]["execute"]["steps"]
    install = workflow_text.split("      - name: Install existing Agent OS runtime", 1)[1].split(
        "      - name: Prepare optional code anchors without lesson credentials", 1
    )[0]
    zero_read = next(step for step in steps if step["name"] == "Execute zero-read CKR6 request")
    read = next(step for step in steps if step["name"] == "Execute read-only Lessons Learned CKR6 request")

    assert "AGENT_OS_CKR6_RESULT_CARD" not in install
    assert "requirements-ast-grep-advisory" not in install
    assert "--card-evidence" not in zero_read["run"]
    assert not zero_read.get("env", {}).get("AGENT_OS_CKR6_RESULT_CARD")
    assert "evidence=()" in read["run"]
    assert 'if [[ "${AGENT_OS_CKR6_RESULT_CARD:-}" == "enabled" ]]; then' in read["run"]
    assert ' "${evidence[@]+"${evidence[@]}"}"' in read["run"]

def test_4310_opt_in_preserves_default_execution_and_keeps_native_install_secret_free():
    """#4310: validate native installer isolation and opted-in read-only evidence."""
    import yaml

    root = Path(__file__).resolve().parents[3]
    workflow_text = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(workflow_text)
    steps = workflow["jobs"]["execute"]["steps"]
    install = workflow_text.split("      - name: Install existing Agent OS runtime", 1)[1].split(
        "      - name: Prepare optional code anchors without lesson credentials", 1
    )[0]
    native = next(step for step in steps if step["name"] == "Prepare optional code anchors without lesson credentials")
    zero_read = next(step for step in steps if step["name"] == "Execute zero-read CKR6 request")
    read = next(step for step in steps if step["name"] == "Execute read-only Lessons Learned CKR6 request")
    postback = next(step for step in steps if step["name"] == "Post bounded CKR6 result to issue")

    assert "AGENT_OS_CKR6_RESULT_CARD" not in install
    assert "requirements-ast-grep-advisory" not in install
    assert native["if"] == "${{ needs.classify.outputs.retrieval_required == 'true' && vars.AGENT_OS_CKR6_RESULT_CARD == 'enabled' }}"
    assert not native.get("env")  # no Notion or GitHub credentials forwarded to installer
    assert "NOTION_TOKEN" not in native["run"] and "GITHUB_TOKEN" not in native["run"]
    assert "python -m pip install --no-deps --only-binary=:all: --require-hashes" in native["run"]
    assert "scripts/requirements-ast-grep-advisory-linux-cp311-x86_64.txt" in native["run"]
    assert "AGENT_OS_CKR6_RESULT_CARD" not in zero_read.get("env", {})
    assert "--card-evidence" not in zero_read["run"]
    assert read["if"] == "${{ needs.classify.outputs.retrieval_required == 'true' }}"
    assert read["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert read["env"]["AGENT_OS_CKR6_RESULT_CARD"] == "${{ vars.AGENT_OS_CKR6_RESULT_CARD }}"
    assert read["run"].count('evidence+=(--card-evidence "$RUNNER_TEMP/agent-os-ckr6/card-evidence.json")') == 1
    assert read["run"].count(' "${evidence[@]+"${evidence[@]}"}"') == 1
    assert postback["env"]["AGENT_OS_CKR6_RESULT_CARD"] == "${{ vars.AGENT_OS_CKR6_RESULT_CARD }}"
    assert '--result-card --card-evidence "$RUNNER_TEMP/agent-os-ckr6/card-evidence.json"' in postback["run"]


@pytest.mark.parametrize("switch", [None, "", "true", "enabled"])
def test_4310_opt_in_read_execution_passes_only_bounded_evidence_path(tmp_path, switch):
    """Execute the actual YAML Bash step with an inert Python argv recorder."""
    import os
    import subprocess
    import sys
    import yaml

    root = Path(__file__).resolve().parents[3]
    workflow = yaml.safe_load((root / ".github/workflows/agent-os-ckr6.yml").read_text())
    step = next(
        step for step in workflow["jobs"]["execute"]["steps"]
        if step["name"] == "Execute read-only Lessons Learned CKR6 request"
    )
    shim = tmp_path / "python"
    shim.write_text(
        f"#!{sys.executable}\nimport json, sys, os\nprint(json.dumps(sys.argv[1:]))\nif sys.argv[1:3] == ['-m', 'pip'] and os.getenv('NATIVE_SHIM_FAIL') == '1': sys.exit(9)\n",
        encoding="utf-8",
    )
    shim.chmod(0o700)
    event_path = tmp_path / "event.json"
    env = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
        "RUNNER_TEMP": str(tmp_path),
        "AGENT_OS_EVENT": str(event_path),
        "AGENT_OS_REPOSITORY": "Blummer92/agent-os",
        "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID": "test-data-source",
        "NOTION_TOKEN": "test-notion-token",
    }
    env.pop("AGENT_OS_CKR6_RESULT_CARD", None)
    if switch is not None:
        env["AGENT_OS_CKR6_RESULT_CARD"] = switch
    process = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", step["run"]],
        env=env, cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10,
    )
    expected = [
        "-m", "agent_os_execution_service.ckr6_github_bridge",
        "--phase", "execute", "--event", str(event_path),
        "--repository", "Blummer92/agent-os", "--allowed-actor", "Blummer92",
        "--retrieval-required", "true",
        "--output", str(tmp_path / "agent-os-ckr6/result.json"),
    ]
    if switch == "enabled":
        expected.extend(["--card-evidence", str(tmp_path / "agent-os-ckr6/card-evidence.json")])
    calls = [json.loads(line) for line in process.stdout.splitlines()]
    assert calls == [expected]  # the secret-bearing step performs no installs
    assert "optional native code anchors unavailable" not in process.stderr


@pytest.mark.parametrize("native_fails", [False, True])
def test_4310_optional_native_install_fails_open_only_for_card_anchors(tmp_path, native_fails):
    """Native install runs in a separate, secret-free step and never blocks CKR6."""
    import os
    import subprocess
    import sys
    import yaml

    root = Path(__file__).resolve().parents[3]
    workflow = yaml.safe_load((root / ".github/workflows/agent-os-ckr6.yml").read_text())
    step = next(s for s in workflow["jobs"]["execute"]["steps"]
                if s["name"] == "Prepare optional code anchors without lesson credentials")
    shim = tmp_path / "python"
    shim.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        "print(json.dumps(sys.argv[1:]))\n"
        f"sys.exit({9 if native_fails else 0})\n",
        encoding="utf-8",
    )
    shim.chmod(0o700)
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")}
    env.pop("NOTION_TOKEN", None)
    env.pop("GITHUB_TOKEN", None)
    process = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", step["run"]],
        env=env, cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10,
    )
    assert [json.loads(line) for line in process.stdout.splitlines()] == [
        ["-m", "pip", "install", "--no-deps", "--only-binary=:all:",
         "--require-hashes", "-r", "scripts/requirements-ast-grep-advisory-linux-cp311-x86_64.txt"]
    ]
    assert ("optional native code anchors unavailable" in process.stderr) is native_fails


# P2 readability mutation controls: display-only, never admission or QA authority.
_READABILITY_REASONS = [
    ("applicability-evidence-text-match", "documented applicability evidence"),
    ("definition-case-matched", "reviewed code-structure condition"),
    ("target-path-match", "task file path"),
    ("exact-library-match", "requested library"),
    ("ecosystem-capability-match", "ecosystem and capabilities"),
    ("keyword-overlap", "task keyword"),
    ("library-tie-coverage-text-match", "library coverage"),
    ("pr-refresh-reconciliation-text-match", "PR refresh"),
    ("notion-writer-readback-text-match", "Notion write-and-readback"),
    ("github-rest-evidence-text-match", "GitHub REST evidence"),
    ("executed-revision-evidence-text-match", "executed-revision"),
    ("verified-notion-executor-outcome-match", "Notion execution"),
]


def _readable_result(**updates):
    return {
        **_result(), "operation": "issue-start", "status": "sufficient",
        "issue_number": 4308,
        "selected_lesson_ids": ["LL-53"],
        "selected_lessons": [{"lesson_id": "LL-53", "selection_reason_codes": ["target-path-match"]}],
        "canonical_github_refs": ["https://github.com/Blummer92/agent-os/pull/4308"],
        **updates,
    }


def _readable_projection(lessons=("LL-53",), anchors=True):
    return {
        "pr": 4308, "issue": 4190, "head": "a" * 40, "base": "b" * 40, "request": 777,
        "sources": {lesson: ["https://www.notion.so/" + "c" * 32,
                             "https://github.com/Blummer92/agent-os/issues/4190"]
                    for lesson in lessons},
        "anchors": [
            {"lesson": lesson, "path": "pkg/bridge.py", "kind": "function_definition",
             "name": "refresh", "start": 40, "end": 61, "changed_line": 44,
             "blob": "d" * 40}
            for lesson in lessons
        ] if anchors else [],
    }


def _readable_text(value, projection=None):
    return bridge._result_card({**value, "request_comment_id": 777}, projection=projection)


@pytest.mark.parametrize("code,expected", _READABILITY_REASONS)
def test_card_reason_is_finite_and_readable(code, expected):
    value = _readable_result(selected_lessons=[
        {"lesson_id": "LL-53", "selection_reason_codes": [code]},
    ])
    text = _readable_text(value)
    assert expected in text and code not in text
    assert "No displayable selection reason" not in text
    assert "No changed code line has been verified" in text or "has not verified a changed code line" in text


@pytest.mark.parametrize("untrusted", [
    ["<script>malicious</script>"], "<script>not-a-list</script>",
    {"token": "PRIVATE_TEST_GUIDANCE"}, 42,
])
def test_card_reasons_never_echo_untrusted_content(untrusted):
    text = _readable_text(_readable_result(selected_lessons=[
        {"lesson_id": "LL-53", "selection_reason_codes": untrusted},
    ]))
    assert "did not include a displayable reason" in text
    assert "<script>" not in text and "PRIVATE_TEST_GUIDANCE" not in text


def test_card_reasons_are_deduplicated():
    text = _readable_text(_readable_result(selected_lessons=[
        {"lesson_id": "LL-53", "selection_reason_codes":
            ["target-path-match", "target-path-match", "keyword-overlap"]},
    ]))
    assert text.count("task file path") == 1
    assert text.count("task keyword") == 1
    assert "target-path-match" not in text


def test_card_exact_changed_line_provenance_and_limitation_are_clear():
    text = _readable_text(_readable_result(), _readable_projection())
    assert "[Issue #4190]" in text
    assert "[Lesson LL-53 · Notion]" in text
    assert "(access required)" in text
    assert "[Code line 44]" in text
    assert "Possible code match" in text
    assert "A code match does not prove the lesson was followed" in text
    assert "The PR changes the function" in text
    assert "exact-head blob" not in text and "base-to-head PR diff" not in text
    assert text.count("<details>") == text.count("</details>") == 3


def test_public_card_requires_private_reader_without_exposing_unverified_guidance():
    """A selected lesson is not a private delivery receipt or proof of use."""
    result = _readable_result()
    result["selected_lessons"][0]["what_to_do_next_time"] = "PRIVATE_TEST_GUIDANCE"
    card = _readable_text(result)
    assert "**Before coding:** Review the selected guidance; selection alone does not prove use." in card
    assert "PRIVATE_TEST_GUIDANCE" not in card
    assert "**Independent QA:** Not verified in this result." in card


def test_card_missing_provenance_or_code_line_is_honest():
    prj = _readable_projection(anchors=False)
    prj["sources"] = {}
    text = _readable_text(_readable_result(), prj)
    assert "Original lesson link was not verified" in text
    assert "[Code line 44]" not in text
    assert "Lesson LL-53 · Notion" not in text
    assert "No changed code line has been verified" in text
    assert "Review the changed code links" not in text


def test_card_two_lessons_both_explained_and_linked():
    value = _readable_result(
        selected_lesson_ids=["LL-53", "LL-95"],
        selected_lessons=[
            {"lesson_id": "LL-53", "selection_reason_codes": ["target-path-match"]},
            {"lesson_id": "LL-95", "selection_reason_codes": ["keyword-overlap"]},
        ],
    )
    text = _readable_text(value, _readable_projection(("LL-53", "LL-95")))
    for lesson in ("LL-53", "LL-95"):
        assert ("#### 🧩 Lesson " + lesson + " · Code pattern") in text
        assert ("**Code evidence:** The PR changes the function") in text
    assert len(text) < 5200


@pytest.mark.parametrize("change,title,explanation", [
    ({"status": "not-needed", "retrieval_required": True, "notion_read_performed": True,
      "reason_codes": ["no-applicable-lesson-after-complete-snapshot"]},
     "No applicable lesson found", "completed the required lesson check"),
    ({"status": "not-needed", "retrieval_required": False, "notion_read_performed": False,
      "reason_codes": ["knowledge-not-needed"]},
     "Lesson lookup not needed", "did not require a lesson lookup"),
    ({"status": "insufficient", "reason_codes": ["lesson-read-incomplete"]},
     "Lesson lookup incomplete", "cannot confirm whether a lesson applies"),
    ({"status": "unavailable-safe-fallback", "reason_codes": ["lesson-read-timeout"]},
     "Lesson lookup unavailable", "has not ruled out applicable lessons"),
    ({"status": "manual-review", "reason_codes": ["untrusted reason"]},
     "Manual review needed", "A reviewer needs to check"),
    ({"status": "insufficient", "reason_codes": ["no-relevant-candidate"]},
     "No lesson selected", "has not confirmed that none applies"),
])
def test_card_no_lesson_result_has_accurate_readable_message(change, title, explanation):
    value = _readable_result(**{
        "selected_lesson_ids": [], "selected_lessons": [], "canonical_github_refs": [],
        "retrieval_required": True, "notion_read_performed": True, **change,
    })
    text = _readable_text(value)
    assert "CKR6 · " + title in text
    assert explanation in text
    assert "no-match" not in text
    assert "This result selects lessons" not in text
    assert "Review the linked changed lines" not in text
    if title != "No applicable lesson found":
        assert "Review how to propose a lesson" not in text


def test_card_no_match_proposal_does_not_claim_it_is_working_action():
    value = _readable_result(
        status="not-needed", selected_lesson_ids=[], selected_lessons=[],
        retrieval_required=True, notion_read_performed=True,
        reason_codes=["no-applicable-lesson-after-complete-snapshot"],
    )
    text = _readable_text(value)
    assert "[Review how to propose a lesson]" in text
    assert "this link does not create a lesson" in text
    assert "No lesson-specific code link is available" in text


@pytest.mark.parametrize("alter", [
    lambda s: s.replace("Lessons and match reasons", "Why CKR6 ignored it"),
    lambda s: s.replace("card-data:v4 ", "card-data:v3 "),
    lambda s: s.replace("Possible code match", "Verified compliance"),
    lambda s: s.replace("Issue #4190", "Issue #4100"),
])
def test_card_visible_tamper_or_version_change_is_rejected(alter):
    value = _readable_result()
    card = bridge.serialize_ckr6_result_comment(
        value, request_comment_id=777, presentation_card=True,
        card_projection=_readable_projection(),
    )
    changed = alter(card)
    assert changed != card
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(changed)


def test_card_rendering_failure_preserves_exact_legacy_receipt(monkeypatch):
    value = _readable_result()
    old = bridge.serialize_ckr6_result_comment(value, request_comment_id=777)
    monkeypatch.setattr(bridge, "_result_card", lambda *a, **kw: 1 / 0)
    assert bridge.serialize_ckr6_result_comment(
        value, request_comment_id=777, presentation_card=True,
    ) == old


def _4332_source_payload():
    return _result(
        status="sufficient", operation="issue-start", issue_number=4332,
        selected_lesson_ids=["LL-69"],
        selected_lessons=[{
            "lesson_id": "LL-69",
            "source_revision": "2026-11-20T10:00:00.000Z",
            "guidance_sha256": "a" * 64,
        }],
    )


def _4332_sealed_source(result=None):
    from agent_os_execution_service.ckr6_card_evidence import seal_source_projection
    result = _4332_source_payload() if result is None else result
    return seal_source_projection({
        "issue": 4332, "request": 777,
        "sources": {"LL-69": ["https://www.notion.so/" + "a" * 32]},
        "readback": {"LL-69": "verified"},
    }, {**result, "request_comment_id": 777}, "test-only-token")


def test_4332_source_only_v5_roundtrip_preserves_legacy_v4_and_bare_receipts():
    from agent_os_execution_service import ckr6_card_evidence as evidence

    result = _4332_source_payload()
    source = _4332_sealed_source(result)
    payload = {**result, "request_comment_id": 777}
    assert evidence.verify_source_projection(source, payload, "test-only-token")
    assert not evidence.verify_source_projection(source, payload, "wrong-token")
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
        card_projection=source,
    )
    assert "card-data:v5 " in card
    assert "[Lesson LL-69 · Notion]" in card
    assert "No PR/head or changed-code match was verified" in card
    assert "**Current change:**" not in card
    assert bridge.parse_ckr6_result_comment(card) == payload
    legacy = bridge.serialize_ckr6_result_comment(result, request_comment_id=777)
    assert bridge.parse_ckr6_result_comment(legacy) == payload
    v4 = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert "card-data:v4 " in v4
    assert "**Lesson source:**" not in v4
    assert bridge.parse_ckr6_result_comment(v4) == payload
    # A changed visible label must fail canonical rendering verification.
    label_changed = card.replace("Lesson LL-69 · Notion", "Lesson LL-69 · APPROVED")
    assert label_changed != card
    with pytest.raises(ValueError, match="does not match its canonical payload"):
        bridge.parse_ckr6_result_comment(label_changed)

    # Changing the presentation schema version must not silently reinterpret
    # a v5 source-only projection as the historical v4 schema.
    version_changed = card.replace("card-data:v5 ", "card-data:v4 ")
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(version_changed)
    # Swapping evidence between versions must not reinterpret its authority.
    v4_projection = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
    )
    assert "card-data:v4 " in v4_projection
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(
            v4_projection.replace("card-data:v4 ", "card-data:v5 ")
        )


@pytest.mark.parametrize("change", [
    {"pr": 4333}, {"anchors": []}, {"head": "a" * 40},
    {"request": 778}, {"issue": 4333},
    {"sources": {"LL-69": ["https://evil.example/" + "a" * 32]}},
    {"sources": {"LL-70": ["https://www.notion.so/" + "a" * 32]}},
    {"readback": {"LL-69": "read-failed"}},
    {"readback": {"LL-69": "untrusted"}},
    {"result_sha256": "0" * 64},
    {"producer_mac": "0" * 64},
])
def test_4332_source_only_rejects_unbound_evidence(change):
    from agent_os_execution_service import ckr6_card_evidence as evidence

    result = _4332_source_payload()
    source = _4332_sealed_source(result)
    source.update(change)
    with (nullcontext() if set(change) == {"producer_mac"} else pytest.raises(ValueError)):
        evidence.validate_projection(source, {**result, "request_comment_id": 777})
    assert not evidence.verify_source_projection(
        source, {**result, "request_comment_id": 777}, "test-only-token"
    )


def test_4332_source_only_rejects_changed_result_and_replay():
    from agent_os_execution_service import ckr6_card_evidence as evidence

    result = _4332_source_payload()
    source = _4332_sealed_source(result)
    changed = {**result, "selected_lessons": [{
        **result["selected_lessons"][0], "guidance_sha256": "b" * 64,
    }]}
    assert not evidence.verify_source_projection(
        source, {**changed, "request_comment_id": 777}, "test-only-token"
    )
    assert not evidence.verify_source_projection(
        source, {**result, "request_comment_id": 778}, "test-only-token"
    )


def test_4332_source_only_refuses_pr_thread_and_claimed_head():
    from types import SimpleNamespace
    from agent_os_execution_service.ckr6_card_evidence import source_only_allowed

    event = {"issue": {"number": 4332}, "comment": {"id": 777}}
    envelope = SimpleNamespace(
        issue_number=4332, target_kind="issue",
        task_reference="Review lesson relevance for issue 4332",
    )
    assert source_only_allowed(event, envelope)
    assert not source_only_allowed(
        {**event, "issue": {"number": 4332, "pull_request": {}}},
        envelope,
    )
    assert not source_only_allowed(
        event, SimpleNamespace(
            issue_number=4332, target_kind="issue",
            task_reference="PR #4333 exact head " + "a" * 40,
        ),
    )


def test_4332_empty_readback_never_claims_verified_sources():
    from agent_os_execution_service import ckr6_card_evidence as evidence

    result = _4332_source_payload()
    projection = evidence.seal_source_projection({
        "issue": 4332, "request": 777, "sources": {},
        "readback": {"LL-69": "reader-unavailable"},
    }, {**result, "request_comment_id": 777}, "test-only-token")
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
        card_projection=projection,
    )
    assert "reader was unavailable" in card
    assert "Verified against selected Notion rows" not in card
    assert "[Lesson LL-69 · Notion]" not in card


def test_4332_original_source_requires_one_page_and_a_well_formed_identity():
    from agent_os_execution_service.ckr6_card_evidence import _original_notion_link

    page = {"object": "page", "id": "01234567-89ab-cdef-0123-456789abcdef",
            "url": "https://www.notion.so/Clock-fixture-0123456789ABCDEF0123456789ABCDEF"}
    assert _original_notion_link((page,)) == "https://www.notion.so/0123456789abcdef0123456789abcdef"
    for rows in (None, [], [page, page], [{**page, "object": "database"}],
                 [{**page, "id": "0123456789abcdef-0123456789abcdef"}]):
        assert _original_notion_link(rows) is None


@pytest.mark.parametrize(("observed", "expected"), [
    ("matches", "verified"),
    ("changed-revision", "revision-mismatch"),
    ("no-url", "url-unavailable"),
])
def test_4332_issue_source_is_read_built_and_bound_to_one_request(observed, expected):
    from agent_os_execution_service import ckr6_card_evidence as evidence
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    from ckr_v2_fixtures import notion_page, notion_row

    repo = "Blummer92/agent-os"
    request = event(payload(issue_number=4332, task_reference="Review the clock fixture."),
                    issue={"number": 4332})
    request["comment"]["id"] = 777
    envelope = bridge.envelope_from_event(request, expected_repository=repo, allowed_actor="Blummer92")
    next_time, guardrail = "Check the fixture clock", "Keep request identity intact"
    row = notion_row(69, title="Clock fixture", next_time=next_time, guardrail=guardrail)
    row["id"] = "01234567-89ab-cdef-0123-456789abcdef"
    link = "https://www.notion.so/0123456789abcdef0123456789abcdef"
    if observed != "no-url":
        row["url"] = link
    else:
        row.pop("url", None)
    revision = row["last_edited_time"]
    result = _4332_source_payload()
    result["selected_lessons"][0].update(
        source_revision=revision,
        guidance_sha256=guidance_digest("LL-69", revision, next_time, guardrail),
    )
    if observed == "changed-revision":
        row["last_edited_time"] = "2026-11-21T10:00:00.000Z"
        assert row["last_edited_time"] != revision
    projection = evidence.build_projection(
        request, envelope, bridge._request(envelope), result, None, lambda _: notion_page(row),
    )
    assert projection["readback"] == {"LL-69": expected}
    assert set(projection) == {"issue", "request", "sources", "readback"}
    payload_with_request = {**result, "request_comment_id": 777}
    sealed = evidence.seal_source_projection(projection, payload_with_request, "test-only-token")
    assert evidence.verify_source_projection(sealed, payload_with_request, "test-only-token")
    assert not evidence.verify_source_projection(sealed, payload_with_request, "")
    assert evidence.projection_is_current(request, envelope, sealed, None)
    next_request = {**request, "comment": {**request["comment"], "id": 778}}
    assert not evidence.projection_is_current(next_request, envelope, sealed, None)
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True, card_projection=sealed,
    )
    assert "[Issue #4332](https://github.com/Blummer92/agent-os/issues/4332)" in card
    assert (link in card) is (expected == "verified")
    assert bridge.parse_ckr6_result_comment(card) == payload_with_request


def test_4332_signer_distinguishes_two_valid_source_observations():
    from agent_os_execution_service import ckr6_card_evidence as evidence

    result = _4332_source_payload()
    payload_with_request = {**result, "request_comment_id": 777}
    verified = _4332_sealed_source(result)
    unavailable = evidence.seal_source_projection({
        "issue": 4332, "request": 777, "sources": {},
        "readback": {"LL-69": "reader-unavailable"},
    }, payload_with_request, "test-only-token")
    assert verified["result_sha256"] == unavailable["result_sha256"]
    assert verified["producer_mac"] != unavailable["producer_mac"]
    assert evidence.verify_source_projection(verified, payload_with_request, "test-only-token")
    assert evidence.verify_source_projection(unavailable, payload_with_request, "test-only-token")


@pytest.mark.parametrize("codes", [None, ["not-a-reviewed-reason"]])
def test_4332_card_has_a_truthful_fallback_for_unknown_selection_reasons(codes):
    result = _4332_source_payload()
    result["selected_lessons"][0]["selection_reason_codes"] = codes
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert "**Why selected:** CKR6 selected this lesson, but did not include a displayable reason." in card


def test_4332_card_keeps_distinct_reviewed_explanations_in_order():
    result = _4332_source_payload()
    result["selected_lessons"][0]["selection_reason_codes"] = [
        "target-path-match", "not-a-reviewed-reason", "exact-library-match", "target-path-match",
    ]
    card = bridge.serialize_ckr6_result_comment(result, request_comment_id=777, presentation_card=True)
    assert ("**Why selected:** A task file path matched the lesson's documented area; "
            "The requested library matched this lesson.") in card
    assert "not-a-reviewed-reason" not in card

@pytest.mark.parametrize("repository", [
    "../repo", "owner/..", "owner/repo?x=y", "owner/repo/extra", "owner/repo ",
])
def test_ckr6_bridge_and_postback_share_canonical_repository_identity(repository):
    from scripts.agent_os_execution_interface.repository_identity import is_repository_name
    assert not is_repository_name(repository)
    with pytest.raises(ValueError, match="bounded owner/name syntax"):
        bridge.parse_envelope(payload(repository=repository))
    with pytest.raises(ValueError, match="bounded owner/name syntax"):
        bridge.postback_result_comment(
            event={}, repository=repository, result=None,
            api_url="https://api.github.com", token="offline",
        )


def test_private_handoff_failure_cannot_preempt_canonical_producer_attestation():
    """Private inbox is optional; signed producer proof must remain independent."""
    root = Path(__file__).resolve().parents[3]
    text = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    execute = text.split("name: Execute finite CKR6 request", 1)[1].split(
        "\n  revalidate-after-postback:", 1
    )[0]
    operations = (
        "Post bounded CKR6 result to issue",
        "Bind CKR6 result to exact producer and posted comment",
        "Publish exact result artifact",
        "Publish exact producer attestation artifact",
        "Mint private CKR6 inbox App token",
        "Deliver selected CKR6 guidance to private GitHub connector inbox",
        "Report optional CKR6 private handoff status",
    )
    positions = [execute.index("- name: " + name) for name in operations]
    assert positions == sorted(positions), "private delivery cannot interrupt producer proof"
    token = execute.split("- name: Mint private CKR6 inbox App token", 1)[1].split(
        "- name:", 1
    )[0]
    delivery = execute.split(
        "- name: Deliver selected CKR6 guidance to private GitHub connector inbox", 1
    )[1].split("- name:", 1)[0]
    assert "continue-on-error: true" in token
    assert "continue-on-error: true" in delivery
    assert "steps.ckr6_inbox_token.outcome == 'success'" in delivery
    report = execute.split("- name: Report optional CKR6 private handoff status", 1)[1]
    assert "private-delivery-failed" in report
    assert "GITHUB_STEP_SUMMARY" in report
    assert "AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED" in token
    assert "private-receipt.json" not in execute.split(
        "- name: Publish exact producer attestation artifact", 1
    )[1].split("- name: Mint private CKR6 inbox App token", 1)[0]
