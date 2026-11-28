"""Differential structural evidence on benign controls and pinned files. No source execution."""
from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import importlib.metadata
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
CAP = 120_000
REPO = "Blummer92/agent-os"

TARGETS = {
    "text-guard": "if not $LABEL.strip():\n    return '(blank)'",
    "normalize-label": "normalize_label($LABEL)",
    "preview-label": "preview_label($LABEL)",
    "default-caption": "return '(unavailable)'",
    "validation": "if $OLD != $REQUESTED:\n    return '(different report)'",
    "queued": "mark_display('queued')",
    "done": "mark_display('done')",
    "format-count": "format_count($VALUE)",
    "handler-value-error": {"selector": "except_clause", "context": "try:\n    pass\nexcept ValueError:\n    $BODY"},
    "handler-exception": {"selector": "except_clause", "context": "try:\n    pass\nexcept Exception:\n    $BODY"},
    "selection-call": "_match_candidate($$$ARGS)",
}
CONTROL = {
    "conditionally-reversed": (
        "def render(label):\n    label = normalize_label(label)\n    return preview_label(label)\n",
        "def render(label, ready):\n    if ready:\n        return preview_label(label)\n    return normalize_label(label)\n",
        "Textual order changes, but paths differ. Do not equate reordering with a behavior proof.",
    ),
    "equivalent-guard-refactor": (
        "def render(label):\n    if not label.strip():\n        return '(blank)'\n    return label\n",
        "def render(label):\n    return label if label.strip() else '(blank)'\n",
        "Lost exact pattern does not mean guard behavior disappeared.",
    ),
    "fallback-added": (
        "def render(value):\n    return format_count(value)\n",
        "def render(value):\n    try:\n        return format_count(value)\n    except ValueError:\n        return '(unavailable)'\n",
        "Added handler and default caption are facts; whether that fallback is appropriate requires policy/context.",
    ),
    "display-transition-label": (
        "def show():\n    mark_display('queued')\n", 
        "def show():\n    mark_display('done')\n",
        "Changed state label does not prove a valid state-machine transition.",
    ),
    "exception-broadened": (
        "def render(value):\n    try:\n        return format_count(value)\n    except ValueError:\n        return '(unavailable)'\n",
        "def render(value):\n    try:\n        return format_count(value)\n    except Exception:\n        return '(unavailable)'\n",
        "Caught names differ structurally; actual class binding and effects still need context.",
    ),
    "revision-comparison-withdrawn": (
        "def report(old, requested):\n    if old != requested:\n        return '(different report)'\n    return 'report'\n",
        "def report(old, requested):\n    return 'report'\n",
        "Exact comparison removed in this source pair; proves neither execution nor global absence of checking.",
    ),
}


def sha1_blob(d):
    return hashlib.sha1(f"blob {len(d)}\0".encode() + d).hexdigest()


def sha256(d):
    return hashlib.sha256(d).hexdigest()


def check(src, expected_blob):
    if len(src)>CAP or b"\0" in src:
        raise ValueError("size-or-binary")
    if sha1_blob(src)!=expected_blob:
        raise ValueError("pin-mismatch")
    return src.decode("utf-8")


def document(source, node):
    return {"line_start":node.lineno, "line_end":node.end_lineno,
            "line_sha256":sha256("\n".join(source.splitlines()[node.lineno-1:node.end_lineno]).encode())}


def native(source):
    from ast_grep_py import SgRoot
    root = SgRoot(source, "python").root()
    if root.find(kind="ERROR") is not None:
        raise ValueError("invalid-parse")
    ast.parse(source) # Independent Python validity gate, not the finding engine.
    rows=[]
    for key, pattern in TARGETS.items():
        for node in root.find_all(pattern=pattern):
            r = node.range()
            start=r.start.line+1
            end=max(start, r.end.line+int(r.end.column!=0))
            if not 1 <= start <= end <= len(source.splitlines()):
                raise ValueError("out-of-range-native-finding")
            span="\n".join(source.splitlines()[start-1:end])
            rows.append({"rule":key,"line_start":start,"line_end":end,
                         "line_sha256":sha256(span.encode())})
    return rows


