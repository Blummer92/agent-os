"""Offline qualification of independently verified, dormant QA draft writes."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from threading import Barrier, Lock

import pytest

from scripts.agent_os_notion_lessons_write.admission import REPOSITORY
from scripts.agent_os_notion_lessons_write.catalog import PROTECTED_FIELDS, SUPPORTING_SOURCE_LINKS
from scripts.agent_os_notion_lessons_write.create_reservation import title_reservation_ref
from scripts.agent_os_notion_lessons_write.qa_draft import VerifiedQAFinding, capture_dormant_qa_draft
from tests.agent_os_notion_lessons_write.test_writer import Client, SOURCE_ID

HEAD = "a" * 40
PR = 14
FINDING = "qa-19"
EVIDENCE = f"https://github.com/{REPOSITORY}/issues/41"


def finding(**changes):
    candidate = {
        "source_reference": "Independent review of exact provider handoff",
        "signal": "substantive-review-finding",
        "failure_signature": "readback-accepted-stale-row",
        "ecosystem": "agent-os",
        "capability_kind": "failure-avoidance",
        "lesson_summary": "Verify identity after a readback",
        "what_happened": "A validation review found identity was not compared after the readback.",
        "severity": "High",
        "owner_agent": "github-service-agent",
        "canonical_github_refs": [],
        "evidence_refs": [EVIDENCE],
        "what_to_do_next_time": "Compare the bound identity with the authoritative readback.",
        "guardrail": "A status flag alone cannot prove exact readback.",
        "reusable_rule_proven": True,
    }
    value = VerifiedQAFinding(REPOSITORY, PR, HEAD, FINDING, True, "reading an exact bound row",
                              "listing rows for a nonbinding observation", candidate)
    return replace(value, **changes)


class DormantClient(Client):
    def __init__(self):
        super().__init__()
        self.schema_value["properties"]["Learning Type"]["select"]["options"] += [{"name": "QA feedback"}]
        self.default_status = "New"
        self.default_surface = False

    def create(self, intended):
        receipt = super().create(intended)
        self.page["properties"]["Status"]["select"] = (
            None if self.default_status is None else {"name": self.default_status}
        )
        self.page["properties"]["Surface Before Work?"]["checkbox"] = self.default_surface
        return receipt

    def update(self, page_id, intended):
        pytest.fail("QA must never update an existing Notion page")


class Reservation:
    def __init__(self):
        self.lock = Lock()
        self.keys = set()
        self.attempts = []

    def __call__(self, finding_key, title_key):
        with self.lock:
            self.attempts.append((finding_key, title_key))
            if {finding_key, title_key} & self.keys:
                return False
            self.keys.update((finding_key, title_key))
            return True


def execute(client, *, reading=None, existing_reservation=None, defaults=None, request=None):
    selected = finding() if request is None else request
    reserve = Reservation() if existing_reservation is None else existing_reservation
    read = reading if reading is not None else lambda pr, key: selected
    guaranteed = defaults if defaults is not None else lambda source: source == SOURCE_ID
    return capture_dormant_qa_draft(
        pr_number=PR, expected_head=selected.head_sha, finding_id=selected.finding_id,
        client=client, read_verified_finding=read, guarantees_dormant_defaults=guaranteed,
        reserve_both_once=reserve,
    )


def test_protected_qa_uses_the_shared_create_and_exact_dormant_readback():
    client, reserve = DormantClient(), Reservation()
    seen = []

    def read(pr, key):
        seen.append((pr, key))
        return finding()

    result = execute(client, reading=read, existing_reservation=reserve)
    assert result["status"] == "persisted", result
    assert result["draft_disposition"] == "created"
    assert result["write_attempts"] == 1 and result["readback_verified"] is True
    assert len(client.sent) == 1
    assert seen == [(PR, FINDING)] * 3
    sent, = client.sent
    assert PROTECTED_FIELDS.isdisjoint(sent)
    assert sent["Source Link"]["url"] == f"https://github.com/{REPOSITORY}/pull/{PR}"
    assert sent[SUPPORTING_SOURCE_LINKS]["rich_text"][0]["text"]["content"] == EVIDENCE
    happened = sent["What Happened"]["rich_text"][0]["text"]["content"]
    assert f"Independently tested commit: {HEAD}." in happened
    body = sent["Guardrail"]["rich_text"][0]["text"]["content"]
    assert "Apply when:" in body and "Do not apply when:" in body
    assert result["activation_prerequisites"]["missing_owner_activation"] == ["Surface Before Work?"]
    assert reserve.attempts[0][1] == title_reservation_ref(finding().candidate["lesson_summary"])


@pytest.mark.parametrize("change,reason", [
    ({"head_sha": "b" * 40}, "qa-draft-evidence-binding-mismatch"),
    ({"repository": "Other/agent-os"}, "qa-draft-evidence-binding-mismatch"),
    ({"pull_request_number": PR + 1}, "qa-draft-evidence-binding-mismatch"),
    ({"finding_id": "other"}, "qa-draft-evidence-binding-mismatch"),
    ({"public_safe": False}, "qa-draft-independent-evidence-unavailable"),
    ({"trigger": " "}, "qa-draft-applicability-invalid"),
    ({"trigger": "listing rows for a nonbinding observation"}, "qa-draft-applicability-invalid"),
])
def test_unbound_or_ambiguous_evidence_never_reads_notion(change, reason):
    client = DormantClient()
    result = execute(client, reading=lambda pr, key: finding(**change))
    assert result["reason_code"] == reason
    assert result["write_attempts"] == 0 and not client.calls


def test_unproven_ckr5_rule_and_unverified_dormant_defaults_never_reserve():
    client, reserve = DormantClient(), Reservation()
    failed = finding(candidate={**finding().candidate, "reusable_rule_proven": False})
    assert execute(client, request=failed, existing_reservation=reserve)["reason_code"] == "qa-draft-finding-not-reusable"
    assert not client.calls
    result = execute(client, existing_reservation=reserve, defaults=lambda _source: False)
    assert result["reason_code"] == "qa-draft-dormant-defaults-unverified"
    assert not reserve.attempts and not client.sent


@pytest.mark.parametrize("status,surface", [(None, False), ("Applied", False), ("New", True)])
def test_drift_on_readback_is_uncertain_not_a_success(status, surface):
    client = DormantClient()
    client.default_status, client.default_surface = status, surface
    result = execute(client)
    assert result["status"] == "uncertain"
    assert result["reason_code"] == "protected-field-present-after-create"
    assert result["write_attempts"] == 1 and not result["readback_verified"]


def test_head_change_after_reservation_never_retries_or_creates():
    client, reserve = DormantClient(), Reservation()

    def read(pr, key):
        return finding(head_sha=("b" * 40 if reserve.attempts else HEAD))

    first = execute(client, reading=read, existing_reservation=reserve)
    assert first["reason_code"] == "qa-draft-evidence-binding-mismatch"
    assert not client.sent
    second = execute(client, existing_reservation=reserve)
    assert second["reason_code"] == "qa-draft-reservation-refused"
    assert not client.sent


def test_uncertain_write_cannot_rearm_by_renaming_the_finding_or_using_the_title():
    client, reserve = DormantClient(), Reservation()
    client.raise_mutation = True
    first = execute(client, existing_reservation=reserve)
    assert first["status"] == "uncertain" and first["write_attempts"] == 1
    assert first["draft_disposition"] == "write-unconfirmed"
    renamed = finding(candidate={**finding().candidate, "lesson_summary": "Read back and check identity"})
    second = execute(client, request=renamed, existing_reservation=reserve)
    assert second["reason_code"] == "qa-draft-reservation-refused"
    third = execute(client, request=finding(finding_id="qa-other"), existing_reservation=reserve)
    assert third["reason_code"] == "qa-draft-reservation-refused"
    assert len(client.sent) == 1


def test_visible_replay_recovers_duplicate_before_any_second_create():
    client, reserve = DormantClient(), Reservation()
    assert execute(client, existing_reservation=reserve)["draft_disposition"] == "created"
    client.rows = [deepcopy(client.page)]
    replay = execute(client, existing_reservation=reserve)
    assert replay["draft_disposition"] == "duplicate"
    assert replay["write_attempts"] == 0 and len(client.sent) == 1


def test_concurrent_same_finding_cannot_create_twice_during_read_visibility_lag():
    reserve = Reservation()
    barrier = Barrier(2)

    def reserve_together(finding_key, title_key):
        barrier.wait(timeout=5)
        return reserve(finding_key, title_key)

    left, right = DormantClient(), DormantClient()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(execute, left, existing_reservation=reserve_together)
        b = pool.submit(execute, right, existing_reservation=reserve_together)
        outcomes = [a.result(timeout=5), b.result(timeout=5)]
    assert sum(len(client.sent) for client in (left, right)) == 1
    assert {x["draft_disposition"] for x in outcomes} == {"created", "write-unconfirmed"}


def test_semantic_duplicate_with_different_title_never_reaches_create():
    client, reserve = DormantClient(), Reservation()
    assert execute(client, existing_reservation=reserve)["draft_disposition"] == "created"
    original = deepcopy(client.page)
    original["properties"]["Lesson Learned"]["title"][0]["text"]["content"] = "Verify identity following a readback"
    client.page, client.rows = original, [original]
    client.find_exact = lambda _title: {"results": [], "has_more": False}
    result = execute(client, existing_reservation=reserve)
    assert result["draft_disposition"] == "duplicate"
    assert result["write_attempts"] == 0 and len(client.sent) == 1


@pytest.mark.parametrize("terminal", [True, False], ids=["later-duplicate", "scan-not-terminal"])
def test_dormant_create_never_trusts_only_the_first_catalog_page(terminal):
    """LL-18: prove the bounded scan reached the end before creating."""
    from scripts.agent_os_notion_lessons_write.catalog import REQUEST_ID
    from scripts.agent_os_notion_lessons_write.live import LiveLessonsClient
    from tests.agent_os_notion_lessons_write.test_semantic_snapshot import OTHER, row
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    calls = []
    reserve = Reservation()
    later_duplicate = row(222, "Verify identity following a readback", 222)
    first_page = [row(i, OTHER, i) for i in range(1, 101)]

    def query(url, _headers, body, _timeout):
        assert url.endswith(f"/data_sources/{SOURCE_ID}/query")
        calls.append(body.get("start_cursor"))
        assert body["page_size"] == 100
        if len(calls) == 1:
            return {"results": first_page, "has_more": True, "next_cursor": "page-two"}
        assert len(calls) == 2 and body["start_cursor"] == "page-two"
        if terminal:
            return {"results": [later_duplicate], "has_more": False, "next_cursor": None}
        return {"results": [], "has_more": True, "next_cursor": "page-three"}

    class PaginatedDraftClient(DormantClient):
        request_id = REQUEST_ID  # Only chooses the existing create-only scan contract.
        source_id = SOURCE_ID
        find_create_candidates = LiveLessonsClient.find_create_candidates
        _read = LiveLessonsClient._read

        def __init__(self):
            super().__init__()
            self._reader = NotionReadOnlyAdapter(token="", http_post_query_data_source=query)

    client = PaginatedDraftClient()
    result = execute(client, existing_reservation=reserve)
    assert calls == [None, "page-two"]
    assert result["write_attempts"] == 0
    assert not client.sent and not reserve.attempts
    if terminal:
        assert result["draft_disposition"] == "duplicate"
        assert result["reason_code"] == "possible-semantic-duplicate"
        assert result["duplicate_lesson_ids"] == ["LL-222"]
    else:
        assert result["reason_code"] == "incomplete-duplicate-scan"
        assert "duplicate_lesson_ids" not in result
