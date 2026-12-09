"""Synthetic boundary tests; no credential, GitHub mutation or Notion call."""
from copy import deepcopy
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

from scripts.agent_os_notion_lessons_write.learning_connection import (
    ProtectedPublicationConfig, connect_trusted_host, bind_private_journal_wake,
    load_protected_publication_config, consume_protected_event,
)

HEAD = "a" * 40
SOURCE = "00000000-0000-4000-8000-000000000001"
POLICY = SOURCE + ":new-surface-off-v1"
EVENT = "ckr6-learning-v1:" + "d" * 64
CONFIG = ProtectedPublicationConfig(HEAD, SOURCE, POLICY, "standing-grant-r1", enabled=True)


def stage():
    return {"repository": "Blummer92/agent-os", "assignment_id": "assignment-1",
            "issue_number": 4269, "pr_number": 4268, "head_sha": "b" * 40,
            "publication_authorized": False, "activation_authorized": False,
            "outcome": {"status": "reusable-new", "lesson_proposal": {
                "operation": "create", "catalog_ready": True,
                "catalog_entry_draft": {"target_lesson_id": None,
                                        "properties": {"Lesson Learned": "Demonstrate a valid reviewed item"}},
            }}}


class Host:
    def __init__(self):
        self.kwargs = None

    def host(self, **kwargs):
        self.kwargs = kwargs
        return self


