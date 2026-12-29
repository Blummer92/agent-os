"""Blind CKR 500-PR replay harness (pinned selector cd068fc9, no model calls).

For every case x view x arm it either runs the canonical trusted path
    ckr6_github_bridge.parse_envelope -> classify_envelope -> _execute_with_read_route
    -> activate_issue_start_lesson_preflight -> orchestrate_lesson_retrieval
    -> normalize_lesson_row -> select_coding_knowledge
against a frozen page chain captured by the canonical reader (capture_snapshot.py),
or records why it could not run. It never fabricates a catalog, never rescores,
and never drops wrong extra selections.

Views
  retrospective : complete current snapshot (--snapshot DIR with receipt.json + page_NNN.json)
  draft         : the same verified snapshot + the 14 offline proposals (declared fixture mapping)
  historical    : per-case run-time snapshot (--historical-map JSON case_id -> snapshot DIR)
Arms: baseline (row as read) + V5.71/V5.73/V5.74/V5.77 (only LL-122 "Supporting Cases" replaced).

Statuses: complete | incomplete | unavailable | unscorable.  selected_ids is the exact
canonical selected array for complete rows and null for every row that did not run.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping

from agent_memory_context_manager.coding_knowledge_selection import RetrievalEscalation
from agent_memory_context_manager.lesson_activation_bridge import (
    _rich_text_or_unique_id,
    normalize_lesson_row,
)
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence
from agent_memory_context_manager.lesson_retrieval_orchestrator import build_escalation_query
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.lesson_reader_composition import (
    LessonReadRouteResolution,
    LessonReadRouteStatus,
)

VIEWS = ("historical", "retrospective", "draft")
ARMS = ("baseline", "V5.71", "V5.73", "V5.74", "V5.77")
TARGET_LESSON = "LL-122"
DRAFT_MAPPING_VERSION = "draft-fixture-mapping-v1"
_LEARNING_TYPE = {"failure-avoidance": "Mistake", "quality-assurance": "QA feedback", "testing": "Testing lesson",
                  "deployment": "Deployment lesson", "authorization-routing": "Scope/permission lesson",
                  "scheduling": "Trigger lesson"}
_AREA = {"agent-os": "Governance", "python": "Automation"}


def sha256_json(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _text_item(value: str) -> dict[str, Any]:
    return {"type": "text", "text": {"content": value, "link": None}, "plain_text": value, "href": None,
            "annotations": {"bold": False, "italic": False, "strikethrough": False, "underline": False,
                            "code": False, "color": "default"}}


def _rich(value: str) -> dict[str, Any]:
    return {"type": "rich_text", "rich_text": [_text_item(value)]}


# ---------------------------------------------------------------- corpora
def load_snapshot(directory: Path) -> tuple[list[dict], dict]:
    receipt = json.loads((directory / "receipt.json").read_text())
    pages = []
    for entry in receipt["pages"]:
        raw = (directory / entry["file"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError(f"snapshot page hash mismatch: {entry['file']}")
        pages.append(json.loads(raw))
    if not pages or pages[-1].get("has_more") is not False:
        raise ValueError("snapshot receipt does not prove a complete page chain")
    return pages, receipt


def lesson_identity(row: Mapping[str, Any]) -> str | None:
    props = row.get("properties") if isinstance(row, Mapping) else None
    return _rich_text_or_unique_id(props.get("Lesson ID")) if isinstance(props, Mapping) else None


def target_state(pages: list[dict]) -> dict[str, Any]:
    hits = [(pi, ri) for pi, page in enumerate(pages) for ri, row in enumerate(page.get("results", []))
            if lesson_identity(row) == TARGET_LESSON]
    if len(hits) != 1:
        return {"present": False, "count": len(hits), "eligible": False,
                "reason": "arm-target-absent" if not hits else "arm-target-nonunique"}
    pi, ri = hits[0]
    lesson = normalize_lesson_row(pages[pi]["results"][ri])
    eligible = (isinstance(lesson, LessonRecordEvidence) and lesson.surface_before_work and not lesson.archived
                and lesson.status in ("New", "Applied", "Needs follow-up"))
    return {"present": True, "count": 1, "page": pi, "row": ri, "eligible": bool(eligible),
            "normalized": isinstance(lesson, LessonRecordEvidence),
            "skip_reason": None if isinstance(lesson, LessonRecordEvidence) else lesson.reason,
            "reason": None if eligible else "arm-target-ineligible"}


def apply_arm(pages: list[dict], state: dict, wording: str) -> list[dict]:
    """Return a deep copy in which ONLY the target row's Supporting Cases differs."""
    out = copy.deepcopy(pages)
    row = out[state["page"]]["results"][state["row"]]
    before = {k: v for k, v in row["properties"].items() if k != "Supporting Cases"}
    prop = _rich(wording)
    if isinstance(row["properties"].get("Supporting Cases"), Mapping) and "id" in row["properties"]["Supporting Cases"]:
        prop["id"] = row["properties"]["Supporting Cases"]["id"]
    row["properties"]["Supporting Cases"] = prop
    original = pages[state["page"]]["results"][state["row"]]
    assert {k: v for k, v in row.items() if k != "properties"} == {k: v for k, v in original.items() if k != "properties"}
    assert {k: v for k, v in row["properties"].items() if k != "Supporting Cases"} == before
    parsed = normalize_lesson_row(row)
    if not isinstance(parsed, LessonRecordEvidence):
        raise ValueError(f"arm wording does not normalize: {parsed.reason}")
    return out


