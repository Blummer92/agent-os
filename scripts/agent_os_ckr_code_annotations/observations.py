"""Immutable, scope-limited source observations; no publishing or networking."""
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha1, sha256
from importlib.metadata import version
from pathlib import Path
import re

from agent_memory_context_manager.structural_context import (
    structural_findings_from_report, StructuralContextRefused,
)
from agent_memory_context_manager.coding_knowledge_selection import StructuralFinding
from scripts import agent_os_ast_grep_advisory as scanner

HEX = re.compile(r"[a-f0-9]{40}")
PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
HUNK = re.compile(r"@@ -(\d{1,6})(?:,(\d{1,6}))? \+(\d{1,6})(?:,(\d{1,6}))? @@(?: .*)?")
MAX_PATCH = 256 * 1024
PILOT_ROOTS = scanner.DEFAULT_ALLOWED_ROOTS + ("scripts/agent_os_notion_lessons_write",)


class Coverage(StrEnum):
    OBSERVED = "observed"
    ABSENT = "verified-absent-within-declared-scope"
    INCOMPLETE = "incomplete"
    UNSUPPORTED = "unsupported"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


class Refusal(ValueError):
    """Finite public reason, never contains untrusted source."""


def safe_path(path):
    return (type(path) is str and len(path) <= 240 and bool(PATH.fullmatch(path))
            and not any(p.casefold() in (".", "..", ".git") for p in path.split("/")))


def oid(x):
    return type(x) is str and bool(HEX.fullmatch(x))


def git_blob(data):
    return sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def decode(data):
    if type(data) is not bytes or len(data) > scanner.MAX_BYTES:
        raise Refusal("source-bound")
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        raise Refusal("source-encoding") from None
    if "\0" in text or "\r" in text or text and not text.endswith("\n"):
        raise Refusal("unsupported-source-text")
    return text


@dataclass(frozen=True)
class Subject:
    repository: str
    repository_id: int
    pr: int
    base: str
    head: str

    def __post_init__(self):
        if (self.repository != "Blummer92/agent-os" or type(self.repository_id) is not int
                or self.repository_id != 1289370915 or type(self.pr) is not int or self.pr < 1
                or not oid(self.base) or not oid(self.head) or self.base == self.head):
            raise Refusal("subject-invalid")


@dataclass(frozen=True)
class BoundFile:
    path: str
    base_blob: str
    head_blob: str
    base_bytes: bytes
    head_bytes: bytes
    patch: str


@dataclass(frozen=True)
class Snapshot:
    # Constructed by trusted acquisition, not accepted from PR text.
    subject: Subject
    manifest: tuple[str, ...]
    files: tuple[BoundFile, ...]


@dataclass(frozen=True)
class FileObservation:
    path: str
    base_blob: str
    blob: str
    # Each hunk contains only validated RIGHT-side added lines and their hashes.
    additions: tuple[tuple[tuple[int, str], ...], ...]
    definitions: tuple[StructuralFinding, ...]


@dataclass(frozen=True)
class Observation:
    subject: Subject
    requested: tuple[str, ...]
    status: Coverage
    examined: tuple[FileObservation, ...] = ()
    reasons: tuple[tuple[str, str], ...] = ()
    omitted: tuple[str, ...] = ()
    analyzer: str = ""

    def shadow_findings(self):
        # Complete-for-requested is not a complete PR. Never project a slice.
        if self.status is not Coverage.OBSERVED or self.omitted:
            return ()
        return tuple(d for f in self.examined for d in f.definitions)


def _lines(text):
    return text[:-1].split("\n") if text else []


def right_additions(patch, old, new):
    """Validate GitHub unified hunks against both complete decoded blobs."""
    if (type(patch) is not str or not patch or len(patch) > MAX_PATCH
            or "\r" in patch or "\0" in patch):
        raise Refusal("diff-unavailable")
    left, right = _lines(old), _lines(new)
    if max(len(left), len(right)) > 5000:
        raise Refusal("diff-line-bound")
    a = b = 0
    spans = []
    lines = (patch[:-1] if patch.endswith("\n") else patch).split("\n")
    k = 0
    while k < len(lines):
        match = HUNK.fullmatch(lines[k])
        if match is None:
            raise Refusal("diff-hunk-invalid")
        l, ll, r, rr = (int(x) if x is not None else 1 for x in match.groups())
        i, j = l - bool(ll), r - bool(rr)
        if (i < a or j < b or i + ll > len(left) or j + rr > len(right)
                or left[a:i] != right[b:j] or (ll == 0 and rr == 0)):
            raise Refusal("diff-gap-invalid")
        a_end, b_end = i + ll, j + rr
        a, b = i, j
        hunk = []
        changed = False
        k += 1
        while k < len(lines) and not lines[k].startswith("@@"):
            data = lines[k]
            k += 1
            if not data or data[0] not in " +-":
                raise Refusal("diff-line-invalid")
            side, value = data[0], data[1:]
            if side in " -":
                if a >= a_end or left[a] != value:
                    raise Refusal("diff-base-line-invalid")
                a += 1
            if side in " +":
                if b >= b_end or right[b] != value:
                    raise Refusal("diff-head-line-invalid")
                b += 1
                if side == "+":
                    hunk.append((b, sha256(value.encode()).hexdigest()))
            changed |= side != " "
        if not changed or (a, b) != (a_end, b_end):
            raise Refusal("diff-count-invalid")
        spans.append(tuple(hunk))
    if left[a:] != right[b:]:
        raise Refusal("diff-trailer-invalid")
    return tuple(spans)


