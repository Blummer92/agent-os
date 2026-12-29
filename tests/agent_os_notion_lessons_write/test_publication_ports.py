"""The four publisher ports, built only from the owner's policy and the staged review."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest

from agent_os_execution_service.ckr6_production import lesson_review
from scripts.agent_os_notion_lessons_write import protected_publisher, publication_ports as ports, publisher_service
from scripts.agent_os_notion_lessons_write.auto_publish import reviewed_entry_digest
from tests.agent_os_notion_lessons_write.test_learning_connection import EVENT, stage

SOURCE = "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12
MAIN = "f" * 40


@pytest.fixture(autouse=True)
def independent_collector(monkeypatch):
    """These tests cover the route as it works once a trusted collector exists. It ships switched off."""
    monkeypatch.setattr(lesson_review, "INDEPENDENT_REGRESSION_EVIDENCE", True)


def reviewed_stage():
    value = stage()
    draft = value["outcome"]["lesson_proposal"]["catalog_entry_draft"]["properties"]
    ref = f"https://github.com/Blummer92/agent-os/pull/4202/commits/{'b' * 40}#regression-{'1' * 64}"
    happened, cause = "It happened.", "Because."
    draft["What Happened"] = f"{happened} Diagnosis: {cause}"
    value["outcome"]["lesson_proposal"]["evidence_refs"] = [ref]
    value["rule_review"] = {
        "state": "accepted", "reviewer": "automatic:fake-model", "prompt_sha256": "2" * 64, "regression_ref": ref,
        "statement": {
            "lesson_summary": draft["Lesson Learned"], "what_happened": happened, "root_cause": cause,
            "what_to_do_next_time": draft["What To Do Next Time"], "guardrail": draft["Guardrail"],
            "area": "Agent OS", "supporting_cases": ["git copies keep their source", "never applies to styles"],
            "positive_tasks": [{"task": "p1", "keywords": ["git copies"]}, {"task": "p2", "keywords": ["source"]}],
            "hard_negative_tasks": [{"task": "n1", "keywords": ["styles"]}, {"task": "n2", "keywords": ["x"]}]}}
    return value


@pytest.fixture
def owner(tmp_path, monkeypatch):
    folder = tmp_path / "owner"
    folder.mkdir(mode=0o700)
    state = {"stage": reviewed_stage()}

    def install(mode=0o600, **fields):
        value = {"schema": ports.SCHEMA, "policy_revision": "policy-r1", "source_id": SOURCE,
                 "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                 "reviewers": ["automatic:fake-model"], **fields}
        path = folder / "policy.json"
        path.write_text(json.dumps({k: v for k, v in value.items() if v is not None}))
        path.chmod(mode)
        monkeypatch.setenv(ports.POLICY_ENV, str(path))
        return path

    class Reader:
        def __init__(self, path, *, journal_uid):
            assert (path, journal_uid) == ("/run/journal.sock", 1234)

        def read_staged_learning(self, key):
            return deepcopy(state["stage"]) if key == EVENT else None

    monkeypatch.setattr(protected_publisher, "JournalReader", Reader)
    monkeypatch.setenv("AGENT_OS_LEARNING_JOURNAL_SOCKET", "/run/journal.sock")
    monkeypatch.setenv("AGENT_OS_LEARNING_JOURNAL_UID", "1234")
    install()
    install.state = state
    return install


def full_digest(value):
    statement = value["rule_review"]["statement"]
    draft = value["outcome"]["lesson_proposal"]["catalog_entry_draft"]["properties"]
    return reviewed_entry_digest({"target_lesson_id": None, "properties": {
        **draft, "Area": statement["area"], "Supporting Cases": "; ".join(statement["supporting_cases"])}})


def test_the_qualification_comes_from_the_staged_review_alone(owner):
    value = owner.state["stage"]
    proof = ports.read_novel_qualification(EVENT)
    assert (proof.event_key, proof.assignment_id, proof.head_sha, proof.source_id) == (
        EVENT, value["assignment_id"], value["head_sha"], SOURCE)
    assert proof.proposal_digest == reviewed_entry_digest(
        value["outcome"]["lesson_proposal"]["catalog_entry_draft"])
    assert dict(proof.independent_metadata) == {
        "Area": "Agent OS", "Supporting Cases": "git copies keep their source; never applies to styles"}
    assert [r.task_reference for r in proof.positive_requests] == ["p1", "p2"]
    assert [r.task_reference for r in proof.hard_negative_requests] == ["n1", "n2"]
    link = value["outcome"]["lesson_proposal"]["catalog_entry_draft"]["properties"]["Source Link"]
    for request in proof.positive_requests + proof.hard_negative_requests:
        assert request.canonical_rule_refs == (link,) and request.specialized_knowledge_required is True
        assert request.known_knowledge_refs == () and request.ecosystem_hints == ("python",)


def grant(owner, **changes):
    value = owner.state["stage"]
    digest = changes.pop("digest") if "digest" in changes else full_digest(value)
    args = dict(key=EVENT, stage=deepcopy(value), head=MAIN, source=SOURCE, digest=digest, policy_revision="policy-r1")
    return ports.novel_grant_is_current(*{**args, **changes}.values())


def test_a_current_standing_grant_covers_only_the_exact_reviewed_content(owner):
    assert ports.policy_is_current("policy-r1", SOURCE) is True
    assert ports.novel_policy_is_current("policy-r1", SOURCE, "0" * 64) is True
    assert grant(owner) is True
    assert grant(owner, digest="0" * 64) is False
    assert grant(owner, key="ckr6-learning-v1:" + "0" * 64) is False
    assert grant(owner, stage={**owner.state["stage"], "pr_number": 9}) is False
    assert grant(owner, source="b" * 8 + SOURCE[8:]) is False
    assert grant(owner, policy_revision="policy-r2") is False


@pytest.mark.parametrize("fields", [
    {"schema": "x"}, {"policy_revision": "policy-r2"}, {"source_id": "b" * 8 + SOURCE[8:]},
    {"expires_at": "2026-01-01T00:00:00+00:00"}, {"expires_at": "2099-01-01T00:00:00"}, {"expires_at": None},
    {"reviewers": []}, {"reviewers": "automatic:fake-model"}, {"reviewers": None}, {"extra": True}, {"mode": 0o666},
])
def test_no_current_policy_means_no_authority(owner, fields):
    owner(**fields)
    assert ports.policy_is_current("policy-r1", SOURCE) is False
    assert ports.novel_policy_is_current("policy-r1", SOURCE, "0" * 64) is False
    assert grant(owner) is False


def test_removing_the_policy_revokes_it_at_once(owner, monkeypatch):
    path = owner()
    assert grant(owner) is True
    path.unlink()
    assert grant(owner) is False and ports.policy_is_current("policy-r1", SOURCE) is False
    monkeypatch.delenv(ports.POLICY_ENV)
    assert ports.policy_is_current("policy-r1", SOURCE) is False


def another_head(value):
    """A proven test, listed as evidence, but for a commit that is not the staged head."""
    ref = value["rule_review"]["regression_ref"].replace("b" * 40, "c" * 40)
    value["rule_review"]["regression_ref"] = ref
    value["outcome"]["lesson_proposal"]["evidence_refs"] = [ref]


@pytest.mark.parametrize("damage", [
    another_head,
    lambda s: s.pop("rule_review"),
    lambda s: s["rule_review"].update(state="declined"),
    lambda s: s["rule_review"].update(reviewer="automatic:other"),
    lambda s: s["rule_review"].update(regression_ref="https://github.com/x#regression-" + "1" * 64),
    lambda s: s["outcome"]["lesson_proposal"].update(evidence_refs=[]),
    lambda s: s["rule_review"]["statement"].update(guardrail="Something else entirely."),
    lambda s: s["rule_review"]["statement"].update(what_happened="Something else."),
    lambda s: s["rule_review"]["statement"].update(lesson_summary="Something else."),
    lambda s: s["rule_review"]["statement"].update(what_to_do_next_time="Something else."),
    lambda s: s["rule_review"]["statement"].update(positive_tasks=[]),
    lambda s: s["outcome"]["lesson_proposal"]["publication_review"].update(verdict="human-review"),
    lambda s: s.update(publication_authorized=True),
])
def test_a_record_without_its_own_accepted_review_is_neither_qualified_nor_granted(owner, damage):
    damage(owner.state["stage"])
    with pytest.raises(Exception):
        ports.read_novel_qualification(EVENT)
    try:
        digest = full_digest(owner.state["stage"])
    except KeyError:
        digest = "0" * 64
    assert grant(owner, digest=digest) is False


def test_without_a_trusted_collector_no_review_can_be_granted(owner, monkeypatch):
    # F-05: manual is not an exemption while the regression evidence itself
    # is not independent; the docs say a manual reviewer is not asked either.
    monkeypatch.setattr(lesson_review, "INDEPENDENT_REGRESSION_EVIDENCE", False)
    assert grant(owner) is False
    with pytest.raises(Exception, match="staged-review-unverified"):
        ports.read_novel_qualification(EVENT)
    owner(reviewers=["manual"])
    owner.state["stage"]["rule_review"]["reviewer"] = "manual"
    assert grant(owner) is False
    with pytest.raises(Exception, match="staged-review-unverified"):
        ports.read_novel_qualification(EVENT)


def test_the_owner_installs_them_with_one_line(owner, tmp_path, monkeypatch):
    installed = tmp_path / "owner" / "bindings.py"
    installed.write_text(
        "from scripts.agent_os_notion_lessons_write.publication_ports import load_publication_ports\n")
    installed.chmod(0o600)
    monkeypatch.setattr(publisher_service, "PROVIDERS_FILE", installed)
    monkeypatch.setenv("AGENT_OS_LEARNING_PUBLISH_ENABLED", "false")
    assert publisher_service._installed_ports() == {"policy_is_current": None}
    monkeypatch.setenv("AGENT_OS_LEARNING_PUBLISH_ENABLED", "true")
    assert set(publisher_service._installed_ports()) == publisher_service._PORTS


# F-11 repair regressions (PR #4514 QA): the grant binds a well-formed head,
# reads the policy once, rejects duplicate JSON keys, and fails finitely.
@pytest.mark.parametrize("head", ["not-a-sha", "", "F" * 40, None, 17])
def test_a_grant_never_covers_a_malformed_head(owner, head):
    assert grant(owner) is True
    assert grant(owner, head=head) is False


def test_duplicate_policy_keys_are_refused(owner):
    path = owner()
    path.write_text('{"reviewers": [], ' + path.read_text()[1:])
    assert ports.policy_is_current("policy-r1", SOURCE) is False
    assert grant(owner) is False


def test_a_grant_reads_the_policy_once_as_one_snapshot(owner, monkeypatch):
    path = owner()
    real_policy, calls = ports._policy, []

    def swapping_policy():
        calls.append(1)
        value = real_policy()
        if len(calls) == 1:
            # Revoke the reviewer after the grant's only policy read, under
            # the same revision: the grant must not mix two policy states.
            revoked = json.loads(path.read_text())
            revoked["reviewers"] = ["manual"]
            path.write_text(json.dumps(revoked))
        return value

    monkeypatch.setattr(ports, "_policy", swapping_policy)
    assert grant(owner) is True
    assert len(calls) == 1
    monkeypatch.setattr(ports, "_policy", real_policy)
    assert grant(owner) is False  # the revocation binds the next grant


@pytest.mark.parametrize("fields", [
    {"expires_at": "not-a-date"}, {"expires_at": 17}, {"policy_revision": 17},
    {"policy_revision": ""}, {"source_id": "not-a-notion-id"},
])
def test_policy_errors_are_finite(owner, fields):
    from scripts.agent_os_notion_lessons_write.admission import WriteBlocked

    owner(**fields)
    with pytest.raises(WriteBlocked, match="^standing-policy-(invalid|expired)$"):
        ports._policy()
    assert ports.policy_is_current("policy-r1", SOURCE) is False


def test_a_missing_policy_file_is_a_finite_error(owner, monkeypatch):
    from scripts.agent_os_notion_lessons_write.admission import WriteBlocked

    monkeypatch.delenv(ports.POLICY_ENV)
    with pytest.raises(WriteBlocked, match="^standing-policy-invalid$"):
        ports._policy()


def test_an_unreadable_staged_record_is_a_finite_error(monkeypatch):
    # Ready-CI repair: this code is classified non-diagnostic in
    # test_sanitize_receipt's snapshot; it must stay finite and exact.
    from scripts.agent_os_notion_lessons_write.admission import WriteBlocked

    monkeypatch.delenv("AGENT_OS_LEARNING_JOURNAL_SOCKET", raising=False)
    monkeypatch.delenv("AGENT_OS_LEARNING_JOURNAL_UID", raising=False)
    with pytest.raises(WriteBlocked, match="^staged-learning-unavailable$"):
        ports._staged("event-key")
