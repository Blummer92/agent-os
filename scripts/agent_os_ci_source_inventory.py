"""Immutable first-party source inventory shared by report-only analyzers."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

_RECEIPT_SCHEMA = "agent-os-ci-source-policy/1"
_POLICY_VERSION = "agent-os-ci-source-policy/2"
_HEX = re.compile(r"[0-9a-f]{40}")
_LANG = {
    ".py": "python",
    ".pyi": "python",
    ".pyw": "python",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".gs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".css": "css",
    ".html": "html",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".json": "json",
    ".ini": "ini",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".rb": "ruby",
    ".sql": "sql",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".cs": "csharp",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
    ".ps1": "powershell",
    ".xml": "xml",
    ".ipynb": "notebook",
}
_CONFIG = frozenset({"yaml", "json", "toml", "ini", "dockerfile", "xml"})
_TEST_PARTS = frozenset({"test", "tests", "e2e", "07_Agent_Tests"})
_FIXTURE_PARTS = frozenset({"fixtures", "fixture"})
_REVIEW_ROOTS = frozenset(
    {
        "00_Governance",
        "01_Shared_Standards",
        "02_Agent_Overlays",
        "03_Templates",
        "05_Examples",
        "05_Roadmap",
        "06_Archive",
        "docs",
    }
)
_NONOWNED_PARTS = frozenset(
    {
        "node_modules",
        "vendor",
        "vendored",
        "third_party",
        "site-packages",
        ".venv",
        "venv",
        "build",
        "dist",
        "__pycache__",
        ".ruff_cache",
        ".mypy_cache",
        "generated",
        "snapshots",
        "proposed_changes",
        "reports",
    }
)
_LOCK_FILES = frozenset(
    {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock"}
)
_WRAPPERS = frozenset({".githooks/pre-push", "scripts/erg2-validate"})
_PILOT_DUPLICATE = (
    "scripts/agent_os_issue_acceptance/",
    "08_Tooling/agent-os-execution-service/src/",
)
_PILOT_QUALITY = "08_Tooling/visual-asset-intake/src/visual_asset_intake/"
_ANALYZERS = {
    "jscpd": (".github/workflows/agent-os-validation.yml#jscpd-advisory", "advisory"),
    "pyan3": (".github/workflows/agent-os-validation.yml#pyan3-advisory", "advisory"),
    "black": (
        ".github/workflows/agent-os-validation.yml#python-quality-advisory",
        "advisory",
    ),
    "black-local-pilot": (
        ".github/workflows/agent-os-validation.yml#python-quality-advisory",
        "advisory",
    ),
    "black-required-intake": (
        "scripts/ci-local.sh#black-formatting",
        "validation-gate",
    ),
    "black-advisory-baseline": (
        "scripts/agent_os_ci_black_baseline.py#main",
        "advisory",
    ),
    "mypy": (
        ".github/workflows/agent-os-validation.yml#python-quality-advisory",
        "advisory",
    ),
    "vulture": (
        ".github/workflows/agent-os-validation.yml#python-quality-advisory",
        "advisory",
    ),
    "ruff": ("scripts/validate-all.sh#Ruff-lint", "validation-gate"),
}


def policy_sha256() -> str:
    """Fingerprints rule inputs; bump policy version for rule-logic changes."""
    payload = {
        "version": _POLICY_VERSION,
        "languages": _LANG,
        "configuration": sorted(_CONFIG),
        "test_parts": sorted(_TEST_PARTS),
        "fixture_parts": sorted(_FIXTURE_PARTS),
        "review_roots": sorted(_REVIEW_ROOTS),
        "nonowned_parts": sorted(_NONOWNED_PARTS),
        "lock_files": sorted(_LOCK_FILES),
        "wrappers": sorted(_WRAPPERS),
        "duplicate_pilot": _PILOT_DUPLICATE,
        "quality_pilot": _PILOT_QUALITY,
        "analyzers": _ANALYZERS,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Source:
    path: str
    component: str
    blob: str
    size: int | None
    mode: str
    language: str | None
    profile: str
    reason: str


@dataclass(frozen=True)
class Inventory:
    head_sha: str
    tree_sha: str
    files: tuple[Source, ...]

    def select(self, profile: str, language: str | None = None) -> tuple[Source, ...]:
        if profile not in {
            "production",
            "test",
            "configuration",
            "excluded",
            "review",
            "non-source",
        }:
            raise ValueError("unknown-profile")
        return tuple(
            item
            for item in self.files
            if item.profile == profile
            and (language is None or item.language == language)
        )


class _GitInventoryError(ValueError):
    def __init__(self, stderr: bytes):
        super().__init__("git-source-inventory-unavailable")
        self.diagnostic = (
            "".join(
                c if c.isprintable() or c in "\t\n" else " "
                for c in stderr[:2048].decode(errors="replace")
            )
            .encode()[:2048]
            .decode(errors="ignore")
        )


def _git(root: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        LC_ALL="C",
    )
    try:
        return subprocess.check_output(
            ["git", "-C", str(root), *args],
            env=env,
            timeout=20,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _GitInventoryError(getattr(exc, "stderr", None) or b"") from exc


def _profile(path: str, mode: str) -> tuple[str | None, str, str]:
    p = PurePosixPath(path)
    parents = set(p.parts[:-1])
    language = _LANG.get(p.suffix.lower())
    if p.name == "Dockerfile" or p.name.startswith("Dockerfile."):
        language = "dockerfile"
    if path in _WRAPPERS or (
        path.startswith("08_Tooling/agent-os-execution-service/scripts/")
        and not p.suffix
    ):
        language = "bash"
    if mode not in {"100644", "100755"}:
        return language, "excluded", "symlink-gitlink-or-special-mode"
    if (
        p.name in _LOCK_FILES
        or parents & _NONOWNED_PARTS
        or p.name.endswith((".min.js", ".min.css"))
    ):
        return language, "excluded", "dependency-generated-vendor-cache-lock-or-output"
    if (
        p.parts[0] in _REVIEW_ROOTS
        or parents & {"samples", "examples", "templates"}
        or p.name.endswith((".example.yaml", ".example.yml"))
    ):
        return (
            language,
            "excluded",
            "documentation-reference-example-template-or-archive",
        )
    if not language:
        return (
            (None, "review", "unclassified-executable")
            if mode == "100755"
            else (None, "non-source", "no-known-analyzer-format")
        )
    if language == "notebook":
        return language, "review", "notebook-analysis-not-qualified"
    code_test_name = (
        p.stem.startswith("test_")
        or p.stem.endswith("_test")
        or p.name == "conftest.py"
    )
    js_test_name = language in {"javascript", "typescript", "jsx", "tsx"} and bool(
        re.search(r"([._-](test|spec)|Test)$", p.stem)
    )
    fixture_scope = bool(parents & _FIXTURE_PARTS) and "src" not in parents
    is_test = (
        bool(parents & _TEST_PARTS) or fixture_scope or code_test_name or js_test_name
    )
    if is_test:
        if (
            language in _CONFIG
            or language in {"html", "css"}
            or ("fixtures" in parents and parents & {"repositories", "prompts"})
        ):
            return language, "excluded", "static-test-fixture-or-synthetic-repository"
        return language, "test", "maintained-test-or-test-support"
    if language in _CONFIG:
        if p.name == "pyproject.toml":
            return (
                language,
                "configuration",
                "package-metadata-data-schema-or-unqualified-configuration",
            )
        if (
            path.startswith(
                (".github/workflows/", ".github/actions/", ".github/labeler/")
            )
            or (
                p.name
                in {
                    "dependabot.yml",
                    ".pre-commit-config.yaml",
                    ".coderabbit.yaml",
                    "validation_profiles.yml",
                }
            )
            or p.name.startswith("cloudbuild")
            or language == "dockerfile"
            or (language == "yaml" and parents & {"config", "04_Registry"})
        ):
            return (
                language,
                "configuration",
                "maintained-ci-automation-or-governance-configuration",
            )
        return (
            language,
            "excluded",
            "package-metadata-data-schema-or-unqualified-configuration",
        )
    return language, "production", "maintained-implementation-or-automation"


def classify_source_path(path: str, git_mode: str) -> tuple[str | None, str, str]:
    """Classify a validated Git-relative path and its independently observed mode."""
    return _profile(path, git_mode)


def _component(path: str) -> str:
    p = PurePosixPath(path)
    if len(p.parts) == 1:
        return "(root)"
    if (
        p.parts[0] in {"08_Tooling", "src", "scripts", ".github", "tests"}
        and len(p.parts) > 2
    ):
        return "/".join(p.parts[:2])
    return p.parts[0]


def discover(root: Path, revision: str = "HEAD") -> Inventory:
    """Discover committed paths once. A newly tracked source is classified even in a new directory."""
    if not isinstance(revision, str) or (
        revision != "HEAD" and not _HEX.fullmatch(revision)
    ):
        raise ValueError("invalid-source-revision")
    head = (
        _git(root, "rev-parse", "--verify", f"{revision}^{{commit}}")
        .strip()
        .decode("ascii")
    )
    tree = (
        _git(root, "rev-parse", "--verify", f"{head}^{{tree}}").strip().decode("ascii")
    )
    if not _HEX.fullmatch(head) or not _HEX.fullmatch(tree):
        raise ValueError("invalid-source-object-id")
    seen: set[str] = set()
    items = []
    raw = _git(root, "ls-tree", "-r", "-z", "-l", head)
    if raw and not raw.endswith(b"\0"):
        raise ValueError("incomplete-source-tree")
    for line in raw.split(b"\0")[:-1]:
        try:
            meta, name = line.split(b"\t", 1)
            mode, kind, blob, size = meta.decode("ascii").split()
            path = name.decode("utf-8")
        except (UnicodeError, ValueError) as exc:
            raise ValueError("unreadable-source-tree-entry") from exc
        if (
            not path
            or path in seen
            or path.startswith("/")
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in path)
            or not _HEX.fullmatch(blob)
            or kind not in {"blob", "commit"}
            or not (size in {"-", "BAD"} or re.fullmatch("[0-9]+", size))
        ):
            raise ValueError("invalid-source-tree-entry")
        seen.add(path)
        language, profile, reason = classify_source_path(path, mode)
        items.append(
            Source(
                path,
                _component(path),
                blob,
                int(size) if size not in {"-", "BAD"} else None,
                mode,
                language,
                profile,
                reason,
            )
        )
    return Inventory(head, tree, tuple(sorted(items, key=lambda item: item.path)))


def python_sources(
    root: Path,
    revision: str = "HEAD",
    profiles: tuple[str, ...] = ("production", "test"),
) -> tuple[str, ...]:
    inv = discover(root, revision)
    return tuple(
        item.path
        for item in inv.files
        if item.language == "python" and item.profile in profiles
    )


def current_coverage(item: Source, analyzer: str) -> dict[str, str]:
    """Intended workflow selection only, not evidence the tool actually executed."""
    workflow, effect = _ANALYZERS[analyzer]
    p = item.path
    eligible_python = item.language == "python" and item.profile in {
        "production",
        "test",
    }
    if analyzer in {"jscpd", "pyan3"}:
        inside = p.startswith(_PILOT_DUPLICATE) and item.profile == "production"
        active = inside and (analyzer == "jscpd" or p.endswith(".py"))
        reason = (
            "documented-two-directory-pilot"
            if active
            else "outside-pilot-path-or-format"
        )
    elif analyzer == "black-advisory-baseline":
        active = eligible_python
        reason = (
            "repository-black-baseline-eligible-execution-not-verified"
            if active
            else "outside-black-baseline-format-or-role"
        )
    elif analyzer in {
        "black",
        "black-local-pilot",
        "black-required-intake",
        "mypy",
        "vulture",
    }:
        active = eligible_python and p.startswith(_PILOT_QUALITY) and p.endswith(".py")
        reason = (
            "tracked-intake-package-pilot" if active else "outside-intake-package-pilot"
        )
    else:
        active = eligible_python and not p.startswith(("03_Templates/", "06_Archive/"))
        reason = (
            "repository-lint-policy-eligible-execution-not-verified"
            if active
            else "format-or-root-ruff-policy"
        )
    if analyzer in {"jscpd", "pyan3"}:
        consumption = "advisory-guard-health-receipt-and-separate-shadow-consumer"
    elif analyzer == "black-advisory-baseline":
        consumption = "local-advisory-black-baseline-no-aggregate-dependency"
    elif analyzer in {"black", "black-local-pilot", "mypy", "vulture"}:
        consumption = "python-quality-artifact-only-no-aggregate-dependency"
    else:
        consumption = "existing-aggregate-validation-no-coverage-expansion"
    return {
        "selection": "intended" if active else "not-selected",
        "reason": reason,
        "workflow": workflow,
        "effect": effect,
        "consumption": consumption,
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--revision", default="HEAD")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--omit-file-coverage",
        action="store_true",
        help="Keep source identities; omit the per-file current analyzer map.",
    )
    args = p.parse_args()
    receipt = {
        "schema": _RECEIPT_SCHEMA,
        "authority": "report-only",
        "policy_version": _POLICY_VERSION,
        "policy_sha256": policy_sha256(),
        "requested_revision": args.revision,
        "status": "error",
        "head_sha": None,
        "tree_sha": None,
        "files": [],
        "reason_code": None,
        "diagnostic": None,
        "file_coverage_included": not args.omit_file_coverage,
    }
    try:
        with args.output.open("x", encoding="utf-8") as stream:
            try:
                inv = discover(args.root, args.revision)
                receipt.update(
                    status="ok",
                    head_sha=inv.head_sha,
                    tree_sha=inv.tree_sha,
                    files=[
                        (
                            asdict(x)
                            if args.omit_file_coverage
                            else dict(
                                asdict(x),
                                current={a: current_coverage(x, a) for a in _ANALYZERS},
                            )
                        )
                        for x in inv.files
                    ],
                )
            except (ValueError, OSError) as exc:
                receipt["reason_code"] = (
                    str(exc) if isinstance(exc, ValueError) else "input-unverified"
                )
                receipt["diagnostic"] = getattr(exc, "diagnostic", None) or None
            json.dump(
                receipt,
                stream,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
            stream.write("\n")
    except FileExistsError:
        receipt["reason_code"] = "output-exists"
    except OSError:
        receipt.update(
            status="error",
            reason_code="output-unwritable",
            head_sha=None,
            tree_sha=None,
            files=[],
        )
    if receipt["status"] == "error":
        print(json.dumps(receipt, sort_keys=True), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
