"""Contract tests; the opt-in test uses the pinned native Linux wheel."""

import ast
import importlib.util
import json
import os
import re
import subprocess
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "agent_os_ast_grep_advisory.py"
)
SPEC = importlib.util.spec_from_file_location("agent_os_ast_grep_advisory", SCRIPT)
pilot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pilot)

REL = "scripts/agent_os_issue_acceptance/sample.py"
SOURCE = 'raise RuntimeError("never execute me")\n\nif True:\n    @decorator\n    async def one():\n        def fé(): return "é😀"\n        return fé()\n\nclass Three: pass\n'


def git(root, *args):
    return (
        subprocess.check_output(
            ["git", "-C", str(root), *args],
            stdin=subprocess.DEVNULL,
            env={
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_AUTHOR_DATE": "2026-11-29T00:00:00Z",
                "GIT_COMMITTER_DATE": "2026-11-29T00:00:00Z",
                "LC_ALL": "C",
            },
            timeout=10,
        )
        .decode()
        .strip()
    )


def commit(root):
    git(root, "add", "--", ".")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "fixture",
    )
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "--initial-branch=main")
    git(tmp_path, "config", "core.autocrlf", "false")
    target = tmp_path / REL
    target.parent.mkdir(parents=True)
    target.write_text(SOURCE, encoding="utf-8")
    return tmp_path, commit(tmp_path)


def oracle(source):
    """Independent test-only parser. Python AST columns are UTF-8 bytes."""
    result = []
    lines = source.split("\n")
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        s, e = n.lineno, n.end_lineno
        first = len(lines[s - 1].encode()[: n.col_offset].decode())
        last = len(lines[e - 1].encode()[: n.end_col_offset].decode())
        k = "class_definition" if isinstance(n, ast.ClassDef) else "function_definition"
        result.append((s, first, e, last, k))
    return sorted(result)


def as_spans(report):
    return [
        (f["line_start"], f["column_start"], f["line_end"], f["column_end"], f["kind"])
        for f in report["findings"]
    ]


def node(span, body, start_index=0, end_index=0):
    s, c, e, d, k = span
    ident = re.search(r"(?:def|class) ([^ (:]*)", body)
    field = (
        None
        if ident is None
        else SimpleNamespace(
            text=lambda: ident[1],
            range=lambda: SimpleNamespace(
                start=SimpleNamespace(index=start_index + ident.start(1)),
                end=SimpleNamespace(index=start_index + ident.end(1)),
            ),
        )
    )
    return SimpleNamespace(
        field=lambda key: field if key == "name" else None,
        kind=lambda: k,
        text=lambda: body,
        range=lambda: SimpleNamespace(
            start=SimpleNamespace(line=s - 1, column=c, index=start_index),
            end=SimpleNamespace(line=e - 1, column=d, index=end_index),
        ),
    )


def fake_nodes(source):
    lines = source.splitlines(keepends=True)
    offsets = [sum(map(len, lines[:i])) for i in range(len(lines))]
    return [
        node(
            row,
            source[offsets[s - 1] + c : offsets[e - 1] + d],
            offsets[s - 1] + c,
            offsets[e - 1] + d,
        )
        for row in oracle(source)
        for s, c, e, d, _ in [row]
    ]


def _function_shape(source, span):
    """(is_generic, is_annotated) for a function span, via stdlib ast."""
    lines = source.split("\n")
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        s, e = n.lineno, n.end_lineno
        first = len(lines[s - 1].encode()[: n.col_offset].decode())
        last = len(lines[e - 1].encode()[: n.end_col_offset].decode())
        if (s, first, e, last, "function_definition") == span:
            return (bool(getattr(n, "type_params", ())), n.returns is not None)
    return None


# Pinned patterns for sync-function-pattern, mirroring the advisory module.
_PINNED_PATTERNS = (
    "def $NAME($$$ARGS):\n    $$$BODY",
    "def $NAME($$$ARGS) -> $RET:\n    $$$BODY",
    "def $NAME[$$$TPARAMS]($$$ARGS):\n    $$$BODY",
    "def $NAME[$$$TPARAMS]($$$ARGS) -> $RET:\n    $$$BODY",
)


