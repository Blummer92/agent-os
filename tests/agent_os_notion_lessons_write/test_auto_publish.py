"""Exact protected-main admission and real writer tests for #4203."""
import json
import unittest

from scripts.agent_os_notion_lessons_write.admission import OWNER_ID, REPOSITORY, REPOSITORY_ID, WORKFLOW_REF, WriteBlocked
from scripts.agent_os_notion_lessons_write.auto_publish import publish_reviewed_create, reviewed_entry_digest, select_request
from scripts.agent_os_notion_lessons_write.catalog import LL93_METADATA_REQUEST_ID, PROTECTED_FIELDS, entry_for
from tests.agent_os_notion_lessons_write.test_writer import Client, SOURCE_ID

HEAD, BASE = "a" * 40, "b" * 40
KEY = "ckr-4202-copy-versus-rename-scope"
POLICY = SOURCE_ID + ":new-surface-off-v1"
REF = "refs/heads/main"


def digest(key=KEY):
    return reviewed_entry_digest(entry_for(key))


def manifest(*ids):
    pins = {}
    for key in ids:
        try:
            pins[key] = digest(key)
        except ValueError:
            pins[key] = "1" * 64  # unknown IDs must still reach catalog admission
    return json.dumps({"version": 2, "request_ids": sorted(ids), "entry_sha256": pins}).encode()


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
                          read_manifest=rows.__getitem__, is_ancestor=lambda *args: ancestor)[0]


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
        for prop in self.page["properties"].values():
            kind = prop.get("type")
            if kind in ("title", "rich_text"):
                for item in prop[kind]:
                    if "text" in item:
                        item["plain_text"] = item["text"]["content"]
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

    def test_recovery_requires_original_push_not_owner_snapshot(self):
        event = {"sender": {"id": OWNER_ID}, "inputs": {"request_id": KEY}}
        dispatch = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": str(OWNER_ID)}
        with self.assertRaisesRegex(WriteBlocked, "auto-context-untrusted"):
            select(event_changes=event, env_changes=dispatch)
        self.assertEqual(select(env_changes={"GITHUB_RUN_ATTEMPT": "2"}), KEY)

    def test_create_uses_real_writer_and_never_sends_activation_fields(self):
        client = DraftClient()
        result = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(result["status"], "persisted")
        self.assertEqual(client.calls.count("write"), 1)
        self.assertLess(client.calls.index("scan"), client.calls.index("reserve"))
        self.assertTrue(result["readback_verified"])
        self.assertFalse(PROTECTED_FIELDS & set(client.sent[0]))
        replay = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(replay["status"], "unchanged")
        self.assertEqual(client.calls.count("write"), 1)

    def test_unverified_destination_or_partial_catalog_cannot_write(self):
        client = DraftClient()
        with self.assertRaisesRegex(WriteBlocked, "auto-draft-defaults-unverified"):
            publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy="", client=client, current_main=lambda: HEAD)
        self.assertEqual(client.calls, [])
        client.more = True
        result = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(result["write_attempts"], 0)
        self.assertNotIn("reserve", client.calls)

    def test_head_change_after_reservation_never_posts(self):
        client = DraftClient()
        heads = iter((HEAD, BASE))
        result = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client,
                                        current_main=lambda: next(heads))
        self.assertEqual(result["reason_code"], "auto-main-moved")
        self.assertIn("reserve", client.calls)
        self.assertNotIn("write", client.calls)

    def test_non_dormant_provider_default_is_not_reported_as_success(self):
        client = DraftClient(default="Active")
        result = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["reason_code"], "protected-field-present-after-create")
        self.assertFalse(result["readback_verified"])