def draft_rows(proposals: list[dict]) -> list[dict]:
    rows = []
    for p in proposals:
        c = p["hypothetical_candidate"]
        refs = list(c["canonical_github_refs"])
        props = {
            "Lesson ID": _rich(p["proposal_id"]),
            "Lesson Learned": {"type": "title", "title": [_text_item(c["title"])]},
            "Status": {"type": "select", "select": {"name": "New"}},
            "Surface Before Work?": {"type": "checkbox", "checkbox": True},
            "Area": {"type": "select", "select": {"name": _AREA[c["ecosystem"]]}},
            "Applies To": {"type": "multi_select", "multi_select": []},
            "Learning Type": {"type": "select", "select": {"name": _LEARNING_TYPE[c["capability_kind"]]}},
            "Source Link": {"type": "url", "url": refs[0]},
            "Guardrail": _rich(c["guardrail"]),
            "What To Do Next Time": _rich(c["what_to_do_next_time"]),
        }
        if refs[1:]:
            props["Supporting Source Links"] = {"type": "rich_text", "rich_text": [_text_item(r) for r in refs[1:]]}
        rows.append({"object": "page", "id": "draft-" + p["proposal_id"], "url": p["producer_result"],
                     "last_edited_time": "unpublished-draft:" + p["proposal_id"], "properties": props})
    return rows


def with_drafts(pages: list[dict], rows: list[dict]) -> list[dict]:
    out = copy.deepcopy(pages)
    last = out[-1]
    room = 100 - len(last["results"])
    last["results"].extend(rows[:room])
    rest = rows[room:]
    if rest:
        last["has_more"], last["next_cursor"] = True, "draft-supplement-cursor"
        out.append({"object": "list", "results": rest, "has_more": False, "next_cursor": None})
    return out


class ReplayExecutor:
    """Serve a frozen canonical page chain verbatim; record finite receipts."""

    def __init__(self, pages: list[dict], expected_query: dict):
        self.pages, self.expected, self.calls = pages, expected_query, []

    def __call__(self, query: Mapping[str, Any]) -> Mapping[str, Any]:
        q = dict(query)
        cursor = q.pop("start_cursor", None)
        if q != self.expected:
            self.calls.append("query-mismatch")
            raise RuntimeError("notion-replay-query-mismatch")
        index = 0 if cursor is None else next(
            (i + 1 for i, p in enumerate(self.pages) if p.get("next_cursor") == cursor), None)
        if index is None or index >= len(self.pages):
            self.calls.append("cursor-unknown")
            raise RuntimeError("notion-replay-cursor-unknown")
        self.calls.append(f"page-{index}")
        return copy.deepcopy(self.pages[index])


# ---------------------------------------------------------------- runner
def run_case(envelope_json: dict, pages: list[dict]) -> tuple[dict, dict, list[str]]:
    envelope = bridge.parse_envelope(envelope_json)
    classification = bridge.classify_envelope(envelope)
    expected = build_escalation_query(bridge._request(envelope), RetrievalEscalation.WORKSPACE_SEARCH)
    executor = ReplayExecutor(pages, expected)
    route = LessonReadRouteResolution(status=LessonReadRouteStatus.CONFIGURED_CANONICAL_READER,
                                      execute_read=executor, reason_code="configured-canonical-reader")
    sink: list[dict] = []
    result = bridge._execute_with_read_route(envelope, retrieval_required=classification["retrieval_required"],
                                             route=route, diagnostics_sink=sink)
    return result, (sink[0] if sink else {}), executor.calls