class PublisherPorts:
    def __init__(self):
        self.staged = stage()
        self.main = HEAD
        self.protected = True
        self.policy = True
        self.grant = True
        self.request_id = "reviewed-key"
        self.factory = []
        self.published = []
        self.grants = []

    def kwargs(self):
        def factory(key):
            self.factory.append(key)
            return {"key": key}

        def grant(key, candidate, head, source, digest, policy):
            self.grants.append((key, head, source, digest, policy))
            return self.grant

        def publish(key, read, **kwargs):
            self.published.append((key, kwargs))
            # Simulate the existing writer calling its final mutation-boundary
            # authority read; it must still be independently scoped.
            assert kwargs["grant_is_current"](key, read(key), HEAD, SOURCE, "f" * 64)
            return "learning-publication-verified"

        return publish, dict(read_staged=lambda _key: deepcopy(self.staged),
                    current_main=lambda: self.main,
                    main_is_protected=lambda: self.protected,
                    policy_is_current=lambda policy, source: self.policy,
                    grant_is_current=grant,
                    read_reviewed_manifest=lambda _head: b"fake-repo-checked-manifest",
                    client_factory=factory, reader_factory=lambda _key: {},
                    record_verified=lambda _key, receipt: True)


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.fake_auto = ModuleType("scripts.agent_os_notion_lessons_write.auto_publish")
        self.fake_auto.reviewed_entry_digest = lambda entry: "f" * 64
        self.fake_auto._manifest = lambda raw: {"reviewed-key": "f" * 64}
        self.fake_auto.publish_staged_reviewed_create = lambda *_args, **_kw: None
        self.fake_module = patch.dict(sys.modules, {
            "scripts.agent_os_notion_lessons_write.auto_publish": self.fake_auto,
        })
        self.fake_module.start()
        self.addCleanup(self.fake_module.stop)

    def consume(self, ports, *, config=CONFIG, key=EVENT):
        publish, ports = ports.kwargs()
        self.fake_auto.publish_staged_reviewed_create = publish
        return consume_protected_event(config, key, **ports)

    def test_host_wake_uses_only_opaque_key_and_durable_ack(self):
        service = Host()
        wakes = []
        result = connect_trusted_host(service, read_verified_outcome=lambda _: None,
                                      enqueue_durable=lambda key: wakes.append(key) or True)
        self.assertIs(result, service)
        wake = service.kwargs["publish_learning_event"]
        self.assertEqual(wake(EVENT, lambda _: {"notion_secret": "must-not-read"}),
                         "learning-publication-queued")
        self.assertEqual(wakes, [EVENT])
        self.assertEqual(wake("wrong-key", lambda _: None), "learning-publication-blocked")
        self.assertEqual(wakes, [EVENT])

    def test_failed_or_uncertain_queue_ack_never_claims_success(self):
        host = Host()
        connect_trusted_host(host, read_verified_outcome=lambda _: None,
                             enqueue_durable=lambda _: False)
        self.assertEqual(host.kwargs["publish_learning_event"](EVENT, None),
                         "learning-publication-unconfirmed")
        with self.assertRaises(ValueError):
            connect_trusted_host(Host(), read_verified_outcome=None, enqueue_durable=lambda _: True)

    def test_private_journal_wake_acknowledges_only_durable_stage(self):
        class Journal:
            def read_staged_learning(self, key):
                return stage() if key == EVENT else None
        wake = bind_private_journal_wake(Journal())
        self.assertTrue(wake(EVENT))
        self.assertFalse(wake("not-an-event"))
        self.assertFalse(bind_private_journal_wake(type("J", (), {
            "read_staged_learning": lambda self, key: None})())(EVENT))

    def test_protected_configuration_requires_exact_switch(self):
        env = {"AGENT_OS_LEARNING_MAIN_SHA": HEAD,
               "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID": SOURCE,
               "AGENT_OS_AUTO_DRAFT_SOURCE_POLICY": POLICY,
               "AGENT_OS_LEARNING_POLICY_REVISION": "standing-grant-r1"}
        self.assertFalse(load_protected_publication_config(env).enabled)
        self.assertTrue(load_protected_publication_config({
            **env, "AGENT_OS_LEARNING_PUBLISH_ENABLED": "true"}).enabled)
        with self.assertRaises(ValueError):
            load_protected_publication_config({**env, "AGENT_OS_LEARNING_PUBLISH_ENABLED": "TRUE"})

    def test_config_requires_exact_source_bound_to_policy_and_is_disabled_by_default(self):
        self.assertFalse(ProtectedPublicationConfig(HEAD, SOURCE, POLICY,
                                                    "standing-grant-r1").enabled)
        for bad in ("not-a-source", SOURCE.replace("-", "")):
            with self.assertRaises(ValueError):
                ProtectedPublicationConfig(HEAD, bad, POLICY, "standing-grant-r1", True)
        with self.assertRaises(ValueError):
            ProtectedPublicationConfig(HEAD, SOURCE, SOURCE + ":wrong-defaults",
                                       "standing-grant-r1", True)

    def test_refuse_disabled_stale_unprotected_revoked_or_bad_key_without_client(self):
        for mode in ("disabled", "stale", "unprotected", "revoked", "bad-key"):
            with self.subTest(mode=mode):
                ports = PublisherPorts()
                cfg = CONFIG if mode != "disabled" else ProtectedPublicationConfig(
                    HEAD, SOURCE, POLICY, "standing-grant-r1")
                if mode == "stale":
                    ports.main = "b" * 40
                if mode == "unprotected":
                    ports.protected = False
                if mode == "revoked":
                    ports.policy = False
                key = EVENT if mode != "bad-key" else "not-an-event"
                self.assertEqual(self.consume(ports, config=cfg, key=key),
                                 "learning-publication-blocked")
                self.assertEqual(ports.factory, [])

    def test_refuse_staged_activation_or_nonqualified_candidate(self):
        for field, value in (("publication_authorized", True),
                             ("activation_authorized", True)):
            ports = PublisherPorts()
            ports.staged[field] = value
            self.assertEqual(self.consume(ports), "learning-publication-blocked")
            self.assertEqual(ports.factory, [])
        for op in ("update", "activate"):
            ports = PublisherPorts()
            ports.staged["outcome"]["lesson_proposal"]["operation"] = op
            self.assertEqual(self.consume(ports), "learning-publication-blocked")
            self.assertEqual(ports.factory, [])

    def test_wrong_staged_assignment_binding_blocks_before_client(self):
        for name, value in (("repository", "different/repo"), ("issue_number", 0),
                            ("pr_number", "4268"), ("head_sha", "not-a-sha"),
                            ("assignment_id", "")):
            with self.subTest(name=name):
                ports = PublisherPorts()
                ports.staged[name] = value
                self.assertEqual(self.consume(ports), "learning-publication-blocked")
                self.assertEqual(ports.factory, [])

    def test_mismatched_digest_and_grant_do_not_load_credentials(self):
        ports = PublisherPorts()
        self.fake_auto._manifest = lambda raw: {"another-key": "1" * 64}
        self.assertEqual(self.consume(ports), "learning-publication-blocked")
        self.assertEqual(ports.factory, [])
        self.fake_auto._manifest = lambda raw: {"reviewed-key": "f" * 64}
        ports.grant = False
        self.assertEqual(self.consume(ports), "learning-publication-blocked")
        self.assertEqual(ports.factory, [])

    def test_exact_reviewed_id_bound_to_writer_and_rechecked_policy(self):
        ports = PublisherPorts()
        self.assertEqual(self.consume(ports), "learning-publication-verified")
        self.assertEqual(ports.factory, ["reviewed-key"])
        self.assertEqual(ports.published[0][0], EVENT)
        self.assertEqual(len(ports.grants), 2)
        self.assertTrue(all(g[4] == "standing-grant-r1" for g in ports.grants))
        self.assertEqual(ports.published[0][1]["policy"], POLICY)
        self.assertNotIn("NOTION_TOKEN", str(ports.published))

    def test_publisher_exception_is_not_success(self):
        ports = PublisherPorts()
        _, kw = ports.kwargs()
        self.fake_auto.publish_staged_reviewed_create = lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError())
        self.assertEqual(consume_protected_event(CONFIG, EVENT, **kw),
                         "learning-publication-unconfirmed")

if __name__ == "__main__":
    unittest.main()
