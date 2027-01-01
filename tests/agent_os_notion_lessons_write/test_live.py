"""Finite REST shapes, canonical reader regression, and owner-request currentness."""
from copy import deepcopy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.agent_os_notion_lessons_write.test_writer import (
    CONTEXT, PAGE_ID, SOURCE_ID, event,
)
from scripts.agent_os_notion_lessons_write.admission import (
    AdmittedRequest, REPOSITORY, WriteBlocked, verify_current_request,
)
from scripts.agent_os_notion_lessons_write.catalog import (
    LL93_METADATA_REQUEST_ID, REQUEST_ID,
)
from scripts.agent_os_notion_lessons_write.live import LiveLessonsClient, _NoRedirect
from scripts.agent_os_notion_lessons_write.writer import properties

WORKFLOW_PATH = ".github/workflows/agent-os-notion-lessons-write.yml"
ROOT = Path(__file__).resolve().parents[2]


class RecordingNotionOpener:
    def __init__(self):
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        return io.BytesIO(json.dumps({"id": PAGE_ID}).encode())


class LiveTests(unittest.TestCase):
    def test_missing_existing_credential_refuses_without_network(self):
        with patch.dict("os.environ", {}, clear=True), patch("urllib.request.build_opener", side_effect=AssertionError):
            with self.assertRaisesRegex(WriteBlocked, "credential-unavailable"):
                LiveLessonsClient()

    def test_missing_source_refuses_without_network(self):
        with patch.dict("os.environ", {"NOTION_TOKEN": "test-only"}, clear=True):
            with self.assertRaisesRegex(WriteBlocked, "invalid-notion-identity"):
                LiveLessonsClient()

    def client(self):
        client = object.__new__(LiveLessonsClient)
        client.request_id = REQUEST_ID
        # This fixture bypasses __init__ to inspect low-level HTTP shapes;
        # a production client defaults to False until its atomic ref is won.
        client._create_reserved = True
        client.source_id = SOURCE_ID
        client._token = "test-only-not-a-real-credential"
        from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter
        client._reader = NotionReadOnlyAdapter(token="test-only")
        return client

    def test_only_fixed_create_and_update_rest_shapes_are_possible(self):
        client = self.client()
        client._opener = RecordingNotionOpener()
        intended = properties()
        client.create(intended)
        client.update(PAGE_ID, intended)
        create, update = client._opener.requests
        self.assertEqual(create.full_url, "https://api.notion.com/v1/pages")
        self.assertEqual(create.method, "POST")
        self.assertEqual(json.loads(create.data), {"parent": {"type": "data_source_id", "data_source_id": SOURCE_ID}, "properties": intended})
        self.assertEqual(update.full_url, "https://api.notion.com/v1/pages/" + PAGE_ID)
        self.assertEqual(update.method, "PATCH")
        self.assertEqual(set(json.loads(update.data)), {"properties"})

    def test_governed_fields_schema_and_private_content_refused_at_live_boundary(self):
        client = self.client()
        for key, value in (("Approval", {"checkbox": True}), ("schema", {}), ("What Happened", {"rich_text": [{"text": {"content": "private student details"}}]})):
            intended = properties()
            intended[key] = value
            client._create_reserved = True  # isolate each invalid HTTP body
            with self.subTest(key=key), self.assertRaisesRegex(WriteBlocked, "reviewed-narrative"):
                client.create(intended)

    def test_direct_create_requires_reservation_and_consumes_it_before_post(self):
        client = self.client()
        client._create_reserved = False
        client._opener = RecordingNotionOpener()
        with self.assertRaisesRegex(WriteBlocked, "create-reservation-required"):
            client.create(properties())
        self.assertEqual(client._opener.requests, [])
        with patch(
            "scripts.agent_os_notion_lessons_write.create_reservation.reserve_once"
        ) as reserve:
            client.reserve_create(REQUEST_ID)
            reserve.assert_called_once_with(REQUEST_ID)
        self.assertTrue(client._create_reserved)
        with self.assertRaisesRegex(WriteBlocked, "create-reservation-already-consumed"):
            client.reserve_create(REQUEST_ID)
        self.assertEqual(client.create(properties()), {"id": PAGE_ID})
        self.assertFalse(client._create_reserved)
        self.assertEqual(len(client._opener.requests), 1)
        with self.assertRaisesRegex(WriteBlocked, "create-reservation-required"):
            client.create(properties())
        self.assertEqual(len(client._opener.requests), 1)

    def test_live_reservation_is_bound_to_registered_reviewed_request(self):
        client = self.client()
        client._create_reserved = False
        with self.assertRaisesRegex(WriteBlocked, "create-reservation-request-mismatch"):
            client.reserve_create("foreign-request")
        self.assertFalse(client._create_reserved)

    def test_lesson_id_query_is_bounded_to_reviewed_target(self):
        client = self.client()
        with self.assertRaisesRegex(WriteBlocked, "finite-lesson-identity"):
            client.find_lesson(93)  # create entry has no Lesson ID target
        client.request_id = LL93_METADATA_REQUEST_ID
        with self.assertRaisesRegex(WriteBlocked, "finite-lesson-identity"):
            client.find_lesson(94)
        with patch.object(LiveLessonsClient, "_read", return_value={"results": []}) as read:
            client.find_lesson(93)
        self.assertEqual(read.call_args.kwargs["filter"], {"property": "Lesson ID", "unique_id": {"equals": 93}})

    def test_redirects_are_refused(self):
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.example"))

    def test_canonical_binding_anchor_rejects_wrong_existing_source(self):
        client = self.client()
        result = {"lessons_learned": {"data_source_id": PAGE_ID}}
        with patch("scripts.agent_os_notion_read_request.binding_verification.verify_lessons_learned_binding", return_value=result):
            with self.assertRaisesRegex(WriteBlocked, "canonical-lessons-destination-mismatch"):
                client.verify_binding()

    def test_read_adapter_stays_structurally_read_only(self):
        from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter
        from workflow_scheduler.models import Task
        adapter = NotionReadOnlyAdapter(token="test-only")
        self.assertFalse({"create_page", "update_page", "archive_page", "delete_page"} & set(adapter.ACTIONS))
        for action in ("create_page", "update_page"):
            task = Task(id="test", workflow_id="test", type="write", owner="test", action=action, idempotency_key="test", payload={"action": action})
            self.assertEqual(adapter.execute(task)["status"], "failure")

    def test_2283_allowlist_still_refuses_writes(self):
        from scripts.agent_os_notion_read_request.live_executor import build_live_notion_executor_factory
        from scripts.agent_os_notion_read_request.models import NotionReadRequestError
        from scripts.agent_os_notion_read_request.execution import _bounded_read_task_executor
        from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter
        executor = _bounded_read_task_executor(build_live_notion_executor_factory(adapter_factory=lambda: NotionReadOnlyAdapter(token="test-only"))())
        with self.assertRaises(NotionReadRequestError):
            executor({"action": "create_page"})

    def test_ckr6_composition_constructs_read_tasks_only(self):
        import runpy
        # Intentionally execute the standalone leaf source, not its package
        # initializer: that package's unrelated API dependencies are not
        # available in this focused test surface. Relative imports added to
        # the leaf would require changing this explicit isolation contract.
        resolve_lesson_read_route = runpy.run_path(str(ROOT / "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/lesson_reader_composition.py"))["resolve_lesson_read_route"]
        from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter
        class Reader(NotionReadOnlyAdapter):
            def execute(self, task):
                self.task = task
                return {"status": "success", "output": {"results": []}}
        reader = Reader(token="test-only")
        route = resolve_lesson_read_route(data_source_id=SOURCE_ID, adapter=reader)
        route.execute_read({"page_size": 1})
        self.assertEqual(reader.task.type, "read")
        self.assertEqual(reader.task.action, "query_data_source")

    def test_ckr6_composition_alone_never_skips_a_configured_activation_barrier(self):
        import runpy
        leaf = runpy.run_path(str(ROOT / "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/lesson_reader_composition.py"))
        from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter
        class Reader(NotionReadOnlyAdapter):
            def execute(self, task):
                return {"status": "success", "output": {"results": []}}
        route = leaf["resolve_lesson_read_route"](data_source_id=SOURCE_ID, adapter=Reader(token="test-only"))
        with patch.dict("os.environ", {"AGENT_OS_LESSON_ACTIVATIONS_FILE": "/etc/agent-os/activations.json"}):
            with self.assertRaisesRegex(leaf["LessonReadUnavailableError"], "^lesson-activation-records-unavailable$"):
                route.execute_read({"page_size": 1})


