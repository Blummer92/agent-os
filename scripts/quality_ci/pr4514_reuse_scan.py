"""Advisory behavior-reuse candidates for PR4514, from original read-only code.

Pairs are *leads*, not verified redundancy or permission to delete behavior.
Reports only nontrivial identical ASTs or substantially overlapping behavior
across different functions.  Avoids scanning private data or running models.
"""
from __future__ import annotations
import ast
from collections import defaultdict
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(sys.argv[1]).resolve()
OUTPUT = Path(sys.argv[2]).resolve()
SHA = sys.argv[3]
FILES = [
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/coding_worker_lesson_session.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/coding_worker_claude_scheduler_host.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/lesson_review.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/installed_assignment.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning_acceptance.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/lesson_activation_barrier.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/lesson_reader_composition.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/continuation.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/journal.py",
    "08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/claude_code_executor_adapter.py",
    "scripts/agent_os_notion_lessons_write/activation_witness.py",
    "scripts/agent_os_notion_lessons_write/publication_ports.py",
]
STOP = {"self", "cls", "True", "False", "None", "str", "int", "bool",
        "list", "dict", "tuple", "Mapping", "Any", "value", "result",
        "data", "None", "return", "raise", "assert", "if", "else"}
rows = []
for rel in FILES:
    path = ROOT / rel
    if not path.is_file():
        raise SystemExit("missing exact source: " + rel)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    for node in tree.body:
        candidates = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            candidates = [(node.name, node)]
        elif isinstance(node, ast.ClassDef):
            candidates = [(node.name + "." + n.name, n) for n in node.body
                          if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for name, method in candidates:
            if len(method.body) < 4:
                continue
            # Ignore docstring and location; normalize argument identifiers
            # only for candidate similarity, never as semantic equivalence.
            body = method.body
            if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                body = body[1:]
            if len(body) < 4:
                continue
            shape = ast.dump(ast.Module(body=body, type_ignores=[]), include_attributes=False)
            tokens = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", shape)) - STOP
            if len(tokens) < 11:
                continue
            rows.append({"path": rel, "function": name, "line": method.lineno,
                         "shape": hashlib.sha256(shape.encode()).hexdigest(),
                         "tokens": tokens, "nodes": sum(1 for n in ast.walk(method)),
                         "nameparts": set(re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\\1 \\2", name.lower())))})
candidates = []
for i, a in enumerate(rows):
    for b in rows[i+1:]:
        if a["path"] == b["path"] and a["function"] == b["function"]:
            continue
        exact = a["shape"] == b["shape"]
        overlap = len(a["tokens"] & b["tokens"])
        union = len(a["tokens"] | b["tokens"])
        similarity = overlap / union if union else 0.0
        size = min(a["nodes"], b["nodes"]) / max(a["nodes"], b["nodes"])
        if not exact and not (overlap >= 15 and similarity >= 0.80 and size >= 0.65):
            continue
        candidates.append({
            "a": {"path": a["path"], "function": a["function"], "line": a["line"]},
            "b": {"path": b["path"], "function": b["function"], "line": b["line"]},
            "exact_ast": exact, "token_similarity": round(similarity, 4),
            "node_ratio": round(size, 4),
            "classification": "candidate-only; verify invariants, callers, ownership, error semantics before reuse",
        })
candidates.sort(key=lambda x: (not x["exact_ast"], -x["token_similarity"], -x["node_ratio"]))
report = {"target_sha": SHA, "scan_file_count": len(FILES),
          "function_count": len(rows), "candidate_count": len(candidates),
          "candidates": candidates[:150],
          "truncated": len(candidates) > 150,
          "disclaimer": "Static similarity does not prove equivalent behavior or justify deleting functions."}
OUTPUT.mkdir(parents=True, exist_ok=True)
(OUTPUT / "reuse-candidates.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
md = ["# PR4514 behavior reuse candidates", "",
      "Target: `" + SHA + "`", "",
      "Static analysis only. Candidates are not confirmed duplication. Do not merge or delete code based on these results.", "",
      "Functions considered: " + str(len(rows)) + "; candidates: " + str(len(candidates)), ""]
for item in candidates[:50]:
    md += ["- **" + ("AST-identical" if item["exact_ast"] else "Similar") +
           "** (" + str(item["token_similarity"]) + " tokens): `" +
           item["a"]["path"] + ":" + str(item["a"]["line"]) + " " +
           item["a"]["function"] + "` / `" + item["b"]["path"] + ":" +
           str(item["b"]["line"]) + " " + item["b"]["function"] + "`."]
(OUTPUT / "reuse-candidates.md").write_text("\n".join(md) + "\n", encoding="utf-8")
print(json.dumps({k: v for k, v in report.items() if k != "candidates"}, sort_keys=True))