def disposition(result: dict, diag: dict) -> str:
    """complete only when the canonical snapshot read finished; never treat a failed read as abstention."""
    codes = set(result.get("reason_codes") or ())
    read_failed = (
        diag.get("incomplete_reason_code", "none") != "none"
        or diag.get("retrieval_reason_code", "none") != "none"
        or diag.get("selection_basis") == "not-evaluated"
        or any(c.startswith("lesson-read-") or c.startswith("notion-") or c == "capability-unavailable" for c in codes)
    )
    return "incomplete" if read_failed else "complete"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", required=True, type=Path)
    ap.add_argument("--arms", required=True, type=Path)
    ap.add_argument("--drafts", required=True, type=Path)
    ap.add_argument("--snapshot", type=Path, help="canonical current snapshot dir (receipt.json + pages)")
    views = ap.add_mutually_exclusive_group()
    views.add_argument("--current-only", action="store_true", help="emit only retrospective and draft views")
    views.add_argument("--historical-map", type=Path, help="JSON {case_id: snapshot dir} of verified run-time snapshots")
    ap.add_argument("--blocked-reason", default="catalog-snapshot-unavailable-on-approved-route")
    ap.add_argument("--cases", type=Path, help="optional newline list of case_ids (calibration)")
    ap.add_argument("--target-lesson", default="LL-122", help="arm target identity (self-test uses SYNTH-122)")
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    global TARGET_LESSON
    TARGET_LESSON = args.target_lesson

    requests = [json.loads(line) for line in args.requests.read_text().splitlines()]
    if args.cases:
        wanted = set(args.cases.read_text().split())
        requests = [r for r in requests if r["case_id"] in wanted]
    variants = json.loads(args.arms.read_text())["variants"]
    proposals = json.loads(args.drafts.read_text())

    corpora: dict[str, Any] = {"retrospective": None, "draft": None}
    corpus_meta: dict[str, Any] = {}
    if args.snapshot:
        pages, receipt = load_snapshot(args.snapshot)
        corpora["retrospective"] = pages
        corpora["draft"] = with_drafts(pages, draft_rows(proposals))
        corpus_meta = {"snapshot_receipt_sha256": sha256_json(receipt), "snapshot_rows": sum(len(p["results"]) for p in pages),
                       "draft_mapping": DRAFT_MAPPING_VERSION, "draft_rows": len(proposals)}
    hist_map = json.loads(args.historical_map.read_text()) if args.historical_map else {}

    args.out.mkdir(parents=True, exist_ok=True)
    preds, report = [], []
    for req in requests:
        for view in (VIEWS[1:] if args.current_only else VIEWS):
            if view == "historical":
                hdir = hist_map.get(req["case_id"])
                base_pages = load_snapshot(Path(hdir))[0] if hdir else None
                blocked = "historical-runtime-eligibility-unverifiable"
            else:
                base_pages = corpora[view]
                blocked = args.blocked_reason + ("; draft supplement requires the verified snapshot" if view == "draft" else "")
            state = target_state(base_pages) if base_pages is not None else None
            for arm in ARMS:
                row = {"view": view, "arm": arm, "case_id": req["case_id"]}
                detail = dict(row, pr=req["pr"], audited_head_sha=req["audited_head_sha"],
                              selector_commit="cd068fc9af0e9bdb5310fa1adaa798fcb2f934c5")
                if req["status"] != "scorable":
                    row.update(status="unscorable", selected_ids=None)
                    detail.update(status="unscorable", ran=False, reason=req["unscorable_reason"])
                elif base_pages is None:
                    row.update(status="unavailable", selected_ids=None)
                    detail.update(status="unavailable", ran=False, reason=blocked)
                elif arm != "baseline" and not state["eligible"]:
                    row.update(status="unavailable", selected_ids=None)
                    detail.update(status="unavailable", ran=False, reason=state["reason"], target_state=state)
                else:
                    pages = base_pages if arm == "baseline" else apply_arm(base_pages, state, variants[arm])
                    result, diag, calls = run_case(req["envelope"], pages)
                    status = disposition(result, diag)
                    row.update(status=status, selected_ids=list(result["selected_lesson_ids"]) if status == "complete" else None)
                    detail.update(status=status, ran=True, canonical_status=result["status"],
                                  selected_lesson_ids=list(result["selected_lesson_ids"]),
                                  reason_codes=list(result["reason_codes"]), diagnostics=diag, replay_calls=calls,
                                  corpus_sha256=sha256_json(pages), target_state=state, **corpus_meta)
                preds.append(row)
                report.append(detail)
    with (args.out / "predictions.jsonl").open("w") as fh:
        for row in preds:
            fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
    with (args.out / "selection_report.jsonl").open("w") as fh:
        for row in report:
            fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
    from collections import Counter
    print("rows", len(preds), dict(Counter((r["view"], r["status"]) for r in preds)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