def require_pinned_analyzer():
    """Load the canonical native analyzer only when explicitly requested."""
    try:
        engine = version(scanner.ENGINE_PACKAGE)
        if engine != scanner.ENGINE_VERSION:
            raise Refusal("analyzer-version-mismatch")
        from ast_grep_py import SgRoot
    except Exception as exc:
        raise Refusal("pinned-analyzer-unavailable") from exc
    return engine, SgRoot


def observe(expected, snapshot, current, requested):
    """No I/O except loading the installed native scanner from trusted code."""
    if expected != snapshot.subject or expected != current:
        return Observation(expected, (), Coverage.STALE, reasons=(("", "subject-moved"),))
    manifest = snapshot.manifest
    try:
        if (type(manifest) is not tuple or len(manifest) > 300 or
                any(not safe_path(p) for p in manifest) or len(set(manifest)) != len(manifest)
                or type(requested) is not tuple or not 1 <= len(requested) <= scanner.MAX_FILES
                or any(not safe_path(p) for p in requested) or len(set(requested)) != len(requested)
                or not set(requested) <= set(manifest) or len(snapshot.files) > scanner.MAX_FILES):
            raise Refusal("scope-invalid")
        by_path = {f.path: f for f in snapshot.files}
        if len(by_path) != len(snapshot.files) or not set(by_path) <= set(requested):
            raise Refusal("receipt-path-invalid")
    except Refusal as exc:
        return Observation(expected, (), Coverage.INCOMPLETE, reasons=(("", str(exc)),))
    requested = tuple(sorted(requested))
    omitted = tuple(sorted(set(manifest) - set(requested)))
    try:
        engine, SgRoot = require_pinned_analyzer()
    except Refusal:
        return Observation(expected, requested, Coverage.UNAVAILABLE,
                           reasons=(("", "pinned-analyzer-unavailable"),), omitted=omitted)
    examined, reasons = [], []
    count = 0
    for path in requested:
        if not path.endswith(".py") or not any(path.startswith(p + "/") for p in PILOT_ROOTS):
            reasons.append((path, "unsupported-path"))
            continue
        f = by_path.get(path)
        if f is None:
            reasons.append((path, "missing-file-receipt"))
            continue
        try:
            # Enforce size/type before hashing. Match both committed blob IDs.
            old, new = decode(f.base_bytes), decode(f.head_bytes)
            if (not oid(f.base_blob) or not oid(f.head_blob)
                    or git_blob(f.base_bytes) != f.base_blob
                    or git_blob(f.head_bytes) != f.head_blob):
                raise Refusal("blob-mismatch")
            adds = right_additions(f.patch, old, new)
            record = scanner.inspect_python(new, path=path, blob=f.head_blob, root_factory=SgRoot, allowed_roots=PILOT_ROOTS)
            record["base_git_blob_sha1"] = f.base_blob
            defs = structural_findings_from_report({
                "schema": scanner.SCHEMA, "status": "observed", "operation": "definitions",
                "advisory_only": True, "merge_authority": False, "ckr_integration": False,
                "engine": {"name": scanner.ENGINE_PACKAGE, "version": engine},
                "head_sha": expected.head, "base_sha": expected.base, "files": [record],
            })
            count += len(defs)
            if count > scanner.MAX_FINDINGS:
                raise Refusal("finding-bound")
            examined.append(FileObservation(path, f.base_blob, f.head_blob, adds, defs))
        except (scanner.PilotBlocked, StructuralContextRefused):
            reasons.append((path, "analyzer-refused"))
        except Refusal as exc:
            reasons.append((path, str(exc)))
        except Exception:
            reasons.append((path, "source-observation-failed"))
    if reasons:
        status = (Coverage.UNSUPPORTED if all(x[1] == "unsupported-path" for x in reasons)
                  else Coverage.INCOMPLETE)
    else:
        status = Coverage.OBSERVED if any(f.definitions for f in examined) else Coverage.ABSENT
    return Observation(expected, requested, status, tuple(examined), tuple(reasons), omitted, engine)


def read_fixture(root: Path, receipt):
    """Load a frozen connector readback for offline replay, not a live attestation."""
    subject = Subject(receipt["repository"], receipt["repo_id"], receipt["pr"],
                      receipt["base"], receipt["head"])
    paths = tuple(receipt["scope"])
    if len(paths) > scanner.MAX_FILES or not all(map(safe_path, paths)):
        raise Refusal("scope-invalid")
    rows = receipt.get("blobs", ())
    blobs = {(b["commit"], b["path"]): b["sha"] for b in rows}
    if len(blobs) != len(rows):
        raise Refusal("duplicate-blob-readback")
    files = []
    root = root.resolve(strict=True)
    for p in paths:
        try:
            base_blob = blobs[subject.base, p]
            head_blob = blobs[subject.head, p]
            patch = receipt["patches"][p]
        except KeyError:
            raise Refusal("incomplete-fixture-readback") from None
        raw = []
        for rev in (subject.base, subject.head):
            f = (root / rev / p).resolve(strict=True)
            if not f.is_relative_to(root) or not f.is_file() or f.stat().st_size > scanner.MAX_BYTES:
                raise Refusal("source-bound")
            raw.append(f.read_bytes())
        files.append(BoundFile(p, base_blob, head_blob, *raw, patch))
    return Snapshot(subject, tuple(receipt["manifest"]), tuple(files)), paths
