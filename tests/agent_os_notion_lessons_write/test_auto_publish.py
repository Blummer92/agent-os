"""Exact protected-main admission and real writer tests for #4203."""
import json
import unittest

from scripts.agent_os_notion_lessons_write.admission import OWNER_ID, REPOSITORY, REPOSITORY_ID, WORKFLOW_REF, WriteBlocked
from scripts.agent_os_notion_lessons_write.auto_publish import publish_reviewed_create, select_request
from scripts.agent_os_notion_lessons_write.catalog import LL93_METADATA_REQUEST_ID, PROTECTED_FIELDS
from tests.agent_os_notion_lessons_write.test_writer import Client, SOURCE_ID

HEAD, BASE = "a" * 40, "b" * 40
KEY = "ckr-4202-copy-versus-rename-scope"
POLICY = SOURCE_ID + ":new-surface-off-v1"
REF = "refs/heads/main"


def manifest(*ids):
    return json.dumps({"version": 1, "request_ids": sorted(ids)}).encode()


def select(*, previous=(), current=(KEY,), event_changes=None, env_changes=None,
           ancestor=True, checkout=HEAD):
    event = {"repository": {"id": REPOSITORY_ID, "full_name": REPOSITORY, "default_branch": "main"},
             "after": HEAD, "before": BASE, "ref": REF, "forced": False,
             "deleted": False, "created": False, **(event_changes or {})}
    env = {"GITHUB_EVENT_NAME": "push", "GITHUB_SHA": HEAD, "GITHUB_REF": REF,
           "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_REF_PROTECTED": "true",
           "GITHUB_WORKFLOW_REF": WORKFLOW_REF, "AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH": "true",
           **(env_changes or {})}
    rows = {BASE: manifest(*previous), HEAD: manifest(*current)}
    return select_request(event, env, checkout_sha=checkout,
                          read_manifest=rows.__getitem__, is_ancestor=lambda *args: ancestor)


class DraftClient(Client):
    source_id = SOURCE_ID

    def __init__(self, *, default="New"):
        super().__init__()
        self.default = default
        self.schema_value["properties"]["Learning Type"]["select"]["options"].append({"name": "QA feedback"})

    def reserve_create(self, request_id):
        self.calls.append("reserve")

    def create(self, intended):
        result = super().create(intended)
        self.page["properties"]["Status"]["select"] = {"name": self.default}
        self.rows = [self.page]
        return result

    def update(self, *args):
        raise AssertionError("an automatic draft must not update a Notion page")


class AutoPublishTests(unittest.TestCase):
    def test_reviewed_protected_push_admits_one_create(self):
        self.assertEqual(select(), KEY)

    def test_untrusted_event_shapes_do_not_admit(self):
        for kwargs in (
            {"env_changes": {"AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH": "false"}},
            {"env_changes": {"GITHUB_REF_PROTECTED": "false"}},
            {"env_changes": {"GITHUB_EVENT_NAME": "issue_comment"}},
            {"env_changes": {"GITHUB_WORKFLOW_REF": "fork/unsafe.yml@refs/heads/main"}},
            {"event_changes": {"repository": {"id": 44, "full_name": REPOSITORY}}},
            {"event_changes": {"forced": True}},
            {"event_changes": {"after": BASE}},
            {"ancestor": False}, {"checkout": BASE},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(WriteBlocked, "auto-context-untrusted"):
                select(**kwargs)

    def test_only_one_append_only_create_entry_is_eligible(self):
        for kwargs in (
            {"previous": (KEY,)}, {"current": (KEY, "other-entry")},
            {"previous": ("old-entry",)}, {"current": (KEY, KEY)},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(WriteBlocked, "auto-enrollment-invalid"):
                select(**kwargs)
        for key in (LL93_METADATA_REQUEST_ID, "unregistered"):
            with self.subTest(key=key), self.assertRaisesRegex(WriteBlocked, "auto-entry-not-create"):
                select(current=(key,))

    def test_recovery_requires_exact_owner_and_an_enrolled_id(self):
        event = {"sender": {"id": OWNER_ID}, "inputs": {"request_id": KEY}}
        dispatch = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": str(OWNER_ID)}
        self.assertEqual(select(event_changes=event, env_changes=dispatch), KEY)
        with self.assertRaisesRegex(WriteBlocked, "auto-context-untrusted"):
            select(event_changes={**event, "sender": {"id": OWNER_ID + 1}}, env_changes=dispatch)
        with self.assertRaisesRegex(WriteBlocked, "auto-enrollment-invalid"):
            select(event_changes={**event, "inputs": {"request_id": "unregistered"}}, env_changes=dispatch)

    def test_create_uses_real_writer_and_never_sends_activation_fields(self):
        client = DraftClient()
        result = publish_reviewed_create(KEY, head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(result["status"], "persisted")
        self.assertEqual(client.calls.count("write"), 1)
        self.assertLess(client.calls.index("scan"), client.calls.index("reserve"))
        self.assertTrue(result["readback_verified"])
        self.assertFalse(PROTECTED_FIELDS & set(client.sent[0]))
        replay = publish_reviewed_create(KEY, head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(replay["status"], "unchanged")
        self.assertEqual(client.calls.count("write"), 1)

    def test_unverified_destination_or_partial_catalog_cannot_write(self):
        client = DraftClient()
        with self.assertRaisesRegex(WriteBlocked, "auto-draft-defaults-unverified"):
            publish_reviewed_create(KEY, head=HEAD, policy="", client=client, current_main=lambda: HEAD)
        self.assertEqual(client.calls, [])
        client.more = True
        result = publish_reviewed_create(KEY, head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(result["write_attempts"], 0)
        self.assertNotIn("reserve", client.calls)

    def test_head_change_after_reservation_never_posts(self):
        client = DraftClient()
        heads = iter((HEAD, BASE))
        result = publish_reviewed_create(KEY, head=HEAD, policy=POLICY, client=client,
                                        current_main=lambda: next(heads))
        self.assertEqual(result["reason_code"], "auto-main-moved")
        self.assertIn("reserve", client.calls)
        self.assertNotIn("write", client.calls)

    def test_non_dormant_provider_default_is_not_reported_as_success(self):
        client = DraftClient(default="Active")
        result = publish_reviewed_create(KEY, head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["reason_code"], "protected-field-present-after-create")
        self.assertFalse(result["readback_verified"])
