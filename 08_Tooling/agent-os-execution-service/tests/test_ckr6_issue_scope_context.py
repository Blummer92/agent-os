"""Advisory linked-issue scope in CKR6 v4 cards; not selection authority.

Exercises the real canonical IssuePlan scanner, not constructed scanner projections.
The card stays default-off until the protected reader is qualified.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

REPO = "Blummer92/agent-os"
ISSUE = 4190
PATH = "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_github_bridge.py"
REVISION = "2026-12-12T11:21:00Z"


def _body(files=None, *, extra=""):
    files = [PATH] if files is None else files
    file_lines = "\n".join(f"    - {path}" for path in files)
    return (
        "## P2\nScope remains limited to result presentation.\n"
        "```yaml\nagent_os_issue_acceptance:\n"
        "  source_of_truth: GitHub\n  external_writes: none\n"
        f"  required_files:\n{file_lines}\n"
        "  forbidden_paths:\n    - .github/workflows/agent-os-ckr6-mutation-gate.yml\n"
        f"{extra}"
        "```\n"
    )


def _issue(body=None, **overrides):
    return {
        "number": ISSUE,
        "updated_at": REVISION,
        "html_url": f"https://github.com/{REPO}/issues/{ISSUE}",
        "body": _body() if body is None else body,
        **overrides,
    }


def _projection(scope=None):
    value = {
        "pr": 4308, "issue": ISSUE, "head": "a" * 40,
        "base": "b" * 40, "request": 777,
        "anchors": [], "sources": {},
    }
    if scope is not None:
        value["issue_scope"] = scope
    return value


def _payload():
    return {
        "operation": "issue-start", "repository": REPO, "issue_number": 4308,
        "status": "sufficient", "request_comment_id": 777,
        "selected_lesson_ids": ["LL-53"],
        "selected_lessons": [{"lesson_id": "LL-53",
                             "selection_reason_codes": ["target-path-match"]}],
        "canonical_github_refs": [],
    }


def test_canonical_issue_scanner_yields_bounded_public_scope():
    record = _issue()
    scope = evidence._verified_issue_scope(REPO, ISSUE, record)
    assert scope == {
        "issue": ISSUE,
        "updated_at": REVISION,
        "body_sha256": sha256(record["body"].encode("utf-8")).hexdigest(),
        "required_files": [PATH],
    }
    value = _projection(scope)
    assert evidence.validate_projection(value, _payload()) == value


@pytest.mark.parametrize("alter", [
    {"number": True}, {"number": ISSUE + 1},
    {"pull_request": {}}, {"updated_at": "unbounded revision"},
    {"html_url": "https://other.example/issue/4190"},
    {"body": ""}, {"body": "x" * 40000},
])
def test_invalid_issue_identity_or_body_cannot_be_displayed(alter):
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(**alter)) is None


@pytest.mark.parametrize("body", [
    _body(extra="  imaginary_governed_field: true\n"),
    _body() + _body(),
    _body(files=["src/../escape.py"]),
    _body(files=["file`with-injected-markdown.py"]),
    _body(files=["1", "2", "3", "4", "5", "6", "7", "8", "9"]),
    _body(files=["src/ok.py"], extra="  required_tests: !!python/object/apply:os.system ['true']\n"),
    _body(files=["src/ok.py"], extra="  depends_on:\n    - ../not-an-issue\n"),
    _body(files=["src/ok.py"], extra="  required_files: true\n"),
])
def test_malformed_duplicate_or_unsafe_issue_metadata_is_unverified(body):
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(body)) is None


@pytest.mark.parametrize("modify", [
    lambda x: x.update(issue=4309),
    lambda x: x.update(updated_at="bad-time"),
    lambda x: x.update(required_files=["safe.py", "safe.py"]),
    lambda x: x.update(required_files=["foo`bar.py"]),
    lambda x: x.update(required_files=[True]),
])
def test_projection_rejects_wrong_or_untrusted_scope_fields(modify):
    scope = evidence._verified_issue_scope(REPO, ISSUE, _issue())
    assert scope is not None
    scope = deepcopy(scope)
    modify(scope)
    with pytest.raises(ValueError, match="issue scope"):
        evidence.validate_projection(_projection(scope), _payload())


def test_issue_scope_rendering_does_not_change_reason_for_selection():
    scope = evidence._verified_issue_scope(REPO, ISSUE, _issue())
    value = _projection(scope)
    payload = _payload()
    before = bridge._result_card(payload)
    after = bridge._result_card(payload, projection=value)
    reason = "**Why selected:** A task file path matched the lesson's documented area."
    assert reason in before and reason in after
    assert f"[Issue #{ISSUE}](https://github.com/{REPO}/issues/{ISSUE})" in after
    assert "**Linked issue scope (context, not a selection reason):**" in after
    assert f"`{PATH}`" in after
    assert "does not establish whether a lesson applies" in after
    assert "CKR6 selected this lesson because Issue" not in after
    assert "**Independent QA:** Not verified" in after
    assert "Linked issue scope" not in before


def test_verified_anchor_intersection_is_context_not_selection():
    scope = evidence._verified_issue_scope(REPO, ISSUE, _issue())
    value = _projection(scope)
    value["anchors"] = [{
        "lesson": "LL-53", "path": PATH, "kind": "function_definition",
        "name": "refresh", "start": 4, "end": 8, "changed_line": 5,
        "blob": "c" * 40,
    }]
    evidence.validate_projection(value, _payload())
    text = "\n".join(evidence.render_issue_scope(REPO, value))
    assert "**Issue-to-code overlap:**" in text
    assert "does not mean the issue metadata caused CKR6 to select the lesson" in text


def test_changed_issue_digest_or_revision_blocks_optional_projection(monkeypatch):
    scope = evidence._verified_issue_scope(REPO, ISSUE, _issue())
    projection = _projection(scope)
    subject = _projection(deepcopy(scope))
    event, envelope, github = {}, SimpleNamespace(), object()
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: deepcopy(subject))
    assert evidence.projection_is_current(event, envelope, projection, github) is True
    subject["issue_scope"]["body_sha256"] = "0" * 64
    assert evidence.projection_is_current(event, envelope, projection, github) is False
    subject.pop("issue_scope")
    assert evidence.projection_is_current(event, envelope, projection, github) is False


def test_missing_issue_metadata_never_invents_issue_scope():
    projection = _projection()
    assert evidence.validate_projection(projection, _payload()) == projection
    rendered = bridge._result_card(_payload(), projection=projection)
    assert "Linked issue scope" not in rendered
    assert "Why selected" in rendered


def test_scope_context_never_changes_selection_payload():
    payload = _payload()
    projection = _projection(evidence._verified_issue_scope(REPO, ISSUE, _issue()))
    before = dict(payload)
    card = bridge._result_card(payload, projection=projection)
    assert "Linked issue scope" in card
    assert payload == before
    assert payload["selected_lessons"] == before["selected_lessons"]


def _live_subject_inputs():
    sha = "a" * 40
    event = {"issue": {"number": 4308, "pull_request": {}},
             "comment": {"id": 777}}
    envelope = SimpleNamespace(
        task_reference=f"PR #4308 at {sha}; linked issue #4190.",
        repository=REPO,
        issue_number=4308,
    )
    pull = {
        "number": 4308, "state": "open",
        "body": "Part of #4190\nNon-closing: #4190",
        "title": "CKR6 result card",
        "head": {"sha": sha, "ref": "agent/card",
                 "repo": {"full_name": REPO}},
        "base": {"sha": "b" * 40, "ref": "main",
                 "repo": {"full_name": REPO}},
    }
    return event, envelope, pull


def test_real_pr_parser_links_verified_issue_scope_to_postback_only():
    event, envelope, pull = _live_subject_inputs()
    queried = []
    github = SimpleNamespace(
        read_pull=lambda n: (queried.append(("pull", n)), pull)[1],
        read_issue=lambda n: (queried.append(("issue", n)), _issue())[1],
    )
    projection = evidence.build_issue_scope_projection(event, envelope, github)
    assert projection is not None and projection["pr"] == 4308
    assert projection["issue"] == ISSUE
    assert projection["issue_scope"]["required_files"] == [PATH]
    assert projection["anchors"] == [] and projection["sources"] == {}
    assert queried == [("pull", 4308), ("issue", ISSUE)]


def test_wrong_live_issue_identity_blocks_issue_scope():
    event, envelope, pull = _live_subject_inputs()
    github = SimpleNamespace(read_pull=lambda _: pull,
                             read_issue=lambda _: _issue(number=4309))
    assert evidence.build_issue_scope_projection(event, envelope, github) is None


def test_ambiguous_pr_to_issue_claims_do_not_create_scope():
    event, envelope, pull = _live_subject_inputs()
    pull["body"] += "\nPart of #4200\n"
    github = SimpleNamespace(read_pull=lambda _: pull,
                             read_issue=lambda _: _issue())
    with pytest.raises(ValueError, match="ambiguous"):
        evidence.build_issue_scope_projection(event, envelope, github)


def test_changed_pr_head_refuses_issuer_context():
    event, envelope, pull = _live_subject_inputs()
    pull["head"]["sha"] = "d" * 40
    github = SimpleNamespace(read_pull=lambda _: pull,
                             read_issue=lambda _: _issue())
    with pytest.raises(ValueError, match="pr-head-not-current"):
        evidence.build_issue_scope_projection(event, envelope, github)


def test_missing_issue_metadata_still_binds_identity_without_scope():
    event, envelope, pull = _live_subject_inputs()
    github = SimpleNamespace(read_pull=lambda _: pull,
                             read_issue=lambda _: _issue(body=""))
    result = evidence.build_issue_scope_projection(event, envelope, github)
    assert result is not None
    assert result["issue"] == ISSUE
    assert "issue_scope" not in result


def test_issue_scope_preserves_legitimate_github_workflow_path():
    workflow = ".github/workflows/agent-os-ckr6.yml"
    record = _issue(_body(files=[workflow]))
    scope = evidence._verified_issue_scope(REPO, ISSUE, record)
    assert scope is not None and scope["required_files"] == [workflow]


def test_duplicate_issueplan_root_key_fails_closed():
    text = (
        "```yaml\n"
        "agent_os_issue_acceptance:\n"
        "  required_files:\n    - safe.py\n"
        "agent_os_issue_acceptance:\n"
        "  required_files:\n    - another.py\n"
        "```\n"
    )
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(text)) is None


def test_duplicate_yaml_required_files_key_fails_closed():
    text = _body(extra="  required_files:\n    - other.py\n")
    assert evidence._verified_issue_scope(REPO, ISSUE, _issue(text)) is None


def test_canonical_pr_parser_disagrees_with_gate_on_title_closing_reference():
    # The gate binds the parent from body; the existing canonical parser also
    # checks the title's GitHub-effective closing syntax before display.
    event, envelope, pull = _live_subject_inputs()
    pull["title"] = "Closes #4309"
    github = SimpleNamespace(read_pull=lambda _: pull, read_issue=lambda _: _issue())
    assert evidence.build_issue_scope_projection(event, envelope, github) is None


def test_exact_issue_scope_is_reread_before_card_postback():
    # The same existing GitHub reader is called again; a changed issue body
    # invalidates optional presentation context, not the selection result.
    event, envelope, pull = _live_subject_inputs()
    observed = []

    def issue_read(number):
        observed.append(number)
        if len(observed) == 1:
            return _issue()
        return _issue(_body(files=["another.py"]))

    github = SimpleNamespace(read_pull=lambda _: pull, read_issue=issue_read)
    projection = evidence.build_issue_scope_projection(event, envelope, github)
    assert projection is not None and projection["issue_scope"]["required_files"] == [PATH]
    assert not evidence.projection_is_current(event, envelope, projection, github)
    assert observed == [ISSUE, ISSUE]


@pytest.mark.parametrize(("case", "expected"), [
    ("overlap", ("src/hypothesis/test_properties.py",)),
    ("different-issue-scope", ()),
    ("different-pr-change", ()),
    ("truncated-comparison", ()),
])
def test_ci_retry_uses_only_verified_issue_files_changed_at_exact_head(case, expected):
    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "failed-repair", "repository": REPO, "issue_number": 4308,
        "task_reference": ref.task_reference, "attempt_id": "ci-1-attempt-1",
        "failed_hypothesis": "Validation should pass", "result_summary": "Validation failed",
        "repair_context": "ci-diagnosis",
    })
    target = "src/hypothesis/test_properties.py"
    required = "src/other.py" if case == "different-issue-scope" else target
    changed = "src/other.py" if case == "different-pr-change" else target

    def compare(base, head):
        assert (base, head) == ("b" * 40, "a" * 40)
        return {
            "files": [{"filename": changed, "status": "modified"}],
            "truncated": case == "truncated-comparison",
        }

    github = SimpleNamespace(
        read_pull=lambda _: pull,
        read_issue=lambda _: _issue(_body(files=[required])),
        read_base_comparison=compare,
    )
    enriched = bridge._with_verified_ci_paths(event, envelope, github)
    assert bridge._request(enriched).target_path_hints == expected
    assert enriched.attempt_id == envelope.attempt_id
    assert envelope.target_path_hints == ()

    from agent_memory_context_manager.coding_knowledge_selection import (
        CodingKnowledgeCandidate, KnowledgeCurrentness, select_coding_knowledge,
    )

    candidate = CodingKnowledgeCandidate(
        knowledge_id="LL-53", source_system="notion", source_revision="rev-1",
        currentness=KnowledgeCurrentness.CURRENT, name="Hypothesis",
        ecosystem="python", library_name="hypothesis", capability_kind="property-based-testing",
        keywords=("shrinking",), use_when=("Use for generated invariant coverage.",),
        avoid_when=("Avoid when examples are clearer.",), version_scope="6.x",
        qualification_ref="#1138", canonical_github_refs=(),
        evidence_refs=("tests/reference.py",), authority_conflict=False,
    )
    selected = select_coding_knowledge(bridge._request(enriched), (candidate,))
    assert selected.knowledge_refs == (("LL-53",) if expected else ())


def test_execute_cli_passes_path_b_hints_to_failed_repair_without_a_card(tmp_path, monkeypatch):
    import json
    import sys

    event, ref, pull = _live_subject_inputs()
    event.update(repository={"full_name": REPO}, action="created")
    event["comment"].update(user={"login": "Blummer92"}, body=bridge.COMMAND_PREFIX + json.dumps({
        "operation": "failed-repair", "repository": REPO, "issue_number": 4308,
        "task_reference": ref.task_reference, "attempt_id": "ci-1-attempt-1",
        "failed_hypothesis": "Validation should pass", "result_summary": "Validation failed",
        "repair_context": "ci-diagnosis",
    }))
    fixture = tmp_path / "event.json"
    fixture.write_text(json.dumps(event))
    output = tmp_path / "result.json"
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    monkeypatch.setattr(sys, "argv", [
        "ckr6", "--event", str(fixture), "--repository", REPO, "--phase", "execute",
        "--retrieval-required", "true", "--output", str(output),
    ])
    monkeypatch.setattr(evidence, "github_reader", lambda *_: SimpleNamespace(
        read_pull=lambda _: pull,
        read_issue=lambda _: _issue(),
        read_base_comparison=lambda *_: {"files": [{"filename": PATH, "status": "modified"}]},
    ))

    def execute(envelope, **kwargs):
        assert envelope.target_path_hints == (PATH,)
        assert kwargs["retrieval_required"] is True
        return {"operation": "failed-repair"}

    monkeypatch.setattr(bridge, "execute_envelope", execute)
    assert bridge.main() == 0
    assert json.loads(output.read_text()) == {"operation": "failed-repair"}


def test_phase1_issue_start_context_is_exact_head_and_task_scoped(monkeypatch):
    from agent_memory_context_manager.coding_knowledge_selection import StructuralFinding

    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": REPO, "issue_number": 4308,
        "task_reference": ref.task_reference, "target_path_hints": [],
    })
    finding = StructuralFinding(
        source_path=PATH, kind="function_definition", name="safe_function",
        line_start=8, line_end=16, column_start=0, column_end=8,
        blob_sha1="c" * 40, head_sha="a" * 40, base_sha="b" * 40,
    )
    from agent_os_execution_service import ckr6_card_evidence as evidence_module

    monkeypatch.setattr(
        evidence_module, "_changed_definitions",
        lambda *args: ((finding,), {PATH: frozenset({12})}),
    )
    reads = []
    github = SimpleNamespace(
        read_pull=lambda _: (reads.append("pull"), deepcopy(pull))[1],
        read_issue=lambda _: _issue(),
        read_base_comparison=lambda *_: {
            "truncated": False, "files": [
                {"filename": PATH, "status": "modified", "sha": "c" * 40}
            ],
        },
    )
    enriched, findings = bridge._verified_issue_start_pr_context(event, envelope, github)
    assert enriched.target_path_hints == (PATH,)
    assert findings == (finding,)
    assert envelope.target_path_hints == ()
    assert reads == ["pull", "pull"], "must revalidate PR head after discovery"


def test_phase1_issue_start_context_refuses_stale_head_after_comparison():
    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": REPO, "issue_number": 4308,
        "task_reference": ref.task_reference,
    })
    calls = []

    def read_pull(number):
        calls.append(number)
        changed = deepcopy(pull)
        if len(calls) > 1:
            changed["head"]["sha"] = "d" * 40
        return changed

    github = SimpleNamespace(
        read_pull=read_pull,
        read_issue=lambda _: _issue(),
        read_base_comparison=lambda *_: {
            "truncated": False, "files": [
                {"filename": PATH, "status": "modified", "sha": "c" * 40}
            ],
        },
    )
    with pytest.raises(ValueError, match="pr-head-not-current|stale"):
        bridge._verified_issue_start_pr_context(event, envelope, github)


def test_phase1_issue_start_context_never_uses_truncated_compare():
    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": REPO, "issue_number": 4308,
        "task_reference": ref.task_reference,
    })
    for changed_files in (
        {"truncated": True, "files": [{"filename": PATH, "status": "modified"}]},
        {"truncated": False, "files": [
            {"filename": PATH, "status": "modified"} for _ in range(300)
        ]},
    ):
        github = SimpleNamespace(
            read_pull=lambda _: deepcopy(pull),
            read_issue=lambda _: _issue(),
            read_base_comparison=lambda *_: changed_files,
        )
        enriched, findings = bridge._verified_issue_start_pr_context(
            event, envelope, github,
        )
        assert enriched == envelope
        assert findings == ()


def test_phase1_cli_only_injects_verified_context_when_enabled(monkeypatch, tmp_path):
    import json
    import sys
    from agent_memory_context_manager.coding_knowledge_selection import StructuralFinding

    event, ref, _ = _live_subject_inputs()
    event.update(repository={"full_name": REPO}, action="created")
    event["comment"].update(user={"login": "Blummer92"}, body=bridge.COMMAND_PREFIX + json.dumps({
        "operation": "issue-start", "repository": REPO,
        "issue_number": 4308, "task_reference": ref.task_reference,
    }))
    input_file = tmp_path / "event.json"
    input_file.write_text(json.dumps(event))
    output_file = tmp_path / "result.json"
    finding = StructuralFinding(
        source_path=PATH, kind="function_definition", name="safe_function",
        line_start=8, line_end=16, column_start=0, column_end=8,
        blob_sha1="c" * 40, head_sha="a" * 40, base_sha="b" * 40,
    )
    from agent_os_execution_service import ckr6_card_evidence as evidence_module
    monkeypatch.setattr(evidence_module, "github_reader", lambda *_: object())
    called = []
    monkeypatch.setattr(
        bridge, "_verified_issue_start_pr_context",
        lambda event, envelope, github: (
            bridge.Ckr6Envelope(**{
                field: getattr(envelope, field)
                for field in bridge.Ckr6Envelope.__dataclass_fields__
                if field != "target_path_hints"
            }, target_path_hints=(PATH,)), (finding,),
        ),
    )

    def execute(envelope, **kwargs):
        called.append((envelope, kwargs))
        return {"operation": "issue-start"}

    monkeypatch.setattr(bridge, "execute_envelope", execute)
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    monkeypatch.setattr(sys, "argv", [
        "ckr6", "--event", str(input_file), "--repository", REPO,
        "--phase", "execute", "--retrieval-required", "true",
        "--output", str(output_file),
    ])
    monkeypatch.delenv("AGENT_OS_CKR6_ISSUE_START_PR_CONTEXT", raising=False)
    assert bridge.main() == 0
    assert called[-1][0].target_path_hints == ()
    assert "structural_findings" not in called[-1][1]

    monkeypatch.setenv("AGENT_OS_CKR6_ISSUE_START_PR_CONTEXT", "enabled")
    assert bridge.main() == 0
    assert called[-1][0].target_path_hints == (PATH,)
    assert called[-1][1]["structural_findings"] == (finding,)


@pytest.mark.parametrize("extra", [
    "README.md", ".github/workflows/ci.yml", "data/sample.json",
    "src/stubs.pyi", "src/my module.py", "old_notes.md",
])
def test_phase1_mixed_file_types_keep_python_hints_and_findings(monkeypatch, extra):
    from agent_memory_context_manager.coding_knowledge_selection import StructuralFinding

    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": REPO,
        "issue_number": 4308, "task_reference": ref.task_reference,
    })
    finding = StructuralFinding(
        source_path=PATH, kind="function_definition", name="safe_function",
        line_start=8, line_end=16, column_start=0, column_end=8,
        blob_sha1="c" * 40, head_sha="a" * 40, base_sha="b" * 40,
    )
    monkeypatch.setattr(
        evidence, "_changed_definitions",
        lambda *args: ((finding,), {PATH: frozenset({12})}),
    )
    github = SimpleNamespace(
        read_pull=lambda _: deepcopy(pull),
        read_issue=lambda _: _issue(),
        read_base_comparison=lambda *_: {
            "truncated": False, "files": [
                {"filename": PATH, "status": "modified", "sha": "c" * 40},
                {"filename": extra, "status": (
                    "removed" if extra == "old_notes.md" else "modified"
                ), "sha": "d" * 40},
            ],
        },
    )
    enriched, findings = bridge._verified_issue_start_pr_context(event, envelope, github)
    assert enriched.target_path_hints == (PATH,)
    assert findings == (finding,)


def test_phase1_non_python_required_file_yields_path_hint_not_ast(monkeypatch):
    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": REPO,
        "issue_number": 4308, "task_reference": ref.task_reference,
    })
    def no_python_definitions(*args):
        raise AssertionError("non-Python files are not AST candidates")
    monkeypatch.setattr(evidence, "_changed_definitions", no_python_definitions)
    github = SimpleNamespace(
        read_pull=lambda _: deepcopy(pull),
        read_issue=lambda _: _issue(_body(files=["README.md"])),
        read_base_comparison=lambda *_: {
            "truncated": False,
            "files": [{"filename": "README.md", "status": "modified"}],
        },
    )
    enriched, findings = bridge._verified_issue_start_pr_context(event, envelope, github)
    assert enriched.target_path_hints == ("README.md",)
    assert findings == ()


@pytest.mark.parametrize("blob", [None, "not-a-blob", "C" * 40, 12])
def test_phase1_invalid_python_blob_abstains_without_path_hints(blob):
    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": REPO,
        "issue_number": 4308, "task_reference": ref.task_reference,
    })
    github = SimpleNamespace(
        read_pull=lambda _: deepcopy(pull),
        read_issue=lambda _: _issue(),
        read_base_comparison=lambda *_: {
            "truncated": False,
            "files": [{"filename": PATH, "status": "modified", "sha": blob}],
        },
    )
    enriched, findings = bridge._verified_issue_start_pr_context(event, envelope, github)
    assert enriched == envelope
    assert findings == ()


@pytest.mark.parametrize(("binding", "value"), [
    ("source_path", "src/unverified.py"),
    ("head_sha", "d" * 40),
    ("blob_sha1", "e" * 40),
])
def test_phase1_rejects_unbound_structural_findings(monkeypatch, binding, value):
    from dataclasses import replace
    from agent_memory_context_manager.coding_knowledge_selection import StructuralFinding

    event, ref, pull = _live_subject_inputs()
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": REPO,
        "issue_number": 4308, "task_reference": ref.task_reference,
    })
    finding = StructuralFinding(
        source_path=PATH, kind="function_definition", name="safe_function",
        line_start=8, line_end=16, column_start=0, column_end=8,
        blob_sha1="c" * 40, head_sha="a" * 40, base_sha="b" * 40,
    )
    wrong = replace(finding, **{binding: value})
    monkeypatch.setattr(
        evidence, "_changed_definitions",
        lambda *args: ((wrong,), {PATH: frozenset({12}), "src/unverified.py": frozenset({12})}),
    )
    github = SimpleNamespace(
        read_pull=lambda _: deepcopy(pull),
        read_issue=lambda _: _issue(),
        read_base_comparison=lambda *_: {
            "truncated": False,
            "files": [{"filename": PATH, "status": "modified", "sha": "c" * 40}],
        },
    )
    enriched, findings = bridge._verified_issue_start_pr_context(event, envelope, github)
    assert enriched.target_path_hints == (PATH,)
    assert findings == ()


@pytest.mark.parametrize("exc", [
    ValueError("pr-head-not-current: sensitive message"),
    ValueError("ckr6-issue-link-ambiguous"),
    RuntimeError("github transport failed"),
    OSError("network unavailable"),
    Exception("structural-context-oversized"),
])
def test_phase1_optional_context_errors_do_not_abort_governed_cli(
    monkeypatch, tmp_path, capsys, exc,
):
    import json
    import sys
    event, ref, _ = _live_subject_inputs()
    event.update(repository={"full_name": REPO}, action="created")
    event["comment"].update(
        user={"login": "Blummer92"},
        body=bridge.COMMAND_PREFIX + json.dumps({
            "operation": "issue-start", "repository": REPO,
            "issue_number": 4308, "task_reference": ref.task_reference,
        }),
    )
    event_file = tmp_path / "event.json"
    output = tmp_path / "result.json"
    event_file.write_text(json.dumps(event))
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    monkeypatch.setenv("AGENT_OS_CKR6_ISSUE_START_PR_CONTEXT", "enabled")
    monkeypatch.setattr(evidence, "github_reader", lambda *_: object())

    def raise_optional(*_):
        raise exc
    monkeypatch.setattr(bridge, "_verified_issue_start_pr_context", raise_optional)
    called = []
    def execute(envelope, **kwargs):
        called.append((envelope, kwargs))
        return {"operation": "issue-start", "status": "insufficient"}
    monkeypatch.setattr(bridge, "execute_envelope", execute)
    monkeypatch.setattr(sys, "argv", [
        "ckr6", "--event", str(event_file), "--repository", REPO,
        "--phase", "execute", "--retrieval-required", "true",
        "--output", str(output),
    ])
    assert bridge.main() == 0
    assert json.loads(output.read_text()) == {
        "operation": "issue-start", "status": "insufficient",
    }
    assert len(called) == 1
    assert called[0][0].target_path_hints == ()
    assert "structural_findings" not in called[0][1]
    stderr = capsys.readouterr().err
    assert "ckr6-issue-start: verified-context-unavailable" in stderr
    assert "sensitive message" not in stderr
