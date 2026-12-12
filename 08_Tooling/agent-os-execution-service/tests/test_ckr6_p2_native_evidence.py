from base64 import b64encode
from hashlib import sha1
from types import SimpleNamespace
from importlib import metadata

import pytest

from agent_memory_context_manager.coding_knowledge_selection import _parse_definition_case
from agent_os_execution_service import ckr6_card_evidence as evidence
from scripts import agent_os_ast_grep_advisory as advisory

PATH = "pkg/bridge.py"
HEAD, BASE = "a" * 40, "b" * 40
CODE = b"def refresh():\n    return 2\n"
BLOB = sha1(b"blob " + str(len(CODE)).encode() + b"\0" + CODE, usedforsecurity=False).hexdigest()
PATCH = "@@ -1,2 +1,2 @@\n def refresh():\n-    return 1\n+    return 2\n"


def read_evidence(*, files=None, changed=None, truncated=False):
    file = {"filename": PATH, "status": "modified", "sha": BLOB, "patch": PATCH}
    entries = [file] if files is None else files
    def contents(route, query):
        assert route.endswith("/contents/pkg/bridge.py") and query == {"ref": HEAD}
        return dict(type="file", path=PATH, sha=BLOB, encoding="base64",
                    content=b64encode(CODE).decode(), **(changed or {}))
    calls = []
    def compare(base, head):
        assert (base, head) == (BASE, HEAD)
        return {"files": entries, "truncated": truncated}
    github = SimpleNamespace(
        read_base_comparison=compare,
        read_json=lambda route, query: (calls.append((route, query)), contents(route, query))[1],
    )
    case = _parse_definition_case(f"definition:{PATH}:function_definition:refresh:1:2:{BLOB}")
    response = evidence._changed_definitions(
        github, "Blummer92/agent-os", {"head": HEAD}, BASE, {case[0]: {case[-1]}}
    )
    return response, calls


def _require_pinned_native_engine():
    """Do not mistake an optional missing native runner for a source defect."""
    try:
        from ast_grep_py import SgRoot  # noqa: F401
        installed = metadata.version(advisory.ENGINE_PACKAGE)
    except ImportError:
        pytest.skip("optional pinned AST-GREP engine is not installed in this suite")
    if installed != advisory.ENGINE_VERSION:
        pytest.skip("installed AST-GREP version is not the pinned evidence engine")


def test_pinned_native_engine_matches_same_case_and_blob_as_currency():
    _require_pinned_native_engine()
    (findings, lines), calls = read_evidence()
    assert len(calls) == len(findings) == 1
    finding = findings[0]
    assert (finding.source_path, finding.name, finding.blob_sha1) == (PATH, "refresh", BLOB)
    assert lines == {PATH: frozenset({2})}
    assert finding.line_start <= 2 <= finding.line_end


def test_truncated_compare_does_not_offer_partial_anchors():
    assert read_evidence(truncated=True) == (((), {}), [])


def test_missing_optional_native_engine_keeps_public_scope_available(monkeypatch):
    def missing(_):
        raise metadata.PackageNotFoundError
    monkeypatch.setattr(metadata, "version", missing)
    assert read_evidence() == (((), {}), [])


def test_bounded_bad_native_file_returns_no_findings(monkeypatch):
    def unsupported(*args, **kwargs):
        raise RuntimeError("private fixture source")
    monkeypatch.setattr(advisory, "inspect_python", unsupported)
    assert read_evidence()[0] == ((), {})


@pytest.mark.parametrize("patch", [
    "@@ -1 +1,0 @@\n-before\n", "@@ invalid @@\n+bad\n",
    "@@ -1,2 +1,2 @@\n\n-old\n+new\n", "x" * 200_001,
])
def test_unsupported_patch_has_no_anchor(patch):
    assert evidence._added_lines(patch) == frozenset()


def test_saturated_github_comparison_has_no_proof_of_completeness():
    _require_pinned_native_engine()
    target = {"filename": PATH, "status": "modified", "sha": BLOB, "patch": PATCH}
    other = [{"filename": f"other/x{i}.py", "status": "modified"} for i in range(299)]
    assert read_evidence(files=other + [target]) == (((), {}), [])
    (findings, _), calls = read_evidence(files=other[:-1] + [target])
    assert len(findings) == len(calls) == 1
