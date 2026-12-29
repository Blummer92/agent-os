"""Operator-run, private CKR6 FTS5 capture and deterministic offline replay.

No production caller imports this script. The capture command never scores;
comparison requires an independently issued receipt hash.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys

PINNED_MERGE = "4685bd5e72bad5f33b025f9600e9354bedab93b5"
# Exact compact JSON bytes of #4318 comment 7674974450, including one trailing LF.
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


def _provider_complete_adapter(adapter_type, error_type):
    """Use the existing Notion adapter while retaining pre-projection status.

    The read composition drops provider ``request_status`` when it projects
    a page. Check it at the HTTP response boundary, before it is discarded,
    as the established #4026 capture guard does. Ordinary Notion responses
    without this optional field still use CKR11's canonical pagination proof.
    """
    class CompleteSnapshotAdapter(adapter_type):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.provider_status_evidence: list[str] = []

        def _post_query_data_source(self, *args, **kwargs):
            page = super()._post_query_data_source(*args, **kwargs)
            if type(page) is not dict:
                raise error_type("Notion API snapshot response is malformed")
            status = page.get("request_status")
            if "request_status" in page and (
                type(status) is not dict or status.get("type") != "complete"
            ):
                raise error_type("Notion API snapshot response is incomplete")
            self.provider_status_evidence.append(
                "complete" if "request_status" in page else "not-reported"
            )
            return page

    return CompleteSnapshotAdapter()


def _capture_with_canonical_retrieval(
    output: Path, request: object, query: dict, execute_read, orchestrate,
    *, max_pages: int, provider_evidence: list[str] | None = None,
) -> dict:
    """Record the existing CKR6 snapshot read; never own its cursor or bounds.

    CKR11's orchestrator dispatches, paginates and verifies completion. We
    preserve exactly the pages it requested for the pinned offline evaluator.
    Incomplete reads never produce a receipt or a scorable snapshot.
    """
    _private_new_directory(output)
    captured: list[tuple[dict, bytes]] = []
    latest_revision: str | None = None

    def recording_read(page_query):
        nonlocal latest_revision
        actual_query = dict(page_query)
        actual_query.pop("start_cursor", None)
        if actual_query != query:
            raise Refusal("capture-noncanonical-query")
        page = execute_read(page_query)
        if type(page) is not dict or type(page.get("results")) is not list:
            raise Refusal("capture-page-invalid")
        # This is only a byte bound and evidence recording, not pagination.
        raw = json.dumps(page, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
        if len(raw) > MAX_PAGE_BYTES or len(captured) >= max_pages:
            raise Refusal("capture-page-or-count-overbound")
        captured.append((page, raw))
        for row in page["results"]:
            revision = row.get("last_edited_time") if type(row) is dict else None
            if type(revision) is str and (latest_revision is None or revision > latest_revision):
                latest_revision = revision
        return page

    result = orchestrate(request, execute_read=recording_read)
    status = getattr(getattr(result, "lesson_retrieval_status", None), "value", None)
    diagnostics = getattr(result, "retrieval_diagnostics", {})
    if (not captured or status not in {"sufficient", "insufficient", "manual-review"}
            or type(diagnostics) is not dict
            or diagnostics.get("read_count") != len(captured)
            or diagnostics.get("incomplete_reason_code") is not None
            or captured[-1][0].get("has_more") is not False
            or (provider_evidence is not None and (
                len(provider_evidence) != len(captured)
                or any(status not in {"complete", "not-reported"}
                       for status in provider_evidence)))):
        raise Refusal("canonical-snapshot-incomplete")

    pages = []
    total_rows = 0
    for index, (page, raw) in enumerate(captured):
        name = f"page_{index:03d}.json"
        _write_private(output / name, raw)
        count = len(page["results"])
        total_rows += count
        pages.append({"file": name, "sha256": sha256(raw).hexdigest(),
                      "rows": count, "has_more": page["has_more"],
                      "next_cursor_present": bool(page.get("next_cursor"))})
    receipt = {"schema": "ckr500-canonical-snapshot/v1",
               "captured_utc": datetime.now(timezone.utc).isoformat(),
               "selector_commit": PINNED_MERGE, "query": query,
               "complete": True, "total_rows": total_rows, "pages": pages,
               "source_revision_watermark": latest_revision}
    if provider_evidence is not None:
        receipt["provider_completion_evidence"] = {
            "pages_checked": len(provider_evidence),
            "reported_complete": provider_evidence.count("complete"),
            "not_reported": provider_evidence.count("not-reported"),
        }
    raw_receipt = json.dumps(receipt, sort_keys=True, indent=1).encode("utf-8")
    if len(raw_receipt) > MAX_RECEIPT_BYTES:
        raise Refusal("capture-receipt-overbound")
    _write_private(output / "receipt.json", raw_receipt)
    return {"pages": len(pages), "rows": total_rows,
            "captured_utc": receipt["captured_utc"],
            "source_revision_watermark": latest_revision}


def capture(args, checkout: Path, request: object) -> int:
    if not args.acknowledge_approved_capture:
        raise Refusal("explicit-custodian-acknowledgement-required")
    if not os.getenv("NOTION_TOKEN") or not os.getenv("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID"):
        raise Refusal("notion-read-bindings-missing")
    from agent_memory_context_manager import lesson_retrieval_orchestrator as orchestrator
    from agent_memory_context_manager.coding_knowledge_selection import RetrievalEscalation
    from agent_memory_context_manager.lesson_preflight import plan_lesson_preflight
    for module in (orchestrator,):
        _require_pinned_module(module, checkout)
    if request.known_knowledge_refs or request.attempted_retrieval or not plan_lesson_preflight(request).retrieval_required:
        raise Refusal("request-not-full-snapshot-route")
    query = orchestrator.build_escalation_query(request, RetrievalEscalation.WORKSPACE_SEARCH)

    # The production CKR6 reader returns one page per call; the existing
    # orchestrator owns the 32-page cursor loop and completeness validation.
    # No dependency on the disposable one-time #4026 harness or its limits.
    from agent_os_execution_service import lesson_reader_composition as composition
    _require_pinned_module(composition, checkout)
    # Reuse the adapter types already bound by the canonical composition layer.
    # scripts/** must not import workflow_scheduler directly (#752/#912).
    # Also pin the actual transitive adapter origins, not only composition.
    adapter_type = composition.NotionReadOnlyAdapter
    error_type = composition.NotionReadOnlyAdapterError
    for exposed_type in (adapter_type, error_type):
        _require_pinned_module(sys.modules.get(exposed_type.__module__), checkout)
    # Guard the provider's optional request_status before the canonical route
    # projects it away; a terminal cursor never overrides an incomplete status.
    adapter = _provider_complete_adapter(adapter_type, error_type)
    route = composition.resolve_lesson_read_route(adapter=adapter)
    if route.execute_read is None:
        raise Refusal("canonical-reader-unavailable")
    _capture_with_canonical_retrieval(
        args.output, request, query, route.execute_read,
        orchestrator.orchestrate_lesson_retrieval,
        max_pages=orchestrator.SNAPSHOT_MAX_PAGES,
        provider_evidence=adapter.provider_status_evidence,
    )
    # Avoid exposing counts or source metadata in potentially public runner logs.
    print(json.dumps({"status": "capture-complete-private"}, sort_keys=True))
    return 0


def _evaluate_pinned(args, checkout: Path) -> int:
    """Inside EACH evaluator process, verify the exact checkout and imports.

    This is an internal CLI branch; the parent comparison invokes it twice.
    A successful parent-side check is not evidence of what a child executed.
    """
    from agent_memory_context_manager import (
        lesson_fts5_replay as replay,
        lesson_fts5_shadow as shadow,
        lesson_retrieval_orchestrator as orchestrator,
        lesson_activation_bridge as activation,
        coding_knowledge_selection as selection,
        lesson_preflight as preflight,
    )
    for module in (replay, shadow, orchestrator, activation, selection, preflight):
        _require_pinned_module(module, checkout)
    return replay.main([
        "--request", str(args.request), "--snapshot", str(args.snapshot),
        "--approved-receipt-sha256", args.approved_receipt_sha256,
    ])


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
        cmd = [sys.executable, str(Path(__file__).resolve()),
               "--checkout", str(checkout), "--request", str(args.request),
               "_evaluate-pinned", "--snapshot", str(args.snapshot),
               "--approved-receipt-sha256", digest]
        try:
            run = subprocess.run(cmd, cwd=checkout, capture_output=True,
                                 timeout=120, check=False)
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
    worker = sub.add_parser("_evaluate-pinned", help=argparse.SUPPRESS)
    worker.add_argument("--snapshot", required=True, type=Path)
    worker.add_argument("--approved-receipt-sha256", required=True)
    args = parser.parse_args(argv)
    old_umask = os.umask(0o077)
    try:
        checkout = _check_checkout(args.checkout)
        request = _load_exact_request(args.request, checkout)
        if args.operation == "capture":
            return capture(args, checkout, request)
        if args.operation == "compare":
            return compare(args, checkout)
        return _evaluate_pinned(args, checkout)
    except (Refusal, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        reason = str(exc) if type(exc) is Refusal else "private-handoff-invalid-or-unavailable"
        print(json.dumps({"status": "blocked", "reason": reason}, sort_keys=True))
        return 2
    finally:
        os.umask(old_umask)


if __name__ == "__main__":
    raise SystemExit(main())