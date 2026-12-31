"""How many lesson bytes one coding launch carries, end to end through a real child process.

The Scheduler store, claim, guidance resolution, prompt builder, host and process
runner are the production ones; the ``claude`` program is a stand-in that records
its standard input. A pass proves the transport, not that a model understood it.
"""
from __future__ import annotations

import hashlib
import json
import sys

import pytest

from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
from agent_os_execution_service.ckr6_production import installed_assignment as installed
from agent_os_execution_service.ckr_guidance_delivery import (
    LAUNCH_BOUND, MAX_GUIDANCE_BLOCK_BYTES, SelectedLesson, _escape, advisory_context, guidance_identity_sha256,
    resolve_guidance, verify_launch_guidance,
)
from agent_os_execution_service.coding_worker_claude_scheduler_host import (
    CodingWorkerWorkspaceReadback, ProtectedClaudeCodingWorkerHost,
)
from scripts.agent_os_notion_lessons_write.catalog import LESSONS
from workflow_scheduler.execution.posix_process_adapter import (
    MAX_ARGUMENT_BYTES, MAX_STDIN_BYTES,
)
from workflow_scheduler.models import TaskStatus

from _scheduler_coding_worker_fixtures import verified_result
from ckr_v2_fixtures import lesson, selected_reader
from lesson_reader_support import selection_for
from test_ckr6_autonomous_e2e import world  # noqa: F401
from test_ckr6_lesson_delivery_dispatch import _recorded_delivery, ready, stage

WORKER = """#!{python}
import json, sys
data = sys.stdin.buffer.read()
with open({log!r}, "ab") as log:
    log.write(json.dumps({{"argv": sys.argv[1:], "prompt": data.decode()}}).encode() + b"\\n")
print(json.dumps({{"is_error": False, "result": {result!r}}}))
"""


class Launch:
    def __init__(self, tmp_path, request, claim, packet):
        self.log, self.receipts = tmp_path / "launches.jsonl", {}
        program = tmp_path / "bin" / "claude"
        program.parent.mkdir()
        result = verified_result(request, files_inspected=("src/b.py",), files_changed=("src/b.py",),
                                 result_sha_or_none=None, patch_identity_or_none=None)
        program.write_text(WORKER.format(python=sys.executable, log=str(self.log),
                                         result=json.dumps({**result.to_dict(), "result_id": ""})))
        program.chmod(0o755)
        self.host = ProtectedClaudeCodingWorkerHost(
            request=request, workflow_id=claim["workflow_id"], expected_owner=claim["owner"],
            implementation_packet=packet, packet_source_fingerprint="1" * 64,
            source_identity_fingerprint="2" * 64, executable_path=str(program),
            observed_version="2.1.233", authenticated=True, working_directory=str(tmp_path),
            receipt_writer=lambda bound, value: self.receipts.__setitem__(bound.request_id, value),
            receipt_reader=lambda bound: self.receipts.get(bound.request_id),
            workspace_reader=lambda bound: CodingWorkerWorkspaceReadback(
                repository=bound.repository, base_sha=bound.base_sha,
                workspace_identity=bound.workspace_identity,
                changed_paths=("src/b.py",) if self.log.exists() else ()))

    def prompts(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_bytes().splitlines()]


@pytest.fixture
def carried(world, monkeypatch, tmp_path):  # noqa: F811
    """Run one claimed launch with ``rows`` selected; ``size`` pads the packet to that exact prompt."""
    opened = []

    def run(rows, *, size=None, packet_bytes=0):
        repository, request, claim, selection = ready(world, monkeypatch, tmp_path, rows)
        opened.append(repository)
        guidance = resolve_guidance([SelectedLesson(*item) for item in selection], selected_reader(rows))
        if size is not None:
            (tmp_path / "probe").mkdir()
            probe = Launch(tmp_path / "probe", request, claim, {"objective": "implement", "pad": "x"}).host
            built = probe._build_invocation(advisory_context=advisory_context(guidance))
            packet_bytes = size - len(built.native_invocation.prompt.encode()) + 1
            assert packet_bytes > 0, "the lessons alone already exceed this size"
        launch = Launch(tmp_path, request, claim, {"objective": "implement", "pad": "x" * (packet_bytes or 1)})

        def go():
            return stage(world, repository, request, claim, guidance_reader=selected_reader(rows),
                         guided_launcher=launch.host.guided_launcher, verify_result=launch.host._verify)

        launch.task = lambda: repository.get_task(request.task_id)
        launch.go, launch.guidance, launch.request = go, guidance, request
        return launch

    yield run
    for repository in opened:
        repository.close()


def _delivered_exactly(launch):
    """The child read the one built prompt, and it holds every selected lesson and nothing else."""
    assert launch.go().status == "pass"
    (received,) = launch.prompts()
    prompt, context = received["prompt"], advisory_context(launch.guidance)
    context_sha = hashlib.sha256(context.encode()).hexdigest()
    assert verify_launch_guidance(prompt, launch.guidance, context_sha) is None
    packet = json.loads(prompt.partition("\nimplementation_packet=")[2])
    assert packet["advisory_context"] == context
    for item in launch.guidance:
        # Verbatim, except that a lesson cannot forge the block markers around it.
        assert _escape(item.what_to_do_next_time) in context and _escape(item.guardrail) in context
    recorded = _recorded_delivery(launch.task())
    assert recorded == {
        "classification": LAUNCH_BOUND, "launch_context_sha256": context_sha,
        "guidance_identity_sha256": guidance_identity_sha256(
            [(g.lesson_id, g.source_revision, g.digest) for g in launch.guidance])}
    assert all(len(argument.encode()) <= MAX_ARGUMENT_BYTES for argument in received["argv"])
    assert "ADVISORY-LESSON" not in " ".join(received["argv"])
    assert launch.task().status is TaskStatus.COMPLETED
    return len(prompt.encode()), len(context.encode())


def _catalogue():
    fields = [entry["properties"] for entry in LESSONS.values()]
    return [lesson(number, next_time=value["What To Do Next Time"], guardrail=value["Guardrail"])
            for number, value in enumerate(
                (f for f in fields if f.get("What To Do Next Time") and f.get("Guardrail")), start=1)]


def test_a_small_launch_is_unchanged(carried):
    prompt, context = _delivered_exactly(carried([lesson(1)]))
    assert context < prompt < 8 * 1024


@pytest.mark.parametrize("size", [32 * 1024, 64 * 1024, 128 * 1024, MAX_STDIN_BYTES])
def test_a_launch_of_exactly_this_many_utf8_bytes_is_delivered(carried, size):
    rows = [lesson(1, next_time="Überprüfe „Zitate“ \\ and \"quotes\" 🧪.", guardrail="Nie\tüberspringen."),
            lesson(2)]
    assert _delivered_exactly(carried(rows, size=size))[0] == size


def test_the_whole_lesson_catalogue_fits_one_launch(carried):
    rows = _catalogue()
    assert len(rows) >= 24
    prompt, context = _delivered_exactly(carried(rows))
    assert MAX_ARGUMENT_BYTES < context < MAX_GUIDANCE_BLOCK_BYTES
    assert prompt < 64 * 1024


@pytest.mark.parametrize("character", ["🧪", '"', "\\", "<"])
def test_the_largest_valid_selection_fits_beside_the_largest_prepared_packet(carried, character):
    """Five lessons with both fields full: ``prepare-assignment`` keeps room for exactly this."""
    rows = [lesson(n, next_time=character * 2048, guardrail=character * 2048) for n in range(1, 6)]
    launch = carried(rows)
    plain = len(launch.host.invocation.native_invocation.prompt.encode())
    prompt, context = _delivered_exactly(launch)
    assert context <= MAX_GUIDANCE_BLOCK_BYTES
    assert prompt - plain <= MAX_GUIDANCE_BLOCK_BYTES
    assert installed.MAX_PACKET_PROMPT_BYTES + MAX_GUIDANCE_BLOCK_BYTES == MAX_STDIN_BYTES


def test_one_byte_too_many_is_refused_with_its_accounting_before_the_claim(carried):
    launch = carried([lesson(1), lesson(2)], size=MAX_STDIN_BYTES + 1)
    context = len(advisory_context(launch.guidance).encode())
    with pytest.raises(dispatch.CodingDispatchBlocked) as refused:
        launch.go()
    assert str(refused.value) == (
        "ckr6-guidance-launch-refused: provider_prompt exceeds the bounded byte length: "
        f"{MAX_STDIN_BYTES + 1} bytes, limit {MAX_STDIN_BYTES} (lessons 2, lesson context {context} bytes)")
    assert lesson_text_absent(str(refused.value), launch.guidance)
    task = launch.task()
    assert task.status is TaskStatus.DRAFT and task.lease_lock is None
    assert task.payload == {"coding_worker_request_id": launch.request.request_id}, "nothing recorded as delivered"
    assert launch.prompts() == [] and launch.receipts == {}


def lesson_text_absent(text, guidance):
    return all(g.guardrail not in text and g.what_to_do_next_time not in text for g in guidance)


def test_a_worker_that_ignores_its_prompt_settles_nothing(carried, tmp_path):
    launch = carried([lesson(1)], size=128 * 1024)
    program = tmp_path / "bin" / "claude"
    program.write_text(program.read_text().replace("data = sys.stdin.buffer.read()", "data = b'unread'"))
    try:
        assert launch.go().status != "pass"
    except Exception as error:  # noqa: BLE001 - either form is a refusal, never a pass
        assert "undelivered" in str(error) or "uncertain" in str(error).lower()
    assert launch.receipts == {} and launch.task().status is TaskStatus.RUNNING
    assert len(launch.prompts()) == 1, "and nothing launches it again"
