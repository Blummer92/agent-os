"""Offline example using static fixture labels and public-code readbacks."""
from dataclasses import replace
import json
from pathlib import Path
import sys

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest

from .annotations import Binding, HistoricalCase, compare, packet, render, REPO_URL
from .observations import Refusal, read_fixture, observe
from .prepare_projection import LOCK

# These expected values are frozen in the fixture, never inferred from output.
PR_HEAD = "af9bc0ad39df5a9e13d4cbb0393d4a20604182b0"
PATH = "scripts/agent_os_notion_lessons_write/writer.py"
BLOB = "a1d888c6e6c7fac79a351c5ea8f599cb5fc20737"
REV = "2026-12-03T12:00:00.000Z"
LESSON = "LL-900001"  # invented fixture identity, never a catalog claim
REF = f"{REPO_URL}/blob/{PR_HEAD}/tests/agent_os_notion_lessons_write/test_writer_helper_boundaries.py"
ANCHOR = (
    (71, "7960a5e7fd2485d3e73cf76ee69b77dc7bd82354c18b82b65c6f48e1ec5a371a"),
    (72, "39fdb3279f80661e5a0ad2dfad1a0159ce57cecc4b6633d2acba38819c799126"),
    (73, "8d0fce1e4e5cc15626ed91cd7db6a7e014aae98f039fd43bca6ab84f58999717"),
)
HIST_HEAD = "da1d9ad090381b26406826fb6dbd45caeed9779e"
HIST_PATH = "scripts/agent_os_notion_lessons_write/qa_readiness.py"
HISTORY = HistoricalCase(
    "scoped-api-read-4192", "qa-readiness", "scoped-api-read",
    REPO_URL + "/pull/4192", REPO_URL + "/issues/3417", HIST_HEAD,
    HIST_PATH, "main", REPO_URL + "/pull/4192#discussion_r4778904970",
    f"{REPO_URL}/blob/{HIST_HEAD}/{HIST_PATH}#L82-L86",
    f"{REPO_URL}/blob/{HIST_HEAD}/tests/agent_os_notion_lessons_write/test_qa_readiness.py#L94-L122",
    "2026-12-03T04:25:28Z", "independently-replayed", "current",
    # Real issue/review/test refs, but no verified lesson revision about this
    # particular failure. Never map the unrelated pagination lesson to it.
)


def fixture_row(*, lesson=LESSON, revision=REV, ref=REF, cases=(), surface=True,
                guidance="Compare both encodings and reject divergent values."):
    def text(kind, value):
        return {"type": kind, kind: [{"plain_text": value}]}
    def select(value):
        return {"type": "select", "select": {"name": value}}
    row = {
        "object": "page", "id": f"fixture-{lesson}", "last_edited_time": revision,
        "url": "https://www.notion.so/private-fixture-do-not-copy",
        "properties": {
            "Lesson ID": text("rich_text", lesson),
            "Lesson Learned": text("title", "Notion testing readback dual representation"),
            "Status": select("Applied"),
            "Surface Before Work?": {"type": "checkbox", "checkbox": surface},
            "Area": select("Testing"),
            "Applies To": {"type": "multi_select", "multi_select": [{"name": "Notion"}]},
            "Learning Type": select("Testing lesson"),
            "Source Link": {"type": "url", "url": ref},
            "Guardrail": text("rich_text", "Reject divergent values."),
            "What To Do Next Time": text("rich_text", guidance),
        },
    }
    if cases:
        row["properties"]["Supporting Cases"] = {
            "type": "rich_text", "rich_text": [{"type": "text", "text": {"content": "; ".join(cases)}}]}
    return row


def reader(*rows, incomplete=False):
    def execute(query):
        return {"results": list(rows), "has_more": incomplete,
                "next_cursor": "repeated-cursor" if incomplete else None}
    return execute


def request(path=PATH, keywords=("Notion testing readback dual representation",)):
    return CodingKnowledgeRequest(task_reference="PR review offline replay",
                                  ecosystem_hints=("python",), target_path_hints=(path,),
                                  capability_keywords=keywords,
                                  specialized_knowledge_required=True)


def real_fixture(work):
    receipt = json.loads((work / "receipt.json").read_text())
    lock = json.loads(LOCK.read_text())
    target = lock["target"]
    expected = {key: target[key] for key in ("repository", "pr", "base", "head")}
    expected.update(repo_id=target["repository_id"], scope=lock["scope"])
    if (target["head"] != PR_HEAD or lock["scope"] != [PATH]
            or any(type(receipt.get(key)) is not type(value) or receipt[key] != value
                   for key, value in expected.items())):
        raise Refusal("fixture-identity-mismatch")
    snapshot, scope = read_fixture(work, receipt)
    binding = Binding(snapshot.subject, PATH, BLOB, "_text", "function_definition",
                      (60, 77), ANCHOR, LESSON, REV, REF,
                      "dual-representation", "synthetic-replay")
    return snapshot, scope, binding


def run(work):
    snapshot, scope, binding = real_fixture(work)
    # Frozen before/after identity from independently repeated connector read.
    current = json.loads((work / "recheck.json").read_text())
    exact = replace(snapshot.subject, base=current["base"], head=current["head"],
                    repository=current["repository"], repository_id=current["repository_id"],
                    pr=current["pr"])
    obs = observe(snapshot.subject, snapshot, exact, scope)
    comparison = compare(request(), reader(fixture_row(cases=("Notion testing readback dual representation",))), obs)
    data, advisories = packet(obs, comparison, (binding,), history=(HISTORY,),
                              cutoff="2026-12-03T19:27:44Z", family="notion-writer")
    data["catalog_evidence"] = "synthetic-notion-row; no live lesson ID or revision claimed"
    drafts = render(advisories, obs, exact, bindings=(binding,))
    return data, drafts


if __name__ == "__main__":
    data, drafts = run(Path(sys.argv[1]))
    print(json.dumps({"agent_packet": data, "comment_drafts": drafts}, indent=2))