class CurrentnessTests(unittest.TestCase):
    def comment(self, e, number):
        return {**e["comment"], "issue_url": f"https://api.github.com/repos/{REPOSITORY}/issues/{number}"}

    def test_current_owner_comment_is_read_back_before_write(self):
        # #3417: the closed #3305 lifecycle no longer gates the request surface.
        for number, state in ((3417, "open"), (3305, "closed")):
            e = event(number=number, state=state)
            request = AdmittedRequest(100, issue_number=number)
            with self.subTest(number=number), patch(
                    "scripts.agent_os_notion_lessons_write.admission._get",
                    side_effect=[e["issue"], self.comment(e, number)]) as get:
                verify_current_request(e, request, context=CONTEXT)
                self.assertEqual([call.args[0] for call in get.call_args_list],
                                 [f"/issues/{number}", "/issues/comments/100"])

    def test_edited_moved_or_pr_current_comment_refuses(self):
        e = event()
        request = AdmittedRequest(100, issue_number=3417)
        for kind in ("edited", "moved", "pull_request"):
            issue, value = deepcopy(e["issue"]), self.comment(e, 3417)
            if kind == "edited":
                value["updated_at"] = "changed"
            elif kind == "moved":
                value["issue_url"] = f"https://api.github.com/repos/{REPOSITORY}/issues/3305"
            else:
                issue["pull_request"] = {}
            expected_reason = {
                "edited": "edited-comment-refused",
                "moved": "canonical-comment-target-mismatch",
                "pull_request": "explicit-owner-request-required",
            }[kind]
            with self.subTest(kind=kind), patch(
                    "scripts.agent_os_notion_lessons_write.admission._get",
                    side_effect=[issue, value]), self.assertRaisesRegex(
                        WriteBlocked, f"^{expected_reason}$"
                    ):
                verify_current_request(e, request, context=CONTEXT)

    def test_a_different_current_comment_identity_is_a_changed_request(self):
        # Same body and target issue, but the read-back names another comment.
        e = event()
        value = {**self.comment(e, 3417), "id": 101}
        with patch("scripts.agent_os_notion_lessons_write.admission._get",
                   side_effect=[e["issue"], value]), self.assertRaisesRegex(
                       WriteBlocked, "^canonical-owner-request-changed$"):
            verify_current_request(e, AdmittedRequest(100, issue_number=3417), context=CONTEXT)

    def test_an_unreadable_current_request_is_unavailable(self):
        e = event()
        with patch("scripts.agent_os_notion_lessons_write.admission._get",
                   side_effect=OSError("network")), self.assertRaisesRegex(
                       WriteBlocked, "^canonical-owner-request-unavailable$"):
            verify_current_request(e, AdmittedRequest(100, issue_number=3417), context=CONTEXT)