class FakeRoot:
    def __init__(self, source, lang):
        assert lang == "python"
        self.source = source
        self.nodes = fake_nodes(source)

    def root(self):
        return self

    def find(self, *, kind):
        assert kind == "ERROR"

    def find_all(self, *, kind=None, pattern=None):
        if pattern is not None:
            assert pattern in _PINNED_PATTERNS
            generic = "[$$$TPARAMS]" in pattern
            annotated = "-> $RET" in pattern
            return [
                n
                for span, n in zip(oracle(self.source), self.nodes)
                if _function_shape(self.source, span) == (generic, annotated)
            ]
        return [n for n in reversed(self.nodes) if n.kind() == kind]


@pytest.mark.parametrize(
    "path",
    [
        "../secret.py",
        "/tmp/a.py",
        "docs/test.py",
        "scripts/other.py",
        "scripts/agent_os_issue_acceptance/../../secret.py",
        "scripts/agent_os_issue_acceptance/sample.yaml",
        "scripts/agent_os_issue_acceptance\\evil.py",
        "scripts/agent_os_issue_acceptance/a\nb.py",
        "scripts/agent_os_issue_acceptance//a.py",
    ],
)
def test_path_scope(path):
    with pytest.raises(pilot.PilotBlocked):
        pilot.safe_path(path)


@pytest.mark.parametrize(
    "rev,reason", [("HEAD", "invalid-revision"), ("a" * 40, "git-read-failed")]
)
def test_requires_exact_available_commit(repo, rev, reason):
    with pytest.raises(pilot.PilotBlocked, match=reason):
        pilot.git_identity(repo[0], rev)


@pytest.mark.parametrize("paths", [[], [REL, REL], [str(n) for n in range(11)]])
def test_inventory_limits(paths, repo):
    with pytest.raises(pilot.PilotBlocked, match="invalid-path-inventory"):
        pilot.run(*repo, paths)


def test_exact_commit_ignores_dirty_source_and_git_env(repo, monkeypatch):
    root, rev = repo
    blob = git(root, "rev-parse", f"{rev}:{REL}")
    (root / REL).write_text("not committed", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    assert pilot.committed_source(root, rev, REL) == (SOURCE, blob)
    with pytest.raises(pilot.PilotBlocked, match="repository-root-mismatch"):
        pilot.git_identity(root / "scripts", rev)


@pytest.mark.parametrize(
    "payload,reason",
    [
        (b"", "source-size-limit"),
        (b"x" * (128 * 1024 + 1), "source-size-limit"),
        (b"\xff", "non-utf8-source"),
        (b"\xef\xbb\xbfpass", "unsupported-source-text"),
        (b"\x00", "unsupported-source-text"),
    ],
)
def test_invalid_source_blob(repo, payload, reason):
    root, _ = repo
    (root / REL).write_bytes(payload)
    with pytest.raises(pilot.PilotBlocked, match=reason):
        pilot.committed_source(root, commit(root), REL)


def test_symlink_and_missing_source(repo):
    root, _ = repo
    source = root / REL
    source.unlink()
    source.symlink_to("/nonexistent")
    rev = commit(root)
    with pytest.raises(pilot.PilotBlocked, match="unsupported-source-mode"):
        pilot.committed_source(root, rev, REL)
    with pytest.raises(pilot.PilotBlocked, match="missing-source"):
        pilot.committed_source(root, rev, REL.replace("sample", "absent"))


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("columns", "invalid-native-range"),
        ("zero", "invalid-native-range"),
        ("wrong-kind", "invalid-native-range"),
        ("text", "native-span-mismatch"),
        ("index", "native-span-mismatch"),
        ("duplicate", "native-span-mismatch"),
        ("limit", "finding-limit"),
        ("error", "native-parse-error"),
    ],
)
def test_refuses_incomplete_or_unbound_native_output(mutation, reason):
    class Invalid(FakeRoot):
        def find(self, *, kind):
            return object() if mutation == "error" else super().find(kind=kind)

        def find_all(self, *, kind):
            rows = super().find_all(kind=kind)
            if kind != "function_definition":
                return rows
            if mutation == "duplicate":
                return rows + rows
            if mutation == "limit":
                return rows * 101
            if mutation == "columns":
                return [node((5, 400, 5, 401, kind), "?")]
            if mutation == "zero":
                return [node((5, 4, 5, 4, kind), "")]
            if mutation == "wrong-kind":
                return [node((5, 4, 5, 8, "class_definition"), "async")]
            start = SOURCE.index("async")
            if mutation == "index":
                return [node((5, 4, 5, 9, kind), "async", start + 1, start + 6)]
            return [node((5, 4, 5, 9, kind), "forged", start, start + 5)]

    with pytest.raises(pilot.PilotBlocked, match=reason):
        pilot.inspect_python(SOURCE, path=REL, blob="a" * 40, root_factory=Invalid)


