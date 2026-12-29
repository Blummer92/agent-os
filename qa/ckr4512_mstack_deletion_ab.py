#!/usr/bin/env python3
"""MStack controlled source-deletion A/B variants; never edits authoritative PR."""
from __future__ import annotations
import argparse
import ast
import difflib
import json
import re
from pathlib import Path

ROOT = Path("08_Tooling/agent-memory-context-manager")
MODULE = ROOT / "src/agent_memory_context_manager"
TESTS = {
    "shadow": ["tests/test_lesson_preflight.py", "tests/test_decision_preflight.py", "tests/test_coding_knowledge_selection.py"],
    "validators": ["tests/test_lesson_enrichment.py", "tests/test_lesson_preflight.py", "tests/test_decision_preflight.py", "tests/test_coding_failure_learning.py", "tests/test_ci_review_learning.py"],
    "serializers": ["tests/test_lesson_preflight.py", "tests/test_decision_preflight.py", "tests/test_coding_failure_learning.py"],
    "packet": ["tests/test_packet_validation.py", "tests/test_handoff_packet.py"],
}
def swap(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise ValueError(f"{label}: expected one anchor, got {count}: {old[:75]}")
    return text.replace(old, new, 1)

def edit(base, name, fn):
    f = base / name
    original = f.read_text()
    changed = fn(original)
    if original == changed:
        raise ValueError(f"no-op edit: {name}")
    ast.parse(changed, filename=str(name))
    f.write_text(changed)

def shadow(base):
    files = [MODULE / "lesson_applicability.py", Path("scripts/agent_os_ckr_shadow_evidence.py")]
    for f in files:
        (base / f).unlink()
    return files

def validators(base):
    helper = MODULE / "_preflight_validation.py"
    def shared(text):
        text = swap(text, "def _items(value: object, name: str) -> None:",
                    "def _items(value: object, name: str, *, max_chars: int = 512) -> None:", str(helper))
        return swap(text, "        _text(item, name)\n", "        _text(item, name, max_chars=max_chars)\n", str(helper))
    edit(base, helper, shared)
    target = MODULE / "lesson_enrichment.py"
    old = '''def _text(value: object, name: str) -> None:
    if type(value) is not str:
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be non-empty")
    if len(value) > MAX_TEXT:
        raise ValueError(f"{name} is oversized")


def _refs(value: object, name: str) -> None:
    if type(value) is not tuple:
        raise TypeError(f"{name} must be a tuple")
    if len(value) > MAX_REFS:
        raise ValueError(f"{name} is oversized")
    for item in value:
        _text(item, name)
'''
    new = '''def _text(value: object, name: str) -> None:
    _shared_text(value, name, max_chars=MAX_TEXT)


def _refs(value: object, name: str) -> None:
    _shared_items(value, name, max_chars=MAX_TEXT)
'''
    def transform(s):
        s = swap(s, "from .learning_reference_union import bounded_reference_union\n",
                 "from .learning_reference_union import bounded_reference_union\nfrom ._preflight_validation import _text as _shared_text, _items as _shared_items\n", str(target))
        return swap(s, old, new, str(target))
    edit(base, target, transform)
    return [helper, target]

def serializers(base):
    shared = MODULE / "_preflight_validation.py"
    fn = '''

def _public_result_dict(value: object) -> dict[str, object]:
    """Experimental projection; future fields may require explicit exclusion."""
    from enum import Enum
    result = {}
    for key in value.__dataclass_fields__:
        if key in ("selection", "retrieval_diagnostics"):
            continue
        v = getattr(value, key)
        if isinstance(v, Enum):
            v = v.value
        elif type(v) is tuple:
            v = [dict(item) for item in v] if key == "rejected_candidate_provenance" else list(v)
        result[key] = v
    return result
'''
    edit(base, shared, lambda old: old + fn)
    changed = [shared]
    for name in ("lesson_preflight.py", "decision_preflight.py"):
        f = MODULE / name
        def simplify(s):
            s = swap(s, "from ._preflight_validation import _items, _text\n",
                     "from ._preflight_validation import _items, _text, _public_result_dict\n", str(f))
            pattern = r"    def to_dict\(self\) -> dict\[str, Any\]:\n        return \{\n(?:            .*\n)*?        \}\n"
            match = re.search(pattern, s)
            if match is None or "retrieval_escalation" not in match.group(0):
                raise ValueError(f"serializer anchor missing: {name}")
            return s[:match.start()] + "    def to_dict(self) -> dict[str, Any]:\n        return _public_result_dict(self)\n" + s[match.end():]
        edit(base, f, simplify)
        changed.append(f)
    return changed

def packet(base):
    f = MODULE / "packet_validation.py"
    helper = '''def _append_missing_fields(
    values: Mapping[str, Any],
    required_fields: tuple[str, ...] | Mapping[str, Any],
    errors: list[str],
    *,
    prefix: str,
    suffix: str,
) -> None:
    """Append missing-field errors in the original required-field order."""
    for field in required_fields:
        if field not in values:
            errors.append(f"{prefix}{field}{suffix}")


'''
    def simplify(s):
        s = swap(s, helper, "", str(f))
        s = swap(s, '''    _append_missing_fields(
        packet, REQUIRED_PACKET_FIELDS, errors,
        prefix="missing required field: ", suffix="",
    )
''', '''    errors.extend(
        f"missing required field: {field}"
        for field in REQUIRED_PACKET_FIELDS if field not in packet
    )
''', str(f))
        return swap(s, '''    _append_missing_fields(
        compute_limits, DEFAULT_COMPUTE_LIMITS, errors,
        prefix="compute_limits.", suffix=" is missing",
    )
''', '''    errors.extend(
        f"compute_limits.{field} is missing"
        for field in DEFAULT_COMPUTE_LIMITS if field not in compute_limits
    )
''', str(f))
    edit(base, f, simplify)
    return [f]

CASES = {"shadow":shadow, "validators":validators, "serializers":serializers, "packet":packet}
def main():
    a = argparse.ArgumentParser()
    a.add_argument("--case", choices=CASES, required=True)
    a.add_argument("--source", type=Path, required=True)
    a.add_argument("--candidate", type=Path, required=True)
    a.add_argument("--out", type=Path, required=True)
    args = a.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    paths = CASES[args.case](args.candidate)
    diff, stats = [], []
    for path in paths:
        before = (args.source/path).read_text()
        after = (args.candidate/path).read_text() if (args.candidate/path).exists() else ""
        diff += list(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                         fromfile="original/"+str(path), tofile="candidate/"+str(path)))
        useful = lambda v: sum(bool(line.strip()) and not line.lstrip().startswith("#") for line in v.splitlines())
        stats.append(dict(path=str(path), before=len(before.splitlines()), after=len(after.splitlines()),
                          noncomment_removed=useful(before)-useful(after)))
    (args.out/"candidate.diff").write_text("".join(diff))
    (args.out/"selected-tests.txt").write_text("\n".join(TESTS[args.case])+"\n")
    (args.out/"plan.json").write_text(json.dumps(dict(
        case=args.case, baseline_sha="992e15468283994a5b93f0b137ab4a5adf5cfc53",
        selected_tests=TESTS[args.case], changes=stats, independent_branches=False,
        scope="isolated disposable GitHub runner source; PR #4512 never modified",
        criterion="exact baseline and candidate results, expected negative controls, no contract regression"
    ), indent=2)+"\n")
    print(json.dumps(stats, indent=2))
if __name__ == "__main__":
    main()
