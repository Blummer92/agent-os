"""Validate the one-time replay's evidence before any private export."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

SELECTOR_COMMIT = "cd068fc9af0e9bdb5310fa1adaa798fcb2f934c5"
ARMS = ("baseline", "V5.71", "V5.73", "V5.74", "V5.77")
VIEWS = ("retrospective", "draft")
STATUSES = frozenset({"complete", "incomplete", "unavailable", "unscorable"})


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _hex(value, length):
    return type(value) is str and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None


def _text(value):
    return type(value) is str and 0 < len(value) <= 512 and value == value.strip()


def _text_list(value):
    return type(value) is list and all(_text(item) for item in value)


def _selection(value):
    return _text_list(value) and len(value) <= 3 and len(value) == len(set(value))


def _json_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def validate_snapshot(directory: Path) -> dict:
    receipt = json.loads((directory / "receipt.json").read_bytes())
    _require(
        type(receipt) is dict and receipt.get("schema") == "ckr500-canonical-snapshot/v1"
        and receipt.get("selector_commit") == SELECTOR_COMMIT
        and receipt.get("complete") is True and _text(receipt.get("captured_utc")),
        "invalid capture receipt",
    )
    pages = receipt.get("pages")
    _require(type(pages) is list and 1 <= len(pages) <= 5, "invalid capture page inventory")
    rows = 0
    cursors = set()
    for index, entry in enumerate(pages):
        name = f"page_{index:03d}.json"
        more = index < len(pages) - 1
        _require(
            type(entry) is dict and entry.get("file") == name and entry.get("has_more") is more
            and entry.get("next_cursor_present") is more and type(entry.get("rows")) is int,
            "invalid capture page identity or pagination",
        )
        raw = (directory / name).read_bytes()
        _require(hashlib.sha256(raw).hexdigest() == entry.get("sha256"), "capture page digest mismatch")
        page = json.loads(raw)
        _require(
            type(page) is dict and type(page.get("results")) is list and page.get("has_more") is more
            and len(page["results"]) <= 100 and entry["rows"] == len(page["results"]),
            "capture page rows or pagination disagree",
        )
        cursor = page.get("next_cursor")
        if more:
            _require(_text(cursor) and cursor not in cursors, "capture pagination is incomplete")
            cursors.add(cursor)
        else:
            _require(cursor is None, "capture terminal page carries continuation")
        rows += entry["rows"]
    _require(type(receipt.get("total_rows")) is int and receipt["total_rows"] == rows > 0,
             "capture receipt and page totals disagree")
    return receipt


def validate_full_export(run: Path, requests: Path) -> tuple[list, list, dict]:
    receipt = validate_snapshot(run / "snapshot")
    receipt_id = hashlib.sha256(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    frozen = _json_lines(requests)
    _require(
        len(frozen) == 500 and all(
            type(row) is dict and _text(row.get("case_id"))
            and row.get("status") in ("scorable", "unscorable")
            and "pr" in row and "audited_head_sha" in row
            for row in frozen
        ),
        "invalid frozen 500-case request set",
    )
    by_case = {row["case_id"]: row for row in frozen}
    _require(len(by_case) == len(frozen), "duplicate frozen case identity")
    expected = {(case, view, arm) for case in by_case for view in VIEWS for arm in ARMS}
    replay_dir = run / "replay"
    predictions = _json_lines(replay_dir / "predictions.jsonl")
    diagnostics = _json_lines(replay_dir / "selection_report.jsonl")
    _require(len(predictions) == len(expected), "full predictions must cover the frozen 500-case, two-view matrix")
    _require(len(diagnostics) == len(predictions), "full prediction and diagnostics rows disagree")
    seen = set()
    corpora = {}
    for pred, diag in zip(predictions, diagnostics):
        _require(type(pred) is dict and type(diag) is dict, "invalid prediction or diagnostic row")
        key = tuple(pred.get(k) for k in ("case_id", "view", "arm"))
        status = pred.get("status")
        _require(all(type(part) is str for part in key) and key in expected and key not in seen,
                 "full predictions must cover the frozen 500-case, two-view matrix")
        seen.add(key)
        _require(status == diag.get("status") and key == tuple(diag.get(k) for k in ("case_id", "view", "arm")),
                 "full prediction and diagnostics rows disagree")
        _require(type(status) is str and status in STATUSES, "unsupported replay status")
        req = by_case[key[0]]
        _require((status == "unscorable") == (req["status"] == "unscorable")
                 and "pr" in diag and type(diag["pr"]) is type(req["pr"]) and diag["pr"] == req["pr"]
                 and "audited_head_sha" in diag and diag["audited_head_sha"] == req["audited_head_sha"]
                 and (status == "unscorable" or _hex(req["audited_head_sha"], 40))
                 and diag.get("selector_commit") == SELECTOR_COMMIT,
                 "replay row does not bind to frozen request and selector")
        ran = status in ("complete", "incomplete")
        _require(diag.get("ran") is ran and "selected_ids" in pred, "invalid replay execution evidence")
        if not ran:
            _require(pred["selected_ids"] is None and _text(diag.get("reason")),
                     "unavailable replay must not look like abstention")
            continue
        corpus = diag.get("corpus_sha256")
        _require(
            _hex(corpus, 64) and corpora.setdefault(key[1:], corpus) == corpus
            and diag.get("snapshot_receipt_sha256") == receipt_id
            and type(diag.get("snapshot_rows")) is int and diag["snapshot_rows"] == receipt["total_rows"]
            and _text(diag.get("canonical_status")) and _text_list(diag.get("reason_codes"))
            and _text_list(diag.get("replay_calls")) and type(diag.get("diagnostics")) is dict
            and _selection(diag.get("selected_lesson_ids")),
            "missing or inconsistent replay diagnostic evidence",
        )
        if status == "complete":
            data = diag["diagnostics"]
            _require(
                type(data.get("read_count")) is int and data["read_count"] > 0 and bool(diag["replay_calls"])
                and data.get("incomplete_reason_code") == "none" and data.get("retrieval_reason_code") == "none"
                and _text(data.get("selection_basis")) and data["selection_basis"] != "not-evaluated",
                "completed replay lacks a verified read and selection evaluation",
            )
            _require(_selection(pred["selected_ids"]) and pred["selected_ids"] == diag["selected_lesson_ids"],
                     "prediction and diagnostic selections disagree")
        else:
            _require(pred["selected_ids"] is None, "incomplete replay must not look like abstention")
    return predictions, diagnostics, receipt
