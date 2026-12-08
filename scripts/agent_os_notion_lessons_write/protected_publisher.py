"""Protected startup/drain adapter for one existing Notion create lane.

Call from the protected supervisor with the independently authenticated policy
and assignment providers. The worker process must never import or invoke this
launcher. Nothing in this module registers or enables a deployment.
"""
from __future__ import annotations

import os

from .admission import _get
from .auto_publish import _git, _main_sha, _read_manifest
from .learning_connection import _EVENT, consume_protected_event, load_protected_publication_config
from .learning_journal_ipc import JournalReader, MAX_JOURNAL_KEYS
from .live import LessonsReadback, LiveLessonsClient


def _main_protected():
    branch = _get("/branches/main")
    rules = _get("/rulesets/19123362")
    checks = [r.get("parameters", {}).get("required_status_checks") for r in rules.get("rules", [])
              if r.get("type") == "required_status_checks"]
    return (branch.get("name") == "main" and branch.get("protected") is True
            and _get("").get("default_branch") == "main" and rules.get("id") == 19123362
            and rules.get("target") == "branch" and rules.get("enforcement") == "active"
            and rules.get("conditions", {}).get("ref_name") == {"include": ["~DEFAULT_BRANCH"], "exclude": []}
            and checks == [[{"context": "agent-os/authoritative-aggregate", "integration_id": 15368}]])


def _receipt_writer(journal):
    # These identity fields are the same on re-verification of a recovered
    # page. A different page/revision under the same event is a conflict.
    fields = ("page_id", "lesson_id", "revision", "source_id", "request_id",
              "content_digest", "runtime_head")

    def record(event_key, receipt):
        identity = {field: receipt[field] for field in fields}
        identity.update(write_causality_established=False, publication_authorized=False, activation_authorized=False)
        journal.stage_learning_once(event_key, identity)
        return journal.read_staged_learning(event_key) == identity
    return record


def run_protected_publisher(*, policy_is_current, grant_is_current, window=0):
    """Run one 128-key recovery window. The supervisor schedules windows 0–31.

    The deployment must bind authenticated policy/outcome providers explicitly;
    neither environment values nor journal data can substitute for those ports.
    """
    switch = os.environ.get("AGENT_OS_LEARNING_PUBLISH_ENABLED", "false")
    if switch == "false":
        return "learning-publication-disabled"
    try:
        if (switch != "true" or not callable(policy_is_current) or not callable(grant_is_current)
                or type(window) is not int or not 0 <= window < MAX_JOURNAL_KEYS // 128):
            return "learning-publication-blocked"
        config = load_protected_publication_config(os.environ)
        checkout = _git("rev-parse", "--verify", "HEAD")
        clean = _git("status", "--porcelain", "--untracked-files=all")
        if (checkout.returncode != 0 or clean.returncode != 0 or clean.stdout
                or checkout.stdout.decode("ascii").strip() != config.main_sha
                or _main_sha() != config.main_sha or not _main_protected()
                or policy_is_current(config.policy_revision, config.source_id) is not True):
            return "learning-publication-blocked"
        token = os.environ.get("AGENT_OS_LEARNING_READBACK_TOKEN", "").strip()
        if not token or token == os.environ.get("NOTION_TOKEN", "").strip():
            return "learning-independent-reader-unavailable"

        from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
        from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

        journal = JournalReader(os.environ["AGENT_OS_LEARNING_JOURNAL_SOCKET"],
                                journal_uid=int(os.environ["AGENT_OS_LEARNING_JOURNAL_UID"]))
        receipts = FileTaskRequestJournal(
            os.environ["AGENT_OS_LEARNING_RECEIPTS_DIR"], task_id="learning-receipts")
        keys = journal.staged_learning_keys()
        if (type(keys) is not tuple or len(keys) > MAX_JOURNAL_KEYS
                or not all(_EVENT.fullmatch(key) for key in keys)):
            return "learning-publication-blocked"
        record = _receipt_writer(receipts)

        def reader(_request_id):
            return LessonsReadback(config.source_id,
                                   adapter_factory=lambda: NotionReadOnlyAdapter(token=token))

        def client_factory(request_id):
            from .admission import WriteBlocked
            from .catalog import lesson_for
            from .writer import _check_schema

            independent = reader(request_id)
            if independent.verify_binding() != config.source_id:
                raise WriteBlocked("canonical-lessons-destination-mismatch")
            _check_schema(independent.schema(), config.source_id, lesson_for(request_id))
            return LiveLessonsClient(request_id)

        unresolved = False
        for key in keys[window * 128:(window + 1) * 128]:
            if receipts.read_staged_learning(key) is not None:
                continue  # durable receipt is only a skip, never a new authorization
            outcome = consume_protected_event(
                config, key, read_staged=journal.read_staged_learning, current_main=_main_sha,
                main_is_protected=_main_protected, policy_is_current=policy_is_current,
                grant_is_current=grant_is_current, read_reviewed_manifest=_read_manifest,
                client_factory=client_factory, reader_factory=reader, record_verified=record,
            )
            unresolved |= outcome not in ("learning-publication-verified", "learning-existing-lesson-verified")
        return "learning-publication-unconfirmed" if unresolved else "learning-recovery-scan-complete"
    except Exception:
        return "learning-publication-unconfirmed"