def test_offline_shape_and_span_determinism(repo):
    root, rev = repo
    fake = SimpleNamespace(SgRoot=FakeRoot)
    with (
        patch.object(pilot, "version", return_value="0.51.3"),
        patch.dict("sys.modules", ast_grep_py=fake),
    ):
        report = pilot.run(root, rev, [REL])
        assert report == pilot.run(root, rev, [REL])
    assert report["head_sha"] == rev
    assert report["tree_sha"] == git(root, "rev-parse", f"{rev}^{{tree}}")
    assert report["advisory_only"] is True
    assert report["merge_authority"] is report["ckr_integration"] is False
    (item,) = report["files"]
    assert item["git_blob_sha1"] == git(root, "rev-parse", f"{rev}:{REL}")
    assert item["source_sha256"] == sha256(SOURCE.encode()).hexdigest()
    assert as_spans(item) == oracle(SOURCE)
    assert "never execute me" not in json.dumps(report)


def test_delivers_no_report_on_repository_write_and_wrong_engine(repo, capsys):
    root, rev = repo
    before = git(root, "status", "--porcelain")
    with patch.object(pilot, "version", return_value="0.0.1"):
        assert (
            pilot.main(["--repo-root", str(root), "--revision", rev, "--path", REL])
            == 2
        )
    out, err = capsys.readouterr()
    assert not err and json.loads(out)["reason_code"] == "engine-version-mismatch"
    assert git(root, "status", "--porcelain") == before


