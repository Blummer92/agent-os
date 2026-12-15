"""Synthetic boundary tests; no credential, GitHub mutation or Notion call."""
from copy import deepcopy
from dataclasses import replace
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.agent_os_notion_lessons_write.learning_connection import (
    ProtectedPublicationConfig, connect_trusted_host, bind_private_journal_wake,
    load_protected_publication_config, consume_protected_event,
)

from tests.agent_os_notion_lessons_write.test_writer import SOURCE_ID as SOURCE

HEAD = "a" * 40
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
        def factory(key, draft):
            assert draft is None
            self.factory.append(key)
            return SimpleNamespace(source_id=SOURCE)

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
        self.assertEqual(wake(EVENT, lambda _: stage()),
                         "learning-publication-queued")
        self.assertEqual(wakes, [EVENT])
        self.assertEqual(wake("wrong-key", lambda _: None), "learning-publication-blocked")
        self.assertEqual(wakes, [EVENT])

    def test_failed_or_uncertain_queue_ack_never_claims_success(self):
        host = Host()
        connect_trusted_host(host, read_verified_outcome=lambda _: None,
                             enqueue_durable=lambda _: False)
        self.assertEqual(host.kwargs["publish_learning_event"](EVENT, lambda _: stage()),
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

    def test_config_refuses_noncanonical_source_zero_head_short_revision_and_wrong_policy(self):
        for name, value in (
            ("source_id", "ABCDEF01-0000-4000-8000-000000000001"),
            ("main_sha", "0" * 40), ("policy_revision", "short"),
            ("draft_defaults_policy", "00000000-0000-4000-8000-000000000009:new-surface-off-v1"),
        ):
            with self.subTest(field=name), self.assertRaises(ValueError):
                base = CONFIG
                if name == "source_id":
                    base = replace(base, source_id=value.lower(),
                                   draft_defaults_policy=value.lower() + ":new-surface-off-v1")
                replace(base, **{name: value})

    def test_malformed_durable_stage_never_acknowledges_or_enqueues(self):
        host, queued = Host(), []
        connect_trusted_host(host, read_verified_outcome=lambda _: None,
                             enqueue_durable=lambda key: queued.append(key) or True)
        wake = host.kwargs["publish_learning_event"]
        for bad in (
            None, {**stage(), "repository": "other/project"}, {**stage(), "assignment_id": ""},
            {k: v for k, v in stage().items() if k not in ("outcome",)}, {**stage(), "outcome": {}},
        ):
            with self.subTest(missing=bad is None):
                read = lambda _: bad
                self.assertFalse(bind_private_journal_wake(SimpleNamespace(read_staged_learning=read))(EVENT))
                self.assertEqual(wake(EVENT, read), "learning-publication-blocked")
        self.assertEqual(wake(EVENT), "learning-publication-blocked")
        self.assertEqual(queued, [])

    def test_wake_contains_read_and_enqueue_errors(self):
        def unavailable(*_):
            raise TimeoutError("synthetic unavailable")

        for queue in (lambda _: None, lambda _: False, unavailable):
            host = Host()
            connect_trusted_host(host, read_verified_outcome=lambda _: None, enqueue_durable=queue)
            wake = host.kwargs["publish_learning_event"]
            self.assertEqual(wake(EVENT, unavailable), "learning-publication-blocked")
            self.assertEqual(wake(EVENT, lambda _: stage()), "learning-publication-unconfirmed")
        with self.assertRaisesRegex(ValueError, "learning-connection-port-unbound"):
            connect_trusted_host(None, read_verified_outcome=lambda _: None, enqueue_durable=lambda _: True)

    def test_same_object_and_replacement_drift_refused_before_grant_or_client(self):
        for shared in (False, True):
            ports = PublisherPorts()
            publish, kwargs = ports.kwargs()
            self.fake_auto.publish_staged_reviewed_create = publish
            def after_first_read(_):
                ports.staged["outcome"]["lesson_proposal"]["catalog_entry_draft"]["properties"]["Lesson Learned"] = "changed"
                return b"fixture"
            kwargs["read_reviewed_manifest"] = after_first_read
            if shared:
                kwargs["read_staged"] = lambda _: ports.staged
            self.assertEqual(consume_protected_event(CONFIG, EVENT, **kwargs), "learning-publication-blocked")
            self.assertEqual((ports.grants, ports.factory, ports.published), ([], [], []))

    def test_exact_grant_binds_every_field_before_external_reader(self):
        ports = PublisherPorts()
        _, kwargs = ports.kwargs()
        def publisher(key, read, **kw):
            original = [key, read(key), HEAD, SOURCE, "f" * 64]
            wrong_values = (
                EVENT[:-1] + "0", {**original[1], "assignment_id": "different"},
                "e" * 40, "00000000-0000-4000-8000-000000000009", "9" * 64,
            )
            for i, wrong in enumerate(wrong_values):
                candidate = original.copy()
                candidate[i] = wrong
                self.assertFalse(kw["grant_is_current"](*candidate))
            # Only the already verified exact tuple reached the grant recorder.
            self.assertEqual(len(ports.grants), 1)
            return "learning-publication-blocked"
        self.fake_auto.publish_staged_reviewed_create = publisher
        self.assertEqual(consume_protected_event(CONFIG, EVENT, **kwargs), "learning-publication-blocked")

    def test_manifest_ambiguity_and_revocation_before_client(self):
        ports = PublisherPorts()
        self.fake_auto._manifest = lambda _: {"reviewed-key": "f" * 64, "other-key": "f" * 64}
        self.assertEqual(self.consume(ports), "learning-publication-blocked")
        self.fake_auto._manifest = lambda _: {"reviewed-key": "f" * 64}
        publish, kw = ports.kwargs()
        self.fake_auto.publish_staged_reviewed_create = publish
        policy = iter((True, False))
        kw["policy_is_current"] = lambda *_: next(policy)
        self.assertEqual(consume_protected_event(CONFIG, EVENT, **kw), "learning-publication-blocked")
        self.assertEqual((ports.grants, ports.factory, ports.published), ([], [], []))

    def test_pre_dispatch_exception_wrong_arity_or_destination_is_blocked(self):
        def unavailable(*_):
            raise TimeoutError("synthetic unavailable")

        for name, replacement in (
            ("read_staged", unavailable), ("client_factory", unavailable),
            ("client_factory", lambda _key: SimpleNamespace(source_id=SOURCE)),
            ("client_factory", lambda _key, _draft: SimpleNamespace(source_id="f" * 32)),
        ):
            ports = PublisherPorts()
            publish, kw = ports.kwargs()
            self.fake_auto.publish_staged_reviewed_create = publish
            kw[name] = replacement
            self.assertEqual(consume_protected_event(CONFIG, EVENT, **kw), "learning-publication-blocked")
            self.assertEqual(ports.published, [])

    def test_two_argument_factory_and_only_bounded_publisher_disposition(self):
        ports = PublisherPorts()
        _, kw = ports.kwargs()
        # Something other than the canonical disposition is never relayed.
        self.fake_auto.publish_staged_reviewed_create = lambda *_args, **_kw: "arbitrary private detail"
        self.assertEqual(consume_protected_event(CONFIG, EVENT, **kw), "learning-publication-unconfirmed")
        self.assertEqual(ports.factory, ["reviewed-key"])

    def test_regular_ports_recheck_policy_and_original_record_at_dispatch(self):
        ports = PublisherPorts()
        _, kw = ports.kwargs()
        calls = dict(stage=0, main=0, protected=0, policy=0, manifest=0)
        def observed(name, value):
            def read(*_):
                calls[name] += 1
                return deepcopy(value)
            return read
        for name, key, value in (
            ("stage", "read_staged", stage()), ("main", "current_main", HEAD),
            ("protected", "main_is_protected", True), ("policy", "policy_is_current", True),
            ("manifest", "read_reviewed_manifest", b"fixture"),
        ):
            kw[key] = observed(name, value)
        def publish(key, read, **args):
            assert args["read_reviewed_manifest"](HEAD) == b"fixture"
            assert args["grant_is_current"](key, read(key), HEAD, SOURCE, "f" * 64)
            return "learning-publication-verified"
        self.fake_auto.publish_staged_reviewed_create = publish
        self.assertEqual(consume_protected_event(CONFIG, EVENT, **kw), "learning-publication-verified")
        self.assertEqual(calls, dict(stage=4, main=3, protected=1, policy=3, manifest=2))
        self.assertEqual(len(ports.grants), 2)


class NovelConnectionTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from scripts.agent_os_notion_lessons_write import auto_publish, catalog, reviewed_enrollment
        from scripts.agent_os_notion_lessons_write.learning_connection import VerifiedNovelQualification
        from scripts.agent_os_notion_lessons_write.relevance_qualification import _automatic_requests

        self.auto, self.enrollment = auto_publish, reviewed_enrollment
        self.staged = stage()
        self.staged.update(issue_number=4202, pr_number=4202,
                           knowledge_gap={"selection_basis": "no-relevant-signal", "request_comment_id": 1})
        proposal = self.staged["outcome"]["lesson_proposal"]
        key = "ckr-4202-copy-versus-rename-scope"
        draft = dict(catalog.lesson_for(key))
        self.metadata = {k: draft.pop(k) for k in ("Area", "Supporting Cases", "Supporting Source Links")}
        self.metadata["Supporting Source Links"] = list(self.metadata["Supporting Source Links"])
        proposal.update(catalog_entry_draft={"target_lesson_id": None, "properties": draft},
                        publication_review={"verdict": "no-lexical-match", "publication_authorized": False,
                                            "authority_created": False})
        pos, neg = _automatic_requests(key)
        self.verified = VerifiedNovelQualification(
            EVENT, self.staged["assignment_id"], self.staged["repository"], 4202, 4202,
            self.staged["head_sha"], auto_publish.reviewed_entry_digest(proposal["catalog_entry_draft"]),
            SOURCE, self.metadata, pos, neg, True,
        )
        source = Path(reviewed_enrollment.__file__).parent
        self.sources = dict(catalog_source=(source / "catalog.py").read_text(),
                            relevance_source=(source / "relevance_qualification.py").read_text(),
                            manifest_bytes=(source / "auto_publish_ids.json").read_bytes())
        self.factory, self.grants, self.published = [], [], []
        self.counts = dict(stage=0, main=0, protected=0, policy=0, novel_policy=0, qualification=0, sources=0)

    def run_consumer(self, publisher=None, **updates):
        from scripts.agent_os_notion_lessons_write.learning_connection import consume_protected_novel_event
        def observe(name, value):
            def port(*_):
                self.counts[name] += 1
                return value
            return port
        def factory(key, draft):
            self.factory.append((key, deepcopy(draft)))
            return SimpleNamespace(source_id=SOURCE)
        def grant(*values):
            self.grants.append(values)
            return True
        def admitted(key, reader, **options):
            self.published.append((key, options["expected_digest"]))
            self.assertTrue(options["grant_is_current"](key, reader(key), HEAD, SOURCE, options["expected_digest"]))
            return "learning-publication-verified"
        ports = dict(read_staged=observe("stage", self.staged), current_main=observe("main", HEAD),
                     main_is_protected=observe("protected", True), policy_is_current=observe("policy", True),
                     read_qualification=observe("qualification", self.verified),
                     read_protected_sources=observe("sources", self.sources),
                     novel_policy_is_current=observe("novel_policy", True), novel_grant_is_current=grant,
                     client_factory=factory, reader_factory=lambda _: None,
                     record_verified=lambda *_: True)
        with patch.object(self.auto, "publish_staged_novel_create", publisher or admitted):
            return consume_protected_novel_event(CONFIG, EVENT, **{**ports, **updates})

    def test_normal_novel_handoff_runs_real_enrollment_and_preserves_proof(self):
        expected = tuple(self.metadata["Supporting Source Links"])
        self.metadata["Supporting Source Links"].clear()
        self.metadata["Area"] = "changed after qualification"
        self.assertEqual(tuple(self.verified.independent_metadata["Supporting Source Links"]), expected)
        with self.assertRaises(TypeError):
            self.verified.independent_metadata["Area"] = "changed"
        self.assertEqual(self.run_consumer(), "learning-publication-verified")
        key, draft = self.factory[0]
        self.assertEqual(key, self.enrollment.enrollment_request_id(EVENT))
        self.assertEqual(draft["Supporting Source Links"], expected)
        self.assertNotEqual(draft["Area"], self.metadata["Area"])
        self.assertEqual(self.counts, dict(stage=4, main=3, protected=1, policy=3,
                                          novel_policy=2, qualification=1, sources=1))
        self.assertEqual(len(self.grants), 2)

    def test_malformed_or_noncanonical_stage_stops_before_qualification(self):
        for name, bad in (
            ("head_sha", "not-a-sha"), ("head_sha", "0" * 40), ("assignment_id", ""),
            ("repository", "other/project"), ("issue_number", 0), ("issue_number", True),
            ("pr_number", True),
        ):
            with self.subTest(field=name):
                invalid = {**self.staged, name: bad}
                self.assertEqual(self.run_consumer(read_staged=lambda _: invalid), "learning-publication-blocked")
        self.assertEqual(self.counts["qualification"], 0)
        self.assertEqual((self.factory, self.grants, self.published), ([], [], []))

    def test_qualification_refuses_invalid_fields_or_binding(self):
        for values in (
            {"independent_metadata": []}, {"positive_requests": []}, {"hard_negative_requests": []},
            {"issue_number": True}, {"head_sha": "not-a-sha"}, {"assignment_id": ""},
            {"repository": "other/project"}, {"existing_set_complete": 1},
            {"independent_metadata": {"Applies To": [["not-a-string"]]}},
            {"head_sha": "7" * 40}, {"existing_set_complete": False},
        ):
            with self.subTest(values=tuple(values)):
                read = lambda _: replace(self.verified, **values)
                self.assertEqual(self.run_consumer(read_qualification=read), "learning-publication-blocked")
        self.assertEqual((self.factory, self.grants, self.published), ([], [], []))

    def test_malformed_protected_source_shape_never_starts_enrollment(self):
        payloads = (
            {k: v for k, v in self.sources.items() if k != "manifest_bytes"},
            {**self.sources, "manifest_bytes": "not-bytes"}, {**self.sources, "catalog_source": None},
        )
        with patch.object(self.enrollment, "prepare_reviewed_enrollment") as prepare:
            for payload in payloads:
                self.assertEqual(self.run_consumer(read_protected_sources=lambda _: payload),
                                 "learning-publication-blocked")
            prepare.assert_not_called()

    def test_enrollment_stage_drift_and_unbound_patch_fail_before_grant(self):
        real = self.enrollment.prepare_reviewed_enrollment
        def draft(*args, **kwargs):
            patch_ = real(*args, **kwargs)
            if kind == "stage-drift":
                args[1]["assignment_id"] = "changed at enrollment"
                return patch_
            if kind == "digest":
                return replace(patch_, digest="1" * 64)
            if kind == "target":
                return replace(patch_, reviewed_draft={**patch_.reviewed_draft, "target_lesson_id": "LL-42"})
            if kind == "authority":
                return replace(patch_, activation_authorized=True)
            return replace(patch_, request_id="wrong" if kind == "format" else "verified-learning-" + "f" * 32)
        for kind in ("stage-drift", "digest", "target", "authority", "format", "wrong-event"):
            with self.subTest(kind=kind), patch.object(self.enrollment, "prepare_reviewed_enrollment", draft):
                self.assertEqual(self.run_consumer(), "learning-publication-blocked")
                self.assertEqual(self.staged["assignment_id"], "assignment-1")
        self.assertEqual((self.grants, self.factory, self.published), ([], [], []))

    def test_novel_grants_and_failure_disposition(self):
        def unavailable(*_, **__):
            raise TimeoutError("synthetic unavailable")
        for ports in (
            {"novel_grant_is_current": lambda _k, _s, _h, _n, d, _p: d == "f" * 64},
            {"novel_policy_is_current": lambda *_: False}, {"client_factory": unavailable},
            {"client_factory": lambda _: None},
        ):
            self.assertEqual(self.run_consumer(**ports), "learning-publication-blocked")
        self.assertEqual(self.published, [])
        self.assertEqual(self.run_consumer(publisher=unavailable), "learning-publication-unconfirmed")

    def test_enrollment_does_not_discard_independent_scenario_signals(self):
        original = self.verified.positive_requests[0]
        # When the catalog cannot serialize these fields, qualification may not
        # silently run a different scenario from the one that was approved.
        unsupported = (
            {"language_hints": ("python",)}, {"library_hints": ("example",)},
            {"target_path_hints": ("some-file.py",)},
        )
        for hints in unsupported:
            verified = replace(self.verified, positive_requests=(replace(original, **hints),))
            self.assertEqual(self.run_consumer(read_qualification=lambda _: verified),
                             "learning-publication-blocked")
        self.assertEqual((self.grants, self.factory, self.published), ([], [], []))

    def test_novel_bound_grant_does_not_ask_external_reader_about_unbound_digest(self):
        def publisher(key, read, **options):
            self.assertFalse(options["grant_is_current"](key, read(key), HEAD, SOURCE, "f" * 64))
            return "learning-publication-blocked"
        self.assertEqual(self.run_consumer(publisher=publisher), "learning-publication-blocked")
        self.assertEqual(len(self.grants), 1)


    def test_incomplete_or_mismatched_exact_head_gap_never_reaches_writer(self):
        proof = {"selection_basis": "verified-zero-selection", "head_sha": self.staged["head_sha"],
                 "receipt_digest": "d" * 64}
        for gap in (
            None, {**proof, "selection_basis": "no-relevant-candidate"},
            {**proof, "head_sha": "8" * 40}, {**proof, "receipt_digest": "d" * 63},
            {**proof, "receipt_digest": "D" * 64}, {**proof, "receipt_digest": True},
            {**proof, "request_comment_id": 1}, {**proof, "receipt_digest": None},
        ):
            with self.subTest(gap=gap):
                self.staged["knowledge_gap"] = gap
                self.assertEqual(self.run_consumer(), "learning-publication-blocked")
        self.assertEqual((self.grants, self.factory, self.published), ([], [], []))

    def test_complete_exact_head_gap_creates_once_with_independent_readback(self):
        self.staged["knowledge_gap"] = {
            "selection_basis": "verified-zero-selection",
            "head_sha": self.staged["head_sha"],
            "receipt_digest": "d" * 64,
        }
        self._verify_novel_write(lost_response=False)

    def test_real_novel_writer_lost_response_only_settles_on_later_readback(self):
        self._verify_novel_write(lost_response=True)

    def _verify_novel_write(self, *, lost_response):
        from scripts.agent_os_notion_lessons_write.catalog import PROTECTED_FIELDS, WRITABLE_TYPES
        from tests.agent_os_notion_lessons_write.test_auto_publish import DraftClient

        class Provider(DraftClient):
            def create(self, intended):
                assert PROTECTED_FIELDS.isdisjoint(intended)
                result = super().create(intended)
                self.page["object"] = "page"
                if lost_response:
                    raise TimeoutError("synthetic lost response after one local fake create")
                return result

        provider = Provider()
        def factory(_, draft):
            for name, value in draft.items():
                kind = WRITABLE_TYPES[name]
                if kind in ("select", "multi_select"):
                    values = value if type(value) is tuple else (value,)
                    provider.schema_value["properties"][name][kind] = {
                        "options": [{"name": item} for item in values],
                    }
            return provider
        receipts, readers = [], []
        def independent(_):
            reader = DraftClient()
            reader.page = deepcopy(provider.page)
            readers.append(reader)
            return reader
        controls = dict(client_factory=factory, reader_factory=independent,
                        record_verified=lambda key, receipt: not receipts.append((key, receipt)))
        publish_real = self.auto.publish_staged_novel_create
        self.assertEqual(self.run_consumer(publisher=publish_real, **controls),
                         "learning-publication-unconfirmed" if lost_response else
                         "learning-publication-verified")
        self.assertEqual((len(receipts), len(readers), provider.calls.count("reserve"),
                          provider.calls.count("write")), (0, 0, 1, 1) if lost_response else
                         (1, 1, 1, 1))
        self.assertEqual(self.run_consumer(publisher=publish_real, **controls),
                         "learning-existing-lesson-verified")
        self.assertEqual((len(readers), provider.calls.count("reserve"),
                          provider.calls.count("write")), (1 if lost_response else 2, 1, 1))
        self.assertEqual([r["write_attempts"] for _, r in receipts],
                         [0] if lost_response else [1, 0])
        self.assertTrue(receipts[-1][1]["existing"])
        self.assertFalse(receipts[-1][1]["write_causality_established"])


if __name__ == "__main__":
    unittest.main()