class DetailedGateTests(unittest.TestCase):
    def test_each_context_field_is_independently_required(self):
        good = {"id": REPOSITORY_ID, "full_name": REPOSITORY, "default_branch": "main"}
        for kwargs in (
            {"env_changes": {"GITHUB_REPOSITORY": "another/repo"}},
            {"env_changes": {"GITHUB_REF": "refs/heads/untrusted"}},
            {"event_changes": {"repository": {**good, "id": REPOSITORY_ID + 1}}},
            {"event_changes": {"repository": {**good, "full_name": "another/repo"}}},
            {"event_changes": {"repository": {**good, "default_branch": "not-main"}}},
            {"event_changes": {"deleted": True}},
            {"event_changes": {"created": True}},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(WriteBlocked, "auto-context-untrusted"):
                select(**kwargs)

    def test_bad_head_cannot_read_enrollment_even_on_owner_recovery(self):
        for head in ("0" * 40, "not-a-sha"):
            with self.subTest(head=head), self.assertRaisesRegex(WriteBlocked, "auto-context-untrusted"):
                select(checkout=head, env_changes={"GITHUB_SHA": head, "GITHUB_EVENT_NAME": "workflow_dispatch",
                                                   "GITHUB_ACTOR_ID": str(OWNER_ID)},
                       event_changes={"sender": {"id": OWNER_ID}, "inputs": {"request_id": KEY}})

    def test_recovery_checks_both_provenance_and_input_shape(self):
        event = {"sender": {"id": OWNER_ID}, "inputs": {"request_id": KEY}}
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": str(OWNER_ID)}
        with self.assertRaisesRegex(WriteBlocked, "auto-context-untrusted"):
            select(event_changes=event, env_changes={**env, "GITHUB_ACTOR_ID": str(OWNER_ID + 1)})
        for inputs in ({"request_id": KEY, "unexpected": "value"}, ["request_id"]):
            with self.subTest(inputs=inputs), self.assertRaisesRegex(WriteBlocked, "auto-context-untrusted"):
                select(event_changes={**event, "inputs": inputs}, env_changes=env)

    def test_manifest_bounds_schema_and_exact_syntax(self):
        from scripts.agent_os_notion_lessons_write import auto_publish as api
        values = (
            manifest(KEY) + b" " * api.MAX_MANIFEST_BYTES,
            b'{"version": 1, "request_ids": [], "unexpected": 1}',
            b'{"version": true, "request_ids": []}',
            b'{"version": 2, "request_ids": []}',
            manifest(*(f"id-{i:03}" for i in range(api.MAX_ENTRIES + 1))),
            manifest("UNKNOWN"),
            b'{"version":1,"request_ids":["z","a"]}',
        )
        for raw in values:
            with self.subTest(raw=raw[:80]), self.assertRaisesRegex(WriteBlocked, "auto-enrollment-invalid"):
                api._manifest(raw)

    def test_git_objects_fail_closed_on_oversize_missing_or_torn_read(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts.agent_os_notion_lessons_write import auto_publish as api
        def obj(rc, stdout):
            return SimpleNamespace(returncode=rc, stdout=stdout)
        for replies in (
            (obj(0, str(api.MAX_MANIFEST_BYTES + 1).encode()), obj(0, b"x" * (api.MAX_MANIFEST_BYTES + 1))),
            (obj(1, b""), obj(1, b"")),
            (obj(1, b""), obj(0, b"existing manifest")),
            (obj(0, b"15"), obj(0, b"shorter")),
        ):
            with self.subTest(replies=[(r.returncode, r.stdout[:20]) for r in replies]):
                with patch.object(api, "_git", side_effect=replies):
                    with self.assertRaisesRegex(WriteBlocked, "auto-enrollment-invalid"):
                        api._read_manifest(HEAD)
        with patch.object(api, "_git", side_effect=(obj(1, b""), obj(0, b""))):
            self.assertEqual(api._manifest(api._read_manifest(BASE)), {})

    def test_refused_reservation_cannot_write_or_retry(self):
        from unittest.mock import patch
        client = DraftClient()
        with patch.object(client, "reserve_create", side_effect=WriteBlocked("create-reservation-already-exists")) as reserve:
            result = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        reserve.assert_called_once_with(KEY)
        self.assertEqual(result["write_attempts"], 0)
        self.assertEqual(client.sent, [])

    def test_different_verified_destination_cannot_reserve_or_write(self):
        client = DraftClient()
        client.source = "00000000-0000-0000-0000-000000000003"
        client.schema_value["id"] = client.source
        result = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        self.assertEqual(result["reason_code"], "auto-draft-defaults-unverified")
        self.assertNotIn("reserve", client.calls)
        self.assertEqual(client.sent, [])

    def test_direct_update_is_refused_before_a_writer_is_called(self):
        client = DraftClient()
        with self.assertRaisesRegex(WriteBlocked, "auto-entry-not-create"):
            publish_reviewed_create(LL93_METADATA_REQUEST_ID, expected_digest=digest(LL93_METADATA_REQUEST_ID), head=HEAD, policy=POLICY,
                                    client=client, current_main=lambda: HEAD)
        self.assertEqual(client.calls, [])


class CliContractTests(unittest.TestCase):
    def execute_cli(self, phase="execute", *, result=None, verification="verified-current-state",
                    valid=True, moved=False, oversized=False, writer_effect=None):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts.agent_os_notion_lessons_write import auto_publish as api, live, verify_live_write
        env = {"GITHUB_SHA": HEAD, "AGENT_OS_AUTO_DRAFT_SOURCE_POLICY": POLICY}
        if result is None:
            result = dict(status="persisted", reason_code="exact-canonical-readback-confirmed",
                          write_attempts=1, lesson_id="LL-1")
        with TemporaryDirectory() as temp:
            event, receipt = Path(temp)/"event.json", Path(temp)/"result.json"
            event.write_bytes(b"{}" + (b" " * (api.MAX_EVENT_BYTES + 2) if oversized else b""))
            captured = []
            def publish(*args, **kwargs):
                captured.append(json.loads(receipt.read_text()) if receipt.exists() else None)
                if writer_effect:
                    raise writer_effect
                return result
            with (
                patch.dict(api.os.environ, env, clear=True),
                patch.object(api, "_git", return_value=SimpleNamespace(returncode=0, stdout=HEAD.encode())),
                patch.object(api, "select_request", side_effect=None if valid else WriteBlocked("auto-context-untrusted"),
                             return_value=(KEY, digest())) as admission,
                patch.object(api, "_main_sha", return_value=BASE if moved else HEAD),
                patch.object(live, "LiveLessonsClient", return_value=DraftClient()) as factory,
                patch.object(api, "publish_reviewed_create", side_effect=publish) as writer,
                patch.object(verify_live_write, "verify_persisted_write", return_value={"status": verification}) as verifier,
            ):
                rc = api.main(["--phase", phase, "--event", str(event), "--receipt", str(receipt)])
            return rc, json.loads(receipt.read_text()), admission, factory, writer, verifier, captured

    def test_admit_never_constructs_the_client_and_blocked_admission_is_red(self):
        rc, receipt, _, factory, writer, verifier, _ = self.execute_cli("admit")
        self.assertEqual((rc, receipt["status"]), (0, "admitted"))
        factory.assert_not_called()
        writer.assert_not_called()
        verifier.assert_not_called()
        rc, receipt, _, factory, writer, _, _ = self.execute_cli("admit", valid=False)
        self.assertEqual((rc, receipt["status"], receipt["reason_code"]), (1, "blocked", "auto-context-untrusted"))
        factory.assert_not_called()
        writer.assert_not_called()

    def test_oversize_or_moved_main_stops_before_client_creation(self):
        rc, _, admission, factory, writer, _, _ = self.execute_cli(oversized=True)
        self.assertEqual(rc, 1)
        admission.assert_not_called()
        factory.assert_not_called()
        writer.assert_not_called()
        rc, receipt, _, factory, writer, _, _ = self.execute_cli(moved=True)
        self.assertEqual((rc, receipt["reason_code"]), (1, "auto-main-moved"))
        factory.assert_not_called()
        writer.assert_not_called()

    def test_executor_writes_provisional_attempt_before_entering_writer(self):
        rc, receipt, _, _, writer, verifier, captured = self.execute_cli(writer_effect=RuntimeError("private"))
        self.assertEqual((rc, receipt["status"], receipt["write_attempts"]), (1, "uncertain", 1))
        self.assertEqual(captured, [{"status": "uncertain", "reason_code": "execution-incomplete", "write_attempts": 1}])
        writer.assert_called_once()
        verifier.assert_not_called()
        self.assertNotIn("private", str(receipt))

    def test_executor_requires_the_real_independent_verdict_for_success(self):
        rc, receipt, _, _, _, verifier, _ = self.execute_cli()
        self.assertEqual((rc, receipt["status"], receipt["verification"]), (0, "persisted", "verified-current-state"))
        self.assertEqual(verifier.call_args.kwargs["expected_request_id"], KEY)
        self.assertIs(verifier.call_args.kwargs["require_dormant"], True)
        rc, receipt, _, _, _, verifier, _ = self.execute_cli(verification="unverified")
        self.assertEqual((rc, receipt["verification"]), (1, "unverified"))
        verifier.assert_called_once()
        uncertain = {"status": "uncertain", "reason_code": "write-or-readback-unconfirmed", "write_attempts": 1}
        rc, receipt, _, _, writer, _, _ = self.execute_cli(result=uncertain, verification="unverified")
        self.assertEqual((rc, receipt["status"], receipt["write_attempts"]), (1, "uncertain", 1))
        writer.assert_called_once()


class NewlyFoundRegressions(unittest.TestCase):
    def test_ambiguous_manifest_keys_refuse_enrollment(self):
        from scripts.agent_os_notion_lessons_write import auto_publish as api
        raw = ('{"version":0,"version":1,"request_ids":["' + KEY + '"]}').encode()
        with self.assertRaisesRegex(WriteBlocked, "auto-enrollment-invalid"):
            api._manifest(raw)

    def test_verification_failure_cannot_be_summarized_as_persisted(self):
        rc, receipt, *_ = CliContractTests().execute_cli(verification="unverified")
        self.assertEqual((rc, receipt["status"], receipt["reason_code"], receipt["write_attempts"]),
                         (1, "uncertain", "independent-readback-unconfirmed", 1))

    def test_independent_readback_rechecks_dormant_fields(self):
        from copy import deepcopy
        from scripts.agent_os_notion_lessons_write.verify_live_write import verify_persisted_write
        client = DraftClient()
        result = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
        controls = (("Status", {"type": "select", "select": {"name": "Active"}}),
                    ("Surface Before Work?", {"type": "checkbox", "checkbox": True}))
        original = deepcopy(client.page)
        for name, value in controls:
            with self.subTest(name=name):
                client.page = deepcopy(original)
                client.page["properties"][name] = value
                self.assertEqual(verify_persisted_write(
                    result, lambda _: client, expected_request_id=KEY, require_dormant=True,
                )["reason_code"], "independent-draft-state-invalid")

    def test_uncertain_write_with_indexing_lag_cannot_claim_a_second_reservation(self):
        import io
        import urllib.error
        from scripts.agent_os_notion_lessons_write.create_reservation import reserve_once
        refs = set()
        writes = []

        class ClaimReply(io.BytesIO):
            status = 201

        class AtomicTransport:
            def open(self, request, timeout):
                payload = json.loads(request.data)
                ref = payload["ref"]
                if ref in refs:
                    raise urllib.error.HTTPError(request.full_url, 422, "exists", {}, None)
                refs.add(ref)
                return ClaimReply(json.dumps({"ref": ref, "object": {"sha": HEAD}}).encode())

        class LostReplyClient(DraftClient):
            def reserve_create(self, request_id):
                reserve_once(request_id, token="synthetic-only", commit_sha=HEAD, opener=AtomicTransport())

            def create(self, intended):
                writes.append(intended)
                raise TimeoutError("simulated lost response; catalog remains stale")

        first = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=LostReplyClient(), current_main=lambda: HEAD)
        second = publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD, policy=POLICY, client=LostReplyClient(), current_main=lambda: HEAD)
        self.assertEqual((first["status"], first["write_attempts"]), ("uncertain", 1))
        self.assertEqual((second["reason_code"], second["write_attempts"]), ("create-reservation-already-exists", 0))
        self.assertEqual((len(refs), len(writes)), (1, 1))