def test_opt_in_real_pinned_engine(repo):
    if os.environ.get("AGENT_OS_RUN_NATIVE_AST_GREP") != "1":
        pytest.skip("explicit pinned native verification not requested")
    root, rev = repo
    result = subprocess.run(
        [
            os.sys.executable,
            "-P",
            "-B",
            "-m",
            "scripts.agent_os_ast_grep_advisory",
            "--repo-root",
            str(root),
            "--revision",
            rev,
            "--path",
            REL,
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    report = json.loads(result.stdout)
    assert report["engine"] == {"name": "ast-grep-py", "version": "0.51.3"}
    (item,) = report["files"]
    assert as_spans(item) == oracle(SOURCE)
    rows = {entry["name"]: entry for entry in item["findings"]}
    # The native function span excludes the preceding decorator; columns are code points.
    assert rows["one"]["line_start"] == 5
    assert rows["fé"]["line_end"] == 6
    assert rows["fé"]["column_end"] == len(SOURCE.splitlines()[5])
    assert rows["fé"]["column_end"] < len(SOURCE.splitlines()[5].encode("utf-8"))
    assert git(root, "status", "--porcelain") == ""


def test_opt_in_native_agent_os_sample():
    if os.environ.get("AGENT_OS_RUN_NATIVE_AST_GREP") != "1":
        pytest.skip("explicit pinned native verification not requested")
    baseline = "5242aa1b9eb72aa6071b1f604b64a71e3b50bee7"
    root = SCRIPT.parents[1]
    expected = {
        "scripts/agent_os_issue_acceptance/path_contract.py": "dbb1c5ebb6795c2765f0ea3d113ba6cc1acec299",
        "scripts/agent_os_issue_acceptance/parse_issue.py": "6a9ad7e92ab6c6c352621a1e9ccf54bf10eb3d60",
        "scripts/agent_os_issue_acceptance/readiness.py": "c1e63f8ba3a4056c0ac6c0008d9c6b4179231791",
        "src/instructional_workflow_contracts/assessment_experiment_evidence.py": "9359a72ca948fc507c9f70209aa995695dc54eba",
    }
    cmd = [
        os.sys.executable,
        "-P",
        "-B",
        "-m",
        "scripts.agent_os_ast_grep_advisory",
        "--repo-root",
        str(root),
        "--revision",
        baseline,
        "--allowed-root=scripts/agent_os_issue_acceptance",
        "--allowed-root=src/instructional_workflow_contracts",
    ]

    def invoke(paths):
        path_args = [arg for path in paths for arg in ("--path", path)]
        return subprocess.check_output(cmd + path_args, timeout=30)

    raw = invoke(expected)
    assert raw == invoke(reversed(expected))
    report = json.loads(raw)
    assert report["head_sha"] == baseline
    assert report["tree_sha"] == git(root, "rev-parse", f"{baseline}^{{tree}}")
    assert [item["path"] for item in report["files"]] == sorted(expected)
    for item in report["files"]:
        path = item["path"]
        blob = expected[path]
        contents = subprocess.check_output(
            ["git", "-C", str(root), "cat-file", "blob", blob], timeout=10
        )
        assert (
            item["git_blob_sha1"]
            == blob
            == git(root, "rev-parse", f"{baseline}:{path}")
        )
        assert item["source_sha256"] == sha256(contents).hexdigest()
        assert item["finding_count"] == len(item["findings"])
        assert as_spans(item) == oracle(contents.decode("utf-8"))


def test_names_and_lexical_scope():
    result = pilot.inspect_python(
        SOURCE, path=REL, blob="a" * 40, root_factory=FakeRoot
    )
    findings = {row["name"]: row for row in result["findings"]}
    assert findings["fé"]["enclosing_definition"]["name"] == "one"
    assert "enclosing_definition" not in findings["Three"]
    result = pilot.inspect_python(
        SOURCE,
        path=REL,
        blob="a" * 40,
        root_factory=FakeRoot,
        operation="sync-function-pattern",
    )
    assert [row["name"] for row in result["findings"]] == ["one", "fé"]


def test_changed_filter_binds_two_exact_versions(repo):
    root, base = repo
    (root / REL).write_bytes(SOURCE.replace("é😀", "still valid").encode("utf-8"))
    head = commit(root)
    fake = SimpleNamespace(SgRoot=FakeRoot)
    with (
        patch.object(pilot, "version", return_value="0.51.3"),
        patch.dict("sys.modules", ast_grep_py=fake),
    ):
        result = pilot.run(
            root, head, [REL], operation="changed-definitions", base_revision=base
        )
    (item,) = result["files"]
    assert result["base_sha"] == base and result["head_sha"] == head
    assert item["base_git_blob_sha1"] == git(root, "rev-parse", f"{base}:{REL}")
    assert item["git_blob_sha1"] == git(root, "rev-parse", f"{head}:{REL}")
    assert item["head_changed_lines"] == [[6, 6]]
    assert [row["name"] for row in item["findings"]] == ["one", "fé"]


def test_native_fields_cannot_forge_a_source_name():
    class WrongName(FakeRoot):
        def find_all(self, *, kind):
            rows = super().find_all(kind=kind)
            if rows:
                rows[0].field = lambda _: SimpleNamespace(
                    text=lambda: "elsewhere",
                    range=lambda: SimpleNamespace(
                        start=SimpleNamespace(index=0),
                        end=SimpleNamespace(index=8),
                    ),
                )
            return rows

    with pytest.raises(pilot.PilotBlocked, match="native-name-span-mismatch"):
        pilot.inspect_python(SOURCE, path=REL, blob="a" * 40, root_factory=WrongName)


def test_canonical_source_inventory_excludes_generated_inputs(repo):
    root, _ = repo
    excluded = "scripts/agent_os_issue_acceptance/examples/example.py"
    (root / excluded).parent.mkdir()
    (root / excluded).write_text("def f(): pass\n")
    with pytest.raises(pilot.PilotBlocked, match="excluded-source"):
        pilot.committed_source(root, commit(root), excluded)


def test_expanded_roots_require_host_scope_and_canonical_inventory(repo):
    root, _ = repo
    expanded = "src/instructional_workflow_contracts"
    allowed = f"{expanded}/logic.py"
    excluded = f"{expanded}/examples/fixture.py"
    sibling = f"{expanded}_other/logic.py"
    for path in (allowed, excluded, sibling):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(SOURCE, encoding="utf-8")
    head = commit(root)
    with pytest.raises(pilot.PilotBlocked, match="out-of-scope-path"):
        pilot.committed_source(root, head, allowed)

    fake = SimpleNamespace(SgRoot=FakeRoot)
    with (
        patch.object(pilot, "version", return_value="0.51.3"),
        patch.dict("sys.modules", ast_grep_py=fake),
    ):
        result = pilot.run(root, head, [allowed], allowed_roots=(expanded,))
    (item,) = result["files"]
    assert item["path"] == allowed and as_spans(item) == oracle(SOURCE)
    assert item["git_blob_sha1"] == git(root, "rev-parse", f"{head}:{allowed}")

    run_git = pilot.git
    with patch.object(pilot, "git", wraps=run_git) as probe:
        with pytest.raises(pilot.PilotBlocked, match="excluded-source"):
            pilot.committed_source(root, head, excluded, allowed_roots=(expanded,))
        assert all("cat-file" not in call.args for call in probe.call_args_list)
    with patch.object(pilot, "git", side_effect=AssertionError("must not enter Git")):
        with pytest.raises(pilot.PilotBlocked, match="out-of-scope-path"):
            pilot.committed_source(root, head, sibling, allowed_roots=(expanded,))


@pytest.mark.parametrize(
    "roots",
    [
        (),
        (".",),
        ("..",),
        ("src/*",),
        ("src/../docs",),
        ("/src",),
        ("src/",),
        ("src", "src"),
        ("src\\nested",),
        tuple(str(i) for i in range(17)),
    ],
)
def test_invalid_host_roots_fail_before_repository_access(repo, roots):
    root, head = repo
    with patch.object(pilot, "git", side_effect=AssertionError("must not enter Git")):
        with pytest.raises(pilot.PilotBlocked, match="invalid-allowed-roots"):
            pilot.run(root, head, [REL], allowed_roots=roots)


# --- R-1 regression tests (added 2026-11-29; existing expectations untouched) ---


def _native_pattern_result(source):
    """sync-function-pattern via the real pinned engine, or skip offline."""
    if os.environ.get("AGENT_OS_RUN_NATIVE_AST_GREP") != "1":
        pytest.skip("explicit pinned native verification not requested")
    from ast_grep_py import SgRoot

    return pilot.inspect_python(
        source,
        path=REL,
        blob="a" * 40,
        root_factory=SgRoot,
        operation="sync-function-pattern",
    )


def _assert_pattern_functions(result, source):
    """Pattern findings must be exactly the stdlib-oracle function spans."""
    expected = [row for row in oracle(source) if row[4] == "function_definition"]
    assert as_spans(result) == expected
    assert result["finding_count"] == len(expected)


def test_pattern_matches_return_annotated():
    source = "def plain(a):\n    return a\n\ndef typed(a: int) -> int:\n    return a\n"
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_matches_multiline_signature_and_annotated():
    source = (
        "def multi(\n    a: int,\n    b: str,\n) -> bool:\n    return True\n\n"
        "def plain_multi(\n    a,\n    b,\n):\n    return a\n"
    )
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_matches_decorated_annotated():
    source = "@dec\ndef typed(a: int) -> int:\n    return a\n"
    result = _native_pattern_result(source)
    _assert_pattern_functions(result, source)
    assert result["findings"][0]["line_start"] == 2


def test_pattern_matches_async_annotated():
    source = "async def typed(a: int) -> int:\n    return a\n"
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_matches_generic_definitions():
    source = (
        "def generic[T](a: T):\n    return a\n\n"
        "def generic_typed[T](a: T) -> T:\n    return a\n\n"
        "def bounded[T: int](a: T) -> T:\n    return a\n"
    )
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_unannotated_control():
    source = (
        "def plain(a, b):\n    return a\n\n"
        "def annotated_params(a: int, b: str = 'x'):\n    return a\n"
    )
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_decorated_async_nested_controls():
    source = (
        "@dec\ndef decorated(a):\n    return a\n\n"
        "async def async_plain(a):\n    return a\n\n"
        "def outer():\n    def inner(x: int) -> int:\n        return x\n    return inner\n"
    )
    result = _native_pattern_result(source)
    _assert_pattern_functions(result, source)
    assert [f["name"] for f in result["findings"]] == [
        "decorated",
        "async_plain",
        "outer",
        "inner",
    ]


def test_pattern_class_only_file_does_not_trigger_guard():
    source = "class C:\n    pass\n\nclass D:\n    x = 1\n"
    result = _native_pattern_result(source)
    assert result["findings"] == [] and result["finding_count"] == 0


def test_pattern_duplicate_suppression_unit_probe():
    """Unit probe: the same node delivered by every pattern appears once."""
    source = "def typed(a: int) -> int:\n    return a\n"

    class DuplicateRoot:
        def __init__(self, source, lang):
            assert lang == "python"
            self.nodes = fake_nodes(source)

        def root(self):
            return self

        def find(self, *, kind):
            assert kind == "ERROR"
            return None

        def find_all(self, *, kind=None, pattern=None):
            if pattern is not None:
                return list(self.nodes)
            return [n for n in self.nodes if n.kind() == kind]

    result = pilot.inspect_python(
        source,
        path=REL,
        blob="a" * 40,
        root_factory=DuplicateRoot,
        operation="sync-function-pattern",
    )
    assert [f["name"] for f in result["findings"]] == ["typed"]


def test_pattern_coverage_guard_refusal_unit_probe():
    """Unit probe (labeled): a root yielding an uncovered function span
    refuses with pattern-coverage-incomplete. No genuinely unmatchable
    form was found in the engine matrix, so the guard is proven with a
    synthetic uncovered span rather than a real source form."""
    source = "def covered():\n    pass\n\ndef uncovered():\n    pass\n"

    class GuardRoot:
        def __init__(self, source, lang):
            assert lang == "python"
            self.nodes = fake_nodes(source)

        def root(self):
            return self

        def find(self, *, kind):
            assert kind == "ERROR"
            return None

        def find_all(self, *, kind=None, pattern=None):
            if pattern is not None:
                return self.nodes[:1]
            return [n for n in self.nodes if n.kind() == kind]

    with pytest.raises(pilot.PilotBlocked, match="pattern-coverage-incomplete"):
        pilot.inspect_python(
            source,
            path=REL,
            blob="a" * 40,
            root_factory=GuardRoot,
            operation="sync-function-pattern",
        )


@pytest.mark.parametrize(
    "operation,blob,reason",
    [("bogus", "a" * 40, "unsupported-operation"),
     ("definitions", "not-hex", "invalid-blob")],
)
def test_direct_inspection_refuses_invalid_inputs(operation, blob, reason):
    with pytest.raises(pilot.PilotBlocked, match=f"^{reason}$"):
        pilot.inspect_python(
            SOURCE, path=REL, blob=blob, operation=operation,
            root_factory=lambda *_: pytest.fail("invalid inputs reached engine"),
        )


def test_mixed_definition_kinds_share_one_finding_budget():
    source = "".join(f"def f{i}(): pass\nclass C{i}: pass\n" for i in range(51))
    with pytest.raises(pilot.PilotBlocked, match="^finding-limit$"):
        pilot.inspect_python(source, path=REL, blob="a" * 40, root_factory=FakeRoot)


def test_multiple_files_share_one_finding_budget(repo):
    root, _ = repo
    second = str(Path(REL).with_name("other.py"))
    for path in (REL, second):
        (root / path).write_text("".join(f"def f{i}(): pass\n" for i in range(51)))
    head = commit(root)
    with (
        patch.object(pilot, "version", return_value="0.51.3"),
        patch.dict("sys.modules", ast_grep_py=SimpleNamespace(SgRoot=FakeRoot)),
        pytest.raises(pilot.PilotBlocked, match="^finding-limit$"),
    ):
        pilot.run(root, head, [REL, second])


@pytest.mark.parametrize("native", [False, True])
def test_deleted_lines_only_attribute_interior_definition(repo, native):
    root, _ = repo
    path = root / REL
    path.write_text("def f():\n    a = 1\n    b = 2\n    return a\n\n# remove me\ndef g(): pass\n")
    base = commit(root)
    path.write_text("def f():\n    a = 1\n    return a\n\ndef g(): pass\n")
    head = commit(root)
    if native:
        if os.environ.get("AGENT_OS_RUN_NATIVE_AST_GREP") != "1":
            pytest.skip("explicit pinned native verification not requested")
        result = pilot.run(
            root, head, [REL], operation="changed-definitions", base_revision=base
        )
    else:
        with (
            patch.object(pilot, "version", return_value="0.51.3"),
            patch.dict("sys.modules", ast_grep_py=SimpleNamespace(SgRoot=FakeRoot)),
        ):
            result = pilot.run(
                root, head, [REL], operation="changed-definitions", base_revision=base
            )
    (item,) = result["files"]
    assert [row["name"] for row in item["findings"]] == ["f"]
    assert item["head_changed_lines"] == []
    assert item["deletion_gaps"] == [
        {"base_lines": [3, 3], "head_after_line": 2},
        {"base_lines": [6, 6], "head_after_line": 4},
    ]


def test_repetitive_diff_does_not_mark_unchanged_suffix(repo):
    root, _ = repo
    path = root / REL
    source = ("def f():\n" + "    pass\n" * 100 + "    x = 4\n"
              + "    pass\n" * 100 + "    return 1\ndef g(): pass\n")
    path.write_text(source)
    base = commit(root)
    lines = source.splitlines(keepends=True)
    lines[2] = "    y = 9\n"
    lines[101] = "    x = 5\n"
    path.write_text("".join(lines))
    head = commit(root)
    with (
        patch.object(pilot, "version", return_value="0.51.3"),
        patch.dict("sys.modules", ast_grep_py=SimpleNamespace(SgRoot=FakeRoot)),
    ):
        result = pilot.run(root, head, [REL], operation="changed-definitions", base_revision=base)
    (item,) = result["files"]
    assert item["head_changed_lines"] == [[2, 3], [102, 102]]
    assert [row["name"] for row in item["findings"]] == ["f"]


@pytest.mark.parametrize("source", [
    "def f(): pass",
    "def f(): return 7  # unchanged layout",
    "def f(): ...",
    "def f():\n\tpass",
    "def f():\n  pass",
    "# 😀\r\ndef café():\r\n    return 'é😀'\r\n",
    "async def f(): pass",
])
def test_native_pattern_layout_matrix(source):
    result = _native_pattern_result(source)
    if "# unchanged layout" in source:
        # Tree-sitter includes the trailing inline comment in the def span;
        # the stdlib ast ends at the last expression token instead.
        assert as_spans(result) == [(1, 0, 1, len(source), "function_definition")]
    else:
        _assert_pattern_functions(result, source)
