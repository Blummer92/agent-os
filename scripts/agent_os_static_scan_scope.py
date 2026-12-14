"""Committed first-party Python paths for opt-in report-only static probes."""
from __future__ import annotations

from codecs import BOM_UTF8
from collections import Counter
from hashlib import sha1, sha256
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

from scripts.agent_os_ci_source_inventory import Inventory, Source, _profile, discover

PROFILES = ("production", "production-with-tests")
STATIC_FIXTURE_PARTS = frozenset({"fixtures", "fixture", "testdata"})
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_FILES = 4000
_HEX = re.compile(r"[a-f0-9]{40}")
_GIT_MODES = frozenset({"100644", "100755", "120000", "160000"})
_INVENTORY_PROFILES = frozenset({"production", "test", "configuration", "excluded", "review", "non-source"})


def is_test_path(path: str) -> bool:
    """Legacy Pyan3 pilot heuristic; expanded profiles use inventory classifications."""
    parts = tuple(part.casefold() for part in PurePosixPath(path).parts)
    return bool(parts) and (
        any(p in {"test", "tests", "testing"} for p in parts[:-1])
        or parts[-1].startswith("test_") or parts[-1].endswith("_test.py")
        or parts[-1] in {"conftest.py", "test.py", "tests.py"}
    )


def _inventory_path(item: Source) -> PurePosixPath:
    if not isinstance(item, Source):
        raise ValueError("invalid-source-inventory-entry")
    if (
        type(item.path) is not str
        or type(item.blob) is not str or not _HEX.fullmatch(item.blob)
        or type(item.mode) is not str or item.mode not in _GIT_MODES
        or (item.size is not None and (type(item.size) is not int or item.size < 0))
        or (item.language is not None and (type(item.language) is not str or not item.language))
        or type(item.profile) is not str or item.profile not in _INVENTORY_PROFILES
        or type(item.component) is not str or not item.component
        or type(item.reason) is not str or not item.reason
    ):
        raise ValueError(f"invalid-source-inventory-entry: {item.path!r}")
    if (
        "\\" in item.path
        or any(part in {"", ".", ".."} for part in item.path.split("/"))
        or any(ord(char) < 32 or 127 <= ord(char) <= 159 or 0xD800 <= ord(char) <= 0xDFFF
               for char in item.path)
    ):
        raise ValueError(f"unsafe-python-path: {item.path!r}")
    path = PurePosixPath(item.path)
    if path.suffix.lower() == ".py" and (item.language, item.profile) != _profile(path.as_posix(), item.mode)[:2]:
        raise ValueError(f"inconsistent-python-inventory: {path.as_posix()!r}")
    return path


def _verified_source(root: Path, name: str, oid: str) -> None:
    source = root / name
    try:
        resolved = source.resolve(strict=True)
        if not resolved.is_relative_to(root) or resolved != source:
            raise ValueError
        file = source.stat()
        if not stat.S_ISREG(file.st_mode) or file.st_size > MAX_SOURCE_BYTES:
            raise ValueError
        with source.open("rb") as handle:
            data = handle.read(MAX_SOURCE_BYTES + 1)
        if len(data) > MAX_SOURCE_BYTES:
            raise ValueError
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"missing-or-unsupported-python-source: {name!r}") from exc
    try:
        if data.startswith(BOM_UTF8):
            raise UnicodeError("UTF-8 BOM")
        data.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError(f"unsupported-python-encoding: {name!r}") from exc
    if sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != oid:
        raise ValueError(f"python-source-blob-mismatch: {name!r}")


def tracked_python(
    root: Path, head: str, profile: str, *,
    skipped_counts: dict[str, int] | None = None,
    selected_sources: dict[str, Source] | None = None,
) -> tuple[list[str], str]:
    """Verify committed .py blobs; optionally export roles/counts from the same snapshot."""
    if profile not in PROFILES or type(head) is not str or not _HEX.fullmatch(head):
        raise ValueError("invalid-profile-or-head")
    try:
        root = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("checkout-root-unavailable") from exc

    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")

    def git(*args: str) -> bytes:
        try:
            return subprocess.check_output(
                ["git", "--no-pager", "-C", str(root), *args],
                env=env, stderr=subprocess.DEVNULL, timeout=20,
            ).removesuffix(b"\n")
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("git-source-check-failed") from exc

    def check_checkout() -> None:
        if git("rev-parse", "--verify", "HEAD") != head.encode("ascii"):
            raise ValueError("checkout-head-mismatch")
        if Path(os.fsdecode(git("rev-parse", "--path-format=absolute", "--show-toplevel"))) != root:
            raise ValueError("checkout-root-mismatch")

    check_checkout()
    try:
        inventory = discover(root, head)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("git-source-check-failed") from exc
    if (
        not isinstance(inventory, Inventory)
        or type(inventory.head_sha) is not str or inventory.head_sha != head
        or type(inventory.tree_sha) is not str or not _HEX.fullmatch(inventory.tree_sha)
        or type(inventory.files) is not tuple
    ):
        raise ValueError("invalid-source-inventory")

    roles = {"production"} if profile == "production" else {"production", "test"}
    entries: dict[str, Source] = {}
    seen: set[str] = set()
    skipped: Counter[str] = Counter()
    for item in inventory.files:
        path = _inventory_path(item)
        name = path.as_posix()
        if name.casefold() in seen:
            raise ValueError(f"duplicate-or-casefold-path: {name!r}")
        seen.add(name.casefold())
        if path.suffix.lower() in {".pyx", ".pxd"}:
            skipped["cython-unsupported"] += 1
        elif item.language != "python":
            skipped["non-python"] += 1
        elif path.suffix != ".py":
            skipped["python-suffix-unsupported"] += 1
        elif STATIC_FIXTURE_PARTS.intersection(path.parts[:-1]):
            skipped["fixture-path"] += 1
        elif item.profile not in roles:
            skipped["outside-profile"] += 1
        else:
            if item.mode not in {"100644", "100755"}:
                raise ValueError(f"unsupported-python-file-type: {name!r}")
            entries[name] = item
    if not entries or len(entries) > MAX_FILES:
        raise ValueError("empty-or-oversized-static-profile")

    digest = sha256()
    names = sorted(entries)
    for name in names:
        item = entries[name]
        _verified_source(root, name, item.blob)
        digest.update(f"{profile}\0{item.mode}\0{item.blob}\0{name}\n".encode("utf-8"))
    check_checkout()
    if skipped_counts is not None:
        skipped_counts.clear()
        skipped_counts.update(sorted(skipped.items()))
    if selected_sources is not None:
        selected_sources.clear()
        selected_sources.update((name, entries[name]) for name in names)
    return names, digest.hexdigest()
