"""Read-only AST facts used to verify architecture claims.

Nothing in this module imports or executes the inspected code. Every fact is
derived from ``ast.parse`` of the working tree, so a claim such as "A calls B
at line N" is checked against syntax, not against prose or a text search.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

# Directory names that never hold production code. Matching is by path part,
# so ``tests/`` under any package is excluded as well.
NON_PRODUCTION_PARTS = frozenset(
    {
        "tests",
        "test",
        "__pycache__",
        "node_modules",
        ".git",
        "06_Archive",
        "fixtures",
    }
)


@dataclass(frozen=True)
class SymbolFact:
    path: str
    qualname: str
    kind: str  # "def" or "class"
    line: int
    signature: str

    @property
    def signature_sha256(self) -> str:
        return hashlib.sha256(self.signature.encode("utf-8")).hexdigest()


_PARSE_CACHE: dict[tuple[str, int, int], ast.Module] = {}


def parse_file(path: Path) -> ast.Module:
    """Parse one file; cached by path, size and mtime so repeated checks stay cheap."""
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    tree = _PARSE_CACHE.get(key)
    if tree is None:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        _PARSE_CACHE[key] = tree
    return tree


def _signature(node: ast.AST) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"


def _walk_defs(node: ast.AST, prefix: str = "") -> Iterator[tuple[str, ast.AST]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            qualname = prefix + child.name
            yield qualname, child
            yield from _walk_defs(child, qualname + ".")
        else:
            yield from _walk_defs(child, prefix)


def index_symbols(root: Path, rel_path: str) -> dict[str, SymbolFact]:
    """Return ``{qualname: SymbolFact}`` for every def and class in one file."""
    tree = parse_file(root / rel_path)
    facts: dict[str, SymbolFact] = {}
    for qualname, node in _walk_defs(tree):
        kind = "class" if isinstance(node, ast.ClassDef) else "def"
        # First definition wins; a duplicate qualname is reported by callers via ``duplicate_defs``.
        facts.setdefault(
            qualname,
            SymbolFact(rel_path, qualname, kind, node.lineno, _signature(node)),
        )
    return facts


def find_def_node(root: Path, rel_path: str, qualname: str) -> ast.AST | None:
    for candidate, node in _walk_defs(parse_file(root / rel_path)):
        if candidate == qualname:
            return node
    return None


def call_lines(root: Path, rel_path: str, caller: str, callee: str) -> list[int]:
    """Lines inside ``caller`` that call ``callee`` (by bare name or attribute name)."""
    node = find_def_node(root, rel_path, caller)
    if node is None:
        return []
    lines = []
    for inner in ast.walk(node):
        if isinstance(inner, ast.Call):
            func = inner.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr if isinstance(func, ast.Attribute) else None
            )
            if name == callee:
                lines.append(inner.lineno)
    return sorted(lines)


def is_production_path(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    name = parts[-1]
    if any(part in NON_PRODUCTION_PARTS for part in parts[:-1]):
        return False
    return not (
        name.startswith("test_") or name == "conftest.py" or name.endswith("_test.py")
    )


def production_files(root: Path, roots: tuple[str, ...]) -> Iterator[str]:
    for top in roots:
        base = root / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if is_production_path(rel):
                yield rel


_DYNAMIC_ACCESSORS = frozenset({"getattr", "hasattr", "setattr", "delattr"})


def _dynamic_name(call: ast.Call) -> str | None:
    """The attribute name of ``getattr(obj, "name")`` and friends, when it is a string literal."""
    func = call.func
    if (
        isinstance(func, ast.Name)
        and func.id in _DYNAMIC_ACCESSORS
        and len(call.args) >= 2
    ):
        arg = call.args[1]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


class _TreeIndex:
    """One pass over every production file: names used, defs, and call sites by callee name.

    Import aliases and string-literal ``getattr`` access are followed, because a
    guard that only matches spelled-out names is trivially evaded. Truly dynamic
    names (computed strings, ``importlib`` with a variable) remain invisible.
    """

    def __init__(self, root: Path, roots: tuple[str, ...]) -> None:
        self.uses: dict[str, set[tuple[str, int]]] = {}
        self.defs: dict[str, set[tuple[str, int]]] = {}
        self.calls: dict[str, set[tuple[str, str, int]]] = {}
        for rel in production_files(root, roots):
            try:
                tree = parse_file(root / rel)
            except SyntaxError:
                continue
            spans = sorted(
                (
                    (node.lineno, getattr(node, "end_lineno", node.lineno), qualname)
                    for qualname, node in _walk_defs(tree)
                ),
                key=lambda span: (span[0], -span[1]),
            )
            for qualname, node in _walk_defs(tree):
                self.defs.setdefault(qualname.split(".")[-1], set()).add(
                    (rel, node.lineno)
                )
            aliases = {
                node.asname: node.name.split(".")[-1]
                for node in ast.walk(tree)
                if isinstance(node, ast.alias) and node.asname
            }
            for node in ast.walk(tree):
                line = getattr(node, "lineno", 0)
                if isinstance(node, ast.Call):
                    dynamic = _dynamic_name(node)
                    if dynamic:
                        self.uses.setdefault(dynamic, set()).add((rel, line))
                if isinstance(node, ast.Name):
                    self.uses.setdefault(node.id, set()).add((rel, line))
                elif isinstance(node, ast.Attribute):
                    self.uses.setdefault(node.attr, set()).add((rel, line))
                elif isinstance(node, ast.alias):
                    for alias_name in {node.name.split(".")[-1], node.asname}:
                        if alias_name:
                            self.uses.setdefault(alias_name, set()).add((rel, line))
                elif isinstance(node, ast.Call):
                    func = node.func
                    name = (
                        func.id
                        if isinstance(func, ast.Name)
                        else func.attr if isinstance(func, ast.Attribute) else None
                    )
                    names = {name} if name else set()
                    if isinstance(func, ast.Name) and func.id in aliases:
                        names.add(
                            aliases[func.id]
                        )  # `from m import f as g; g()` is a call of f
                    if isinstance(func, ast.Call):
                        dynamic = _dynamic_name(
                            func
                        )  # `getattr(mod, "f")()` is a call of f
                        if dynamic:
                            names.add(dynamic)
                    if names:
                        enclosing = "<module>"
                        for start, end, qualname in spans:
                            if start <= node.lineno <= end:
                                enclosing = qualname  # later spans are nested deeper because of the sort order
                        for each in names:
                            self.calls.setdefault(each, set()).add(
                                (rel, enclosing, node.lineno)
                            )


_INDEX_CACHE: dict[tuple[str, tuple[str, ...]], tuple[tuple, _TreeIndex]] = {}


def _tree_index(root: Path, roots: tuple[str, ...]) -> _TreeIndex:
    """Build the index once per (root, roots); rebuild if any production file changed on disk."""
    stamp = tuple(
        (rel, (root / rel).stat().st_size, (root / rel).stat().st_mtime_ns)
        for rel in production_files(root, roots)
    )
    key = (str(root), tuple(roots))
    cached = _INDEX_CACHE.get(key)
    if cached is None or cached[0] != stamp:
        cached = (stamp, _TreeIndex(root, roots))
        _INDEX_CACHE[key] = cached
    return cached[1]


def references(root: Path, roots: tuple[str, ...], name: str) -> list[tuple[str, int]]:
    """Every production-code use of ``name`` as a Name, attribute or import alias.

    A ``def``/``class`` statement that merely declares the name is not a use.
    String constants and comments are ignored on purpose: they cannot call anything.
    """
    return sorted(_tree_index(root, roots).uses.get(name, ()))


def definitions(root: Path, roots: tuple[str, ...], name: str) -> list[tuple[str, int]]:
    """Production definitions (def/class at any nesting level) named ``name``."""
    return sorted(_tree_index(root, roots).defs.get(name, ()))


def callers_of(
    root: Path, roots: tuple[str, ...], callee: str
) -> list[tuple[str, str, int]]:
    """Production call sites of ``callee`` as ``(path, enclosing qualname, line)``.

    The enclosing qualname is the innermost def/class that contains the call, or
    ``<module>`` for module-level code.
    """
    return sorted(_tree_index(root, roots).calls.get(callee, ()))
