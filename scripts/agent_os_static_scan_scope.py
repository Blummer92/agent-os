"""Committed first-party Python paths for opt-in report-only static probes."""
from __future__ import annotations

from hashlib import sha1, sha256
from pathlib import Path, PurePosixPath
import re
import subprocess

from scripts.agent_os_ci_source_inventory import discover

PROFILES = ("production", "production-with-tests")
STATIC_FIXTURE_PARTS = frozenset({"fixtures", "fixture", "testdata"})
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_FILES = 4000


def is_test_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    name = parts[-1]
    return (
        any(p in {"test", "tests", "testing"} for p in parts[:-1])
        or name.startswith("test_") or name.endswith("_test.py")
        or name == "conftest.py"
    )


def tracked_python(root: Path, head: str, profile: str) -> tuple[list[str], str]:
    """Check each selected source body against its committed Git blob."""
    if profile not in PROFILES or not re.fullmatch(r"[a-f0-9]{40}", head):
        raise ValueError("invalid-profile-or-head")

    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", *args], cwd=root, stderr=subprocess.DEVNULL, timeout=20
        )

    if git("rev-parse", "HEAD").strip().decode() != head:
        raise ValueError("checkout-head-mismatch")
    if Path(git("rev-parse", "--show-toplevel").strip().decode()) != root:
        raise ValueError("checkout-root-mismatch")
    inventory = discover(root, head)
    roles = {"production"} if profile == "production" else {"production", "test"}
    entries: dict[str, str] = {}
    for item in inventory.files:
        if item.language != "python" or item.profile not in roles:
            continue
        path = PurePosixPath(item.path)
        if not item.path.endswith(".py") or STATIC_FIXTURE_PARTS.intersection(path.parts[:-1]):
            continue
        if path.is_absolute() or ".." in path.parts or "\\" in item.path:
            raise ValueError("unsafe-python-path")
        if item.mode not in {"100644", "100755"}:
            raise ValueError("unsupported-python-file-type")
        entries[item.path] = item.blob
    if not entries or len(entries) > MAX_FILES:
        raise ValueError("empty-or-oversized-static-profile")
    digest = sha256()
    for name, oid in sorted(entries.items()):
        source = root / name
        if source.resolve() != source or not source.is_file() or source.stat().st_size > MAX_SOURCE_BYTES:
            raise ValueError("missing-or-unsupported-python-source")
        data = source.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeError as e:
            raise ValueError("unsupported-python-encoding") from e
        if sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != oid:
            raise ValueError("python-source-blob-mismatch")
        digest.update(f"{oid}\0{name}\n".encode())
    return sorted(entries), digest.hexdigest()