def reference(source):
    found=[]
    tree=ast.parse(source)
    for n in ast.walk(tree):
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name):
            key = {"normalize_label":"normalize-label","preview_label":"preview-label","format_count":"format-count",
                   "_match_candidate":"selection-call"}.get(n.func.id)
            if n.func.id=="mark_display" and len(n.args)==1 and isinstance(n.args[0],ast.Constant):
                key = n.args[0].value if n.args[0].value in {"queued","done"} else None
            if key: found.append({"rule":key,**document(source,n)})
        if isinstance(n,ast.ExceptHandler) and isinstance(n.type,ast.Name):
            key = {"ValueError":"handler-value-error","Exception":"handler-exception"}.get(n.type.id)
            if key: found.append({"rule":key,**document(source,n)})
        if isinstance(n,ast.Return) and isinstance(n.value,ast.Constant) and n.value.value=="(unavailable)":
            found.append({"rule":"default-caption",**document(source,n)})
        if isinstance(n,ast.If) and len(n.body)==1 and isinstance(n.body[0],ast.Return):
            v=n.body[0].value
            if not isinstance(v,ast.Constant): continue
            key = None
            if (v.value=="(blank)" and isinstance(n.test,ast.UnaryOp) and isinstance(n.test.op,ast.Not) and
                isinstance(n.test.operand,ast.Call) and isinstance(n.test.operand.func,ast.Attribute) and
                n.test.operand.func.attr=="strip"): key="text-guard"
            if (v.value=="(different report)" and isinstance(n.test,ast.Compare) and
                len(n.test.ops)==1 and isinstance(n.test.ops[0],ast.NotEq)): key="validation"
            if key: found.append({"rule":key,**document(source,n)})
    return found


def side(source, fn):
    return sorted(fn(source),key=lambda q:(q["rule"],q["line_start"],q["line_end"]))


def local_read(repo, pin, role):
    commit=pin[role]
    path=pin["path"]
    p=PurePosixPath(path)
    if not re.fullmatch("[a-f0-9]{40}",commit) or p.is_absolute() or ":" in path or ".." in p.parts:
        raise ValueError("invalid-pin")
    if repo:
        import os
        env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_NO_REPLACE_OBJECTS="1",GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",
                   GIT_NO_LAZY_FETCH="1",GIT_TERMINAL_PROMPT="0")
        obj = f"{commit}:{path}"
        def read(joy):
            return subprocess.check_output(["git","-C",str(repo),"cat-file",joy,obj],env=env,timeout=8)
        n=int(read("-s"))
        if not 0 <= n <= CAP: raise ValueError("size-cap")
        raw=read("blob")
        if len(raw)!=n: raise ValueError("size-change")
    elif pin["id"]=="4114-bridge":
        raw=(HERE/".captures"/f"4114-bridge-{role}.py").read_bytes()
    else:
        short=Path(path).name
        pr=pin["id"].split("-")[0]
        prev=HERE.parents[1]/"ckr-pr-aware"/"holdout"/".source"
        raw=(prev/f"{pr}-{role}-{short}").read_bytes()
    return check(raw,pin["blobs"][role])


def analyze(backend, repo=None):
    fn=native if backend=="ast-grep" else reference
    controls=[{"id":name,"note":why,
               "base":side(before,fn),"head":side(after,fn),
               "base_blob":sha1_blob(before.encode()),"head_blob":sha1_blob(after.encode()),
               "semantic_applicability":"unverified"}
              for name,(before,after,why) in CONTROL.items()]
    prs=[]
    for pin in json.loads((HERE/"extra-pins.json").read_text()):
        left,right=(local_read(repo,pin,s) for s in ("base","head"))
        delta=list(difflib.unified_diff(left.splitlines(),right.splitlines(),n=0,lineterm=""))
        hunks=[ln for ln in delta if ln.startswith("@@")]
        # Independent, anchored syntactic witness for changed shared reason name; not a call graph.
        reason="_NOTION_EXECUTOR_REASON"
        witnesses={tag:[{"line":i,"line_sha256":sha256(line.encode())} for i,line in enumerate(text.splitlines(),1)
                       if reason in line] for tag,text in [("base",left),("head",right)]}
        prs.append({**pin,"hunk_ranges":hunks,"base_findings":side(left,fn),"head_findings":side(right,fn),
                    "witnesses_reason_identifier_text":witnesses,"semantic_applicability":"unverified"})
    return {"backend":backend,"controls":controls,"observed_prs":prs,
            "selection_scored":False,"cross_file_inference_performed":False}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--backend",choices=["reference","ast-grep"],required=True)
    p.add_argument("--git-repo",type=Path)
    a=p.parse_args()
    if a.backend=="ast-grep":
        try:
            if importlib.metadata.version("ast-grep-py")!="0.51.3":
                raise ValueError("unsupported-version")
        except (importlib.metadata.PackageNotFoundError,ValueError):
            print(json.dumps({"backend":"ast-grep","status":"blocked","reason":"pinned-native-package-unavailable",
                              "native_engine_invocations":0,"measured_applicability":None}))
            return 2
    print(json.dumps(analyze(a.backend,a.git_repo),indent=2,sort_keys=True))
    return 0

if __name__=="__main__":
    sys.exit(main())