class WorkflowTests(unittest.TestCase):
    def test_workflow_exposes_existing_secret_only_after_admission(self):
        import yaml
        value = yaml.safe_load((ROOT / WORKFLOW_PATH).read_text())
        # Create-once protection requires an atomic, permanent GitHub ref.
        # Only the trusted main workflow with owner admission can use this
        # contents:write scope, and the token is passed only to execute.
        writer = value["jobs"]["lessons_write"]
        self.assertEqual(value["permissions"], {})
        self.assertEqual(writer["permissions"], {"contents": "write"})
        self.assertFalse(writer["concurrency"]["cancel-in-progress"])
        self.assertIn("github.event_name == 'issue_comment'", writer["if"])
        triggers = value.get("on", value.get(True))
        self.assertEqual(set(triggers), {"issue_comment", "workflow_run", "push", "pull_request"})
        self.assertEqual(triggers["pull_request"]["types"], ["closed"])
        self.assertEqual(triggers["issue_comment"]["types"], ["created"])
        steps = writer["steps"]
        secrets = [step for step in steps if "NOTION_TOKEN" in step.get("env", {})]
        self.assertEqual(len(secrets), 1)
        names = [step.get("name") for step in steps]
        self.assertLess(
            names.index("Admit exact owner request without credentials"),
            names.index("Execute one bounded write and two canonical readbacks"),
        )
        self.assertEqual(
            secrets[0].get("name"), "Execute one bounded write and two canonical readbacks"
        )
        self.assertEqual(secrets[0]["env"]["NOTION_TOKEN"], "${{ secrets.NOTION_TOKEN }}")
        self.assertEqual(secrets[0]["env"]["GITHUB_TOKEN"], "${{ github.token }}")
        for step in steps:
            if step is not secrets[0]:
                self.assertNotIn("GITHUB_TOKEN", step.get("env", {}))
                self.assertNotIn("NOTION_TOKEN", step.get("env", {}))
        self.assertEqual(secrets[0]["env"]["AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID"], "${{ vars.AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID }}")
        self.assertTrue(all("continue-on-error" not in step for step in steps))

    def test_auto_publication_uses_protected_main_and_spares_the_read_only_probe(self):
        import yaml
        value = yaml.safe_load((ROOT / WORKFLOW_PATH).read_text())
        triggers = value.get("on", value.get(True))
        self.assertEqual(triggers["push"]["branches"], ["main"])
        self.assertEqual(triggers["push"]["paths"],
                         ["scripts/agent_os_notion_lessons_write/auto_publish_ids.json"])
        jobs = value["jobs"]
        auto = jobs["reviewed_draft_auto_publish"]
        self.assertIn("github.ref_protected", auto["if"])
        self.assertIn("vars.AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH == 'true'", auto["if"])
        self.assertEqual(auto["concurrency"], jobs["lessons_write"]["concurrency"])
        self.assertEqual(auto["permissions"], {"contents": "write"})
        self.assertEqual(auto["steps"][0]["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(auto["steps"][0]["with"]["fetch-depth"], 0)
        self.assertFalse(auto["steps"][0]["with"]["persist-credentials"])
        secrets = [index for index, step in enumerate(auto["steps"])
                   if "NOTION_TOKEN" in step.get("env", {})]
        self.assertEqual(secrets, [3])
        self.assertIn("--phase admit", auto["steps"][2]["run"])
        self.assertIn("--phase execute", auto["steps"][3]["run"])
        self.assertNotIn("NOTION_TOKEN", str(jobs["qa_draft_readiness"]))

    def test_workflow_is_not_bound_to_one_implementation_issue(self):
        import yaml
        value = yaml.safe_load((ROOT / WORKFLOW_PATH).read_text())
        condition = value["jobs"]["lessons_write"]["if"]
        self.assertNotIn("issue.number", condition)
        self.assertIn("github.event.issue.pull_request == null", condition)
        self.assertIn("github.event.comment.user.id == 32861845", condition)


if __name__ == "__main__":
    unittest.main()
