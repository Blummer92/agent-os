"""Operator-run, private CKR6 FTS5 capture and deterministic offline replay.

No production caller imports this script. The capture command never scores;
comparison requires an independently issued receipt hash.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys

PINNED_MERGE = "4685bd5e72bad5f33b025f9600e9354bedab93b5"
# Canonical compact JSON envelope of the verified #4318 comment (7674974450).
REQUEST_SHA256 = "4958d0fa8abc243a95bf06a7dca415a0d8bcb9c964009867c8c8099e80b82502"
MAX_REQUEST_BYTES = 16 * 1024
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_RECEIPT_BYTES = 32 * 1024


class Refusal(ValueError):
    """Bounded, non-sensitive failure category."""


def _private_parent(path: Path) -> None:
    parent = path.parent
    if path.is_symlink() or parent.is_symlink():
        raise Refusal("private-path-symlink")
    info = parent.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Refusal("private-parent-not-owner-only")


def _private_new_directory(path: Path) -> None:
    _private_parent(path)
    path.mkdir(mode=0o700, exist_ok=False)
    path.chmod(0o700)


def _write_private(path: Path, payload: bytes) -> None:
    with path.open("xb") as file:
        file.write(payload)
    path.chmod(0o600)


def _check_checkout(checkout: Path) -> Path:
    checkout = checkout.resolve(strict=True)
    try:
        observed = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError) as exc:
        raise Refusal("pinned-checkout-unverifiable") from exc
    if observed != PINNED_MERGE:
        raise Refusal("pinned-checkout-mismatch")
    try:
        dirty = subprocess.run(
            ["git", "-C", str(checkout), "status", "--porcelain", "--untracked-files=all"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        raise Refusal("pinned-checkout-unverifiable") from exc
    if dirty:
        raise Refusal("pinned-checkout-not-clean")
    return checkout


def _require_pinned_module(module: object, checkout: Path) -> None:
    try:
        Path(module.__file__).resolve(strict=True).relative_to(checkout)
    except (AttributeError, OSError, ValueError) as exc:
        raise Refusal("unpinned-runtime-import") from exc


def _load_exact_request(path: Path, checkout: Path):
    from agent_os_execution_service import ckr6_github_bridge as bridge
    from agent_memory_context_manager import lesson_fts5_replay as replay
    _require_pinned_module(bridge, checkout)
    _require_pinned_module(replay, checkout)
    if path.is_symlink() or not path.is_file():
        raise Refusal("request-not-regular")
    with path.open("rb") as file:
        raw = file.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES or sha256(raw).hexdigest() != REQUEST_SHA256:
        raise Refusal("request-not-original-4318")
    envelope = bridge.parse_envelope(json.loads(raw, object_pairs_hook=replay._unique_object))
    if (envelope.operation != "issue-start" or envelope.repository != "Blummer92/agent-os"
            or envelope.issue_number != 4318):
        raise Refusal("request-identity-mismatch")
    request = bridge._request(envelope)
    return request


def _record_page(page: object, expected_index: int, cursor: str | None, seen: set[str | None], rows: int,
                 page_size: int, row_limit: int) -> tuple[bytes, str | None, bool, int]:
    if cursor in seen or type(page) is not dict:
        raise Refusal("capture-cursor-or-page-invalid")
    seen.add(cursor)
    values = page.get("results")
    has_more = page.get("has_more")
    next_cursor = page.get("next_cursor")
    if (type(values) is not list or len(values) > page_size
            or any(type(row) is not dict for row in values)
            or type(has_more) is not bool or rows + len(values) > row_limit):
        raise Refusal("capture-page-invalid-or-overbound")
    if has_more and (type(next_cursor) is not str or not next_cursor or next_cursor in seen):
        raise Refusal("capture-pagination-invalid")
    if not has_more and next_cursor not in (None, ""):
        raise Refusal("capture-terminal-cursor-invalid")
    raw = json.dumps(page, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_PAGE_BYTES:
        raise Refusal("capture-page-overbound")
    return raw, next_cursor if has_more else None, has_more, len(values)


def _write_capture(query: dict, execute_read, output: Path, *, max_pages: int, page_size: int,
                   row_limit: int) -> dict:
    _private_new_directory(output)
    cursor = None
    seen: set[str | None] = set()
    pages: list[dict] = []
    total_rows = 0
    complete = False
    latest_revision = None
    for index in range(max_pages):
        payload = dict(query)
        if cursor is not None:
            payload["start_cursor"] = cursor
        response = execute_read(payload)
        raw, cursor, has_more, nrows = _record_page(
            response, index, cursor, seen, total_rows, page_size, row_limit,
        )
        filename = f"page_{index:03d}.json"
        _write_private(output / filename, raw)
        pages.append({"file": filename, "sha256": sha256(raw).hexdigest(),
                      "rows": nrows, "has_more": has_more,
                      "next_cursor_present": bool(cursor)})
        total_rows += nrows
        # Only for a private revision watermark; not used to infer relevance.
        for row in response["results"]:
            rev = row.get("last_edited_time")
            if type(rev) is str and (latest_revision is None or rev > latest_revision):
                latest_revision = rev
        if not has_more:
            complete = True
            break
    if not complete:
        raise Refusal("capture-incomplete-bound-exhausted")
    receipt = {"schema": "ckr500-canonical-snapshot/v1", "complete": True,
               "captured_utc": datetime.now(timezone.utc).isoformat(),
               "source_revision_watermark": latest_revision,
               "selector_commit": PINNED_MERGE, "query": query,
               "total_rows": total_rows, "pages": pages}
    raw_receipt = json.dumps(receipt, sort_keys=True, indent=1).encode("utf-8")
    if len(raw_receipt) > MAX_RECEIPT_BYTES:
        raise Refusal("capture-receipt-overbound")
    _write_private(output / "receipt.json", raw_receipt)
    return {"captured_utc": receipt["captured_utc"], "pages": len(pages), "rows": total_rows}


def capture(args, checkout: Path, request: object) -> int:
    if not args.acknowledge_approved_capture:
        raise Refusal("explicit-custodian-acknowledgement-required")
    if not os.getenv("NOTION_TOKEN") or not os.getenv("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID"):
        raise Refusal("notion-read-bindings-missing")
    from agent_memory_context_manager import lesson_retrieval_orchestrator as orchestrator
    from agent_memory_context_manager.coding_knowledge_selection import RetrievalEscalation
    from agent_memory_context_manager.lesson_preflight import plan_lesson_preflight
    from agent_os_execution_service import lesson_reader_composition as composition
    from workflow_scheduler.adapters import notion_readonly_adapter as notion
    for module in (orchestrator, composition, notion):
        _require_pinned_module(module, checkout)
    if request.known_knowledge_refs or request.attempted_retrieval or not plan_lesson_preflight(request).retrieval_required:
        raise Refusal("request-not-full-snapshot-route")
    query = orchestrator.build_escalation_query(request, RetrievalEscalation.WORKSPACE_SEARCH)

    # Reuse the frozen #4026 API-completeness wrapper *without modifying* its code.
    import importlib.util
    source = checkout / "08_Tooling/ckr6-4026-one-time/capture_snapshot.py"
    spec = importlib.util.spec_from_file_location("ckr4026_readonly_capture", source)
    if spec is None or spec.loader is None:
        raise Refusal("frozen-adapter-unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not issubclass(module._CompleteSnapshotAdapter, notion.NotionReadOnlyAdapter):
        raise Refusal("frozen-adapter-unavailable")
    route = composition.resolve_lesson_read_route(adapter=module._CompleteSnapshotAdapter())
    if route.execute_read is None:
        raise Refusal("canonical-reader-unavailable")
    summary = _write_capture(query, route.execute_read, args.output,
                             max_pages=orchestrator.SNAPSHOT_MAX_PAGES,
                             page_size=orchestrator.SNAPSHOT_PAGE_SIZE,
                             row_limit=orchestrator.SNAPSHOT_MAX_ROWS)
    # Avoid exposing counts or source metadata in potentially public runner logs.
    print(json.dumps({"status": "capture-complete-private"}, sort_keys=True))
    return 0


def compare(args, checkout: Path) -> int:
    digest = args.approved_receipt_sha256
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise Refusal("independent-receipt-pin-required")
    if not args.snapshot.is_dir() or args.snapshot.is_symlink():
        raise Refusal("private-snapshot-unavailable")
    info = args.snapshot.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Refusal("private-snapshot-permissions-invalid")
    _private_new_directory(args.output)
    reports = []
    for number in (1, 2):
        cmd = [sys.executable, "-m", "agent_memory_context_manager.lesson_fts5_replay",
               "--request", str(args.request), "--snapshot", str(args.snapshot),
               "--approved-receipt-sha256", digest]
        try:
            run = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refusal("offline-evaluator-invocation-failed") from exc
        _write_private(args.output / f"run{number}.json", run.stdout)
        if run.returncode != 0:
            print(json.dumps({"status": "blocked", "exit_code": run.returncode,
                              "reason": "offline-evaluator-refused"}, sort_keys=True))
            return 2
        try:
            report = json.loads(run.stdout)
            if report.get("mode") != "offline-observation-only" or report.get("state") != "scored":
                raise ValueError("not scored")
        except (ValueError, AttributeError, TypeError) as exc:
            raise Refusal("offline-evaluator-report-invalid") from exc
        reports.append(report)
    summary = {"status": "scored-private", "deterministic": reports[0] == reports[1],
               "tested_sha": PINNED_MERGE, "sqlite_version": sqlite3.sqlite_version,
               "receipt_sha256": digest, "report": reports[0]}
    _write_private(args.output / "private-comparison.json",
                   json.dumps(summary, sort_keys=True, indent=1).encode("utf-8"))
    print(json.dumps({"status": "scored-private" if summary["deterministic"] else "determinism-mismatch",
                      "report_location": "private-comparison.json"}, sort_keys=True))
    return 0 if summary["deterministic"] else 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True, type=Path, help="Git checkout at pinned #4320 merge SHA")
    parser.add_argument("--request", required=True, type=Path, help="Exact private request.json from #4318 handoff")
    sub = parser.add_subparsers(dest="operation", required=True)
    capture_parser = sub.add_parser("capture", help="Private owner-approved Notion capture only")
    capture_parser.add_argument("--output", required=True, type=Path)
    capture_parser.add_argument("--acknowledge-approved-capture", action="store_true",
                                help="Operator assertion only; does not establish independent authorization")
    compare_parser = sub.add_parser("compare", help="Run pinned offline evaluator twice")
    compare_parser.add_argument("--snapshot", required=True, type=Path)
    compare_parser.add_argument("--approved-receipt-sha256", required=True)
    compare_parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    old_umask = os.umask(0o077)
    try:
        checkout = _check_checkout(args.checkout)
        _load_exact_request(args.request, checkout)
        # Re-import only after pinning and verifying the exact public envelope.
        from agent_os_execution_service import ckr6_github_bridge as bridge
        from agent_memory_context_manager import lesson_fts5_replay as replay
        request = bridge._request(bridge.parse_envelope(
            replay._read_pinned(args.request, REQUEST_SHA256, MAX_REQUEST_BYTES)))
        return capture(args, checkout, request) if args.operation == "capture" else compare(args, checkout)
    except (Refusal, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        reason = str(exc) if type(exc) is Refusal else "private-handoff-invalid-or-unavailable"
        print(json.dumps({"status": "blocked", "reason": reason}, sort_keys=True))
        return 2
    finally:
        os.umask(old_umask)


if __name__ == "__main__":
    raise SystemExit(main())
