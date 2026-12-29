"""No activation input can be inferred from an uncertain or reused write."""
import pytest

from scripts.agent_os_notion_lessons_write.activation_intent import prepare_activation_intent
from scripts.agent_os_notion_lessons_write.admission import notion_id
from scripts.agent_os_notion_lessons_write.verify_live_write import verify_persisted_write
from scripts.agent_os_notion_lessons_write import auto_publish as auto
from tests.agent_os_notion_lessons_write.test_auto_publish import HEAD, KEY, POLICY, DraftClient, digest


def test_handoff_from_existing_publisher_and_independent_dormant_readback():
    client = DraftClient()
    receipt = auto.publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD,
                                          policy=POLICY, client=client, current_main=lambda: HEAD)
    independent = DraftClient()
    independent.page = client.page
    verification = verify_persisted_write(receipt, lambda _: independent,
                                          expected_request_id=KEY, require_dormant=True,
                                          include_dormant_binding=True)
    args = dict(request_id=KEY, reviewed_digest=digest(), source_id=client.source_id,
                receipt=receipt, verification=verification)
    intent = prepare_activation_intent(**args)
    assert intent is not None and intent.lesson_id == receipt["lesson_id"]
    assert intent.binding == prepare_activation_intent(**args).binding
    assert intent.binding != prepare_activation_intent(**{**args, "reviewed_digest": "f" * 64}).binding
    assert len(client.sent) == 1 and "Surface Before Work?" not in client.sent[0]


@pytest.mark.parametrize(("target", "field", "value"), [
    ("receipt", "status", "uncertain"),
    ("receipt", "status", "unchanged"),
    ("receipt", "request_id", "another-request"),
    ("receipt", "page_id", "not-a-page"),
    ("receipt", "revision", "unstable"),
    ("receipt", "write_attempts", 0),
    ("verification", "dormant_binding", None),
    ("verification", "independent_readback_verified", False),
    ("verification", "activation_authorized", True),
])
def test_incomplete_activation_intent_refused(target, field, value):
    args = dict(request_id=KEY, reviewed_digest=digest(), source_id="a" * 32,
                receipt={"request_id": KEY, "status": "persisted", "readback_verified": True,
                         "write_attempts": 1,
                         "page_id": "b" * 32, "revision": "2026-12-08T15:30:00.000Z", "lesson_id": "LL-7"},
                verification={"status": "verified-current-state", "independent_readback_verified": True,
                              "persisted_state_verified": True, "activation_authorized": False})
    args["verification"]["dormant_binding"] = (
        KEY, notion_id(args["source_id"]), notion_id(args["receipt"]["page_id"]),
        "LL-7", "2026-12-08T15:30:00.000Z",
    )
    assert prepare_activation_intent(**args) is not None
    args[target][field] = value
    assert prepare_activation_intent(**args) is None
