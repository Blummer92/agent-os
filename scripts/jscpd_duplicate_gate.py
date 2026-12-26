"""Block verified new production duplication in one exact change (#4484).

Scans the exact base and head trees with the scanner, production profile, balanced
thresholds and mode of ``jscpd_advisory`` and compares them with its
``compare_baseline``. Three outcomes, and only the first one exits 0:

* ``pass``          -- both scans are complete and no pair is verified as new;
* ``fail``          -- at least one verified new production pair;
* ``not-qualified`` -- evidence is missing, incomplete, stale or incompatible.

A signature that is absent from the base is not yet new duplication: moving or
renaming a file, or editing next to an old clone, also changes signatures. Such a
pair is ``carried`` only if the base tree already held the text of both sides at
least as many times as the head tree does. Every other pair is new. There is no
allowlist, and historical pairs stay visible in the uploaded reports.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

if __package__:
    from . import jscpd_advisory as advisory
    from .advisory_evidence_guard import (
        PASSING,
        classify,
        escape_workflow_command_value,
    )
else:
    import jscpd_advisory as advisory
    from advisory_evidence_guard import PASSING, classify, escape_workflow_command_value

SCHEMA = "agent-os-duplicate-gate/1"
PROFILE = "production"
# Pinned here as well as in the profile file: raising the profile's numbers makes
# the evidence unqualified instead of silently relaxing this gate.
THRESHOLDS = {
    "balanced": {"min_lines": 5, "min_tokens": 40},
    "sensitive": {"min_lines": 3, "min_tokens": 25},
}
# The repaired engine is qualified in strict mode only (scripts/jscpd-repair/README.md).
MODE = "strict"
POLICY_PATHS = (
    "scripts/jscpd-repair",
    "scripts/jscpd-advisory-profiles.json",
    "scripts/jscpd_advisory.py",
    "scripts/jscpd_duplicate_gate.py",
    "scripts/advisory_evidence_guard.py",
    "scripts/agent_os_ci_source_inventory.py",
)
_SIDES = ("firstFile", "secondFile")
# Inventory outcomes of a file that the production profile did select.
_SELECTED = frozenset(
    {
        "eligible",
        "empty-source",
        "below-engine-minimum-lines",
        "unsupported-encoding",
        "unsupported-binary",
    }
)
_SHA = re.compile(r"[0-9a-f]{40}")


class NotQualified(ValueError):
    """A stable reason why this evidence cannot support any verdict."""


def _git(root: Path, *args: str) -> str:
    try:
        return advisory._git(root, *args).decode("utf-8").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise NotQualified(f"git-{args[0]}-failed") from None


def resolve_base(root: Path, head: str, base: str) -> str:
    """The commit this change started from.

    The tip of the target branch can hold work the head has never seen; only the
    merge base attributes duplication to the change itself. A head that is already
    contained in the target branch is compared with its own first parent.
    """
    if (
        not _SHA.fullmatch(head)
        or _git(root, "rev-parse", "--verify", "HEAD^{commit}") != head
    ):
        raise NotQualified("checkout-is-not-the-exact-head")
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        raise NotQualified("checkout-is-not-clean")
    start = _git(
        root,
        "merge-base",
        _git(root, "rev-parse", "--verify", f"{base}^{{commit}}"),
        head,
    )
    return (
        _git(root, "rev-parse", "--verify", "HEAD^1^{commit}")
        if start == head
        else start
    )


def load_evidence(
    directory: Path, sha: str, sensitivity: str
) -> tuple[dict, dict, str]:
    """Read back one side's published files; never trust the producer's return value."""
    state, detail = classify("jscpd", directory / "jscpd-advisory.json", sha)
    if state not in PASSING:
        raise NotQualified(f"{state}: {detail}")
    try:
        receipt = json.loads((directory / "jscpd-advisory.json").read_bytes())
        raw = (directory / "raw/jscpd-report.json").read_bytes()
        report = json.loads(raw)
        expected = {
            "profile": PROFILE,
            "thresholds": THRESHOLDS[sensitivity],
            "mode": MODE,
            "version": advisory.VERSION,
        }
        if any(
            source.get(key) != value
            for source in (receipt, report)
            for key, value in expected.items()
        ):
            raise NotQualified("evidence-policy-mismatch")
        digest = hashlib.sha256(raw).hexdigest()
        if (
            receipt["full_report_sha256"] != digest
            or report["head_sha"] != sha
            or len(report["duplicates"]) != receipt["candidate_count"]
            or hashlib.sha256(
                (directory / "raw/source-inventory.json").read_bytes()
            ).hexdigest()
            != receipt["source_inventory_sha256"]
        ):
            raise NotQualified("evidence-digest-or-identity-mismatch")
    except NotQualified:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise NotQualified("evidence-unreadable") from None
    return receipt, report, digest


def _corpus(root: Path, directory: Path) -> tuple[bytes, dict[str, list[bytes]]]:
    """Every scanned source as whole lines, bound to the blobs that were scanned."""
    files = {}
    entries = json.loads((directory / "raw/source-inventory.json").read_bytes())[
        "entries"
    ]
    for entry in entries:
        if entry["reason"] == "eligible":
            data = (root / entry["path"]).read_bytes()
            if advisory._blob(data) != entry["blob"]:
                raise NotQualified("source-changed-after-scan")
            files[entry["path"]] = data
    # A NUL never occurs in a scanned text file, so no match can span two files.
    joined = b"\0".join(b"\n" + data + b"\n" for data in files.values())
    return joined, {path: data.split(b"\n") for path, data in files.items()}


def _occurrences(corpus: bytes, lines: bytes) -> int:
    needle, count, at = b"\n" + lines + b"\n", 0, -1
    while (at := corpus.find(needle, at + 1)) >= 0:
        count += 1
    return count


def _own_lines(lines: dict[str, list[bytes]], row: dict) -> list[bytes]:
    """The text of both sides, without an outer line that the sides do not share.

    A native span can begin or end in the middle of a line. Such a line differs
    between the sides and holds neighbouring code, so only then is it left out. A
    shared outer line is part of the clone and always counts.
    """
    texts = []
    for side in _SIDES:
        spot = row[side]
        text = lines[spot["name"]][spot["start"] - 1 : spot["end"]]
        if hashlib.sha256(b"\n".join(text)).hexdigest() != spot["span_sha256"]:
            raise NotQualified("clone-text-does-not-match-its-digest")
        texts.append(text)
    first = int(texts[0][0] != texts[1][0])
    last = int(texts[0][-1] != texts[1][-1])
    return [b"\n".join(text[first : len(text) - last]) for text in texts]


def _require_whole_population(head_dir: Path, base_dir: Path) -> None:
    """A source this change adds or edits must have been scanned, not skipped as unreadable."""

    def unreadable(directory: Path) -> list[dict]:
        entries = json.loads((directory / "raw/source-inventory.json").read_bytes())[
            "entries"
        ]
        return [
            entry for entry in entries if entry["reason"].startswith("unsupported-")
        ]

    before = Counter(entry["blob"] for entry in unreadable(base_dir))
    after = unreadable(head_dir)
    copies = Counter(entry["blob"] for entry in after)
    added = sorted(
        entry["path"]
        for entry in after
        if copies[entry["blob"]] > before[entry["blob"]]
    )
    if added:
        raise NotQualified(f"production-source-cannot-be-scanned: {added[0]}")


_BASE_POLICY = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import jscpd_advisory as policy
config = policy._load_config(policy.PROFILES.read_bytes())
files = policy.discover(Path(sys.argv[2]), sys.argv[3]).files
print(json.dumps({f.path: f.blob for f in files if policy.classify(f, "production", config)[0]}))
"""


def _require_no_policy_escape(
    root: Path, head: str, head_dir: Path, base_root: Path, base_dir: Path
) -> None:
    """A change may not edit the policy to hide a source that it also adds or edits."""
    try:
        done = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                _BASE_POLICY,
                str(base_root / "scripts"),
                str(root),
                head,
            ],
            capture_output=True,
            timeout=120,
            check=True,
        )
        expected = json.loads(done.stdout)
        entries = {
            side: json.loads((directory / "raw/source-inventory.json").read_bytes())[
                "entries"
            ]
            for side, directory in (("head", head_dir), ("base", base_dir))
        }
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise NotQualified("base-policy-unreadable") from None
    selected = {
        entry["path"]
        for entry in entries["head"]
        if entry["profile"] == PROFILE and entry["reason"] in _SELECTED
    }
    before = {(entry["path"], entry["blob"]) for entry in entries["base"]}
    hidden = sorted(
        path
        for path, blob in expected.items()
        if path not in selected and (path, blob) not in before
    )
    if hidden:
        raise NotQualified(f"policy-change-hides-changed-source: {hidden[0]}")


def compare(
    head_root: Path,
    head_dir: Path,
    head: str,
    base_root: Path,
    base_dir: Path,
    base: str,
    sensitivity: str = "balanced",
) -> dict:
    """Qualify both sides, then split unmatched head pairs into new and carried."""
    _, base_report, base_digest = load_evidence(base_dir, base, sensitivity)
    _, head_report, head_digest = load_evidence(head_dir, head, sensitivity)
    counts = advisory.compare_baseline(
        head_report, base_dir / "raw/jscpd-report.json", base, base_digest
    )
    if counts["status"] != "compared":
        raise NotQualified(f"baseline-{counts['status']}")
    known = Counter(map(advisory.pair_signature, base_report["duplicates"]))
    unmatched = []
    for row in head_report["duplicates"]:
        signature = advisory.pair_signature(row)
        if known[signature]:
            known[signature] -= 1
        else:
            unmatched.append(row)
    if len(unmatched) != counts["new_pairs"]:
        raise NotQualified("pair-accounting-mismatch")
    new, carried = [], []
    if unmatched:
        try:
            before, _ = _corpus(base_root, base_dir)
            after, lines = _corpus(head_root, head_dir)
            for row in unmatched:
                texts = _own_lines(lines, row)
                old = all(
                    text.strip()
                    and _occurrences(before, text) >= _occurrences(after, text)
                    for text in texts
                )
                (carried if old else new).append(row)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, NotQualified):
                raise
            raise NotQualified("source-readback-failed") from None
    return {
        "verdict": "fail" if new else "pass",
        "head_report_sha256": head_digest,
        "base_report_sha256": base_digest,
        "base_pairs": len(base_report["duplicates"]),
        "head_pairs": len(head_report["duplicates"]),
        "embedded_expression_matches": head_report.get(
            "embedded_expression_matches", []
        ),
        "unmatched_pairs": counts["new_pairs"],
        "retained_pairs": counts["retained_pairs"],
        "removed_or_changed_pairs": counts["removed_or_changed_pairs"],
        "new_pairs": new,
        "carried_pairs": carried,
    }


def run(
    root: Path,
    output: Path,
    *,
    head: str,
    base: str,
    executable: str,
    sensitivity: str = "balanced",
) -> dict:
    """Produce both scans and one machine-readable delta, including on refusal."""
    started = monotonic()
    result = {
        "schema": SCHEMA,
        "verdict": "not-qualified",
        "head_sha": head,
        "requested_base": base,
        "base_sha": None,
        "profile": PROFILE,
        "sensitivity": sensitivity,
        "mode": MODE,
        "thresholds": THRESHOLDS[sensitivity],
        "new_pairs": [],
        "carried_pairs": [],
    }
    try:
        output.mkdir(parents=True)
        result["base_sha"] = start = resolve_base(root, head, base)
        result["policy_changed_paths"] = _git(
            root,
            "diff",
            "--name-only",
            "--no-renames",
            start,
            head,
            "--",
            *POLICY_PATHS,
        ).splitlines()
        with TemporaryDirectory(prefix="jscpd-duplicate-gate-") as temp:
            base_root = Path(temp) / "base"
            _git(root, "worktree", "add", "--quiet", "--detach", str(base_root), start)
            try:
                for side, tree, sha in (
                    ("base", base_root, start),
                    ("head", root, head),
                ):
                    scan = advisory.scan(
                        tree,
                        output / side,
                        sha=sha,
                        profile=PROFILE,
                        sensitivity=sensitivity,
                        executable=executable,
                        mode=MODE,
                    )
                    result[f"{side}_scan"] = {
                        key: scan.get(key)
                        for key in (
                            "status",
                            "detail",
                            "scan_status",
                            "eligible_files",
                            "scanned_files",
                            "candidate_count",
                            "invalid_candidate_count",
                            "elapsed_seconds",
                            "children_peak_rss",
                        )
                    }
                result.update(
                    compare(
                        root,
                        output / "head",
                        head,
                        base_root,
                        output / "base",
                        start,
                        sensitivity,
                    )
                )
                _require_whole_population(output / "head", output / "base")
                if any(
                    path.endswith((".json", ".py"))
                    for path in result["policy_changed_paths"]
                ):
                    _require_no_policy_escape(
                        root, head, output / "head", base_root, output / "base"
                    )
            finally:
                _git(root, "worktree", "remove", "--force", str(base_root))
    except NotQualified as exc:
        result.update(verdict="not-qualified", reason=str(exc))
    except OSError:
        result.update(verdict="not-qualified", reason="output-or-worktree-unavailable")
    result["elapsed_seconds"] = round(monotonic() - started, 2)
    return result


def _place(spot: dict) -> str:
    return f"{spot['name']}:{spot['start']}-{spot['end']}"


def _options(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    needed = {
        "root": "checkout of the exact head",
        "head": "full SHA the checkout must be at",
        "base": "target branch commit; the merge base is what gets scanned",
        "executable": "the repaired jscpd build",
        "output": "new directory for the evidence",
    }
    for name, meaning in needed.items():
        parser.add_argument(f"--{name}", required=True, help=meaning)
    parser.add_argument("--sensitivity", choices=sorted(THRESHOLDS), default="balanced")
    return parser.parse_args(argv)


def summary(result: dict) -> str:
    lines = [
        f"# Duplicate-code gate: {result['verdict']}",
        "",
        f"- Head `{result['head_sha']}`, base `{result['base_sha']}`",
        f"- Policy: {PROFILE}, {result['sensitivity']} {result['thresholds']}, {MODE} mode",
    ]
    if "reason" in result:
        lines.append(f"- Evidence is not qualified: {result['reason']}")
    if "head_pairs" in result:
        lines.append(
            f"- Pairs: {result['base_pairs']} at base, {result['head_pairs']} at head, "
            f"{len(result['new_pairs'])} new, {len(result['carried_pairs'])} moved or re-cut"
        )
    if result.get("embedded_expression_matches"):
        lines.append(
            f"- JSX expression matches across different markup (listed, not judged): "
            f"{len(result['embedded_expression_matches'])}"
        )
    if result.get("policy_changed_paths"):
        lines.append(
            "- This change edits the gate's own policy: "
            + ", ".join(result["policy_changed_paths"])
        )
    lines += [
        f"- NEW ({row['lines']} lines): {' = '.join(_place(row[side]) for side in _SIDES)}"
        for row in result["new_pairs"][:50]
    ]
    return "\n".join(lines) + "\n"


EXIT = {"pass": 0, "fail": 1, "not-qualified": 2}


def main(argv: list[str] | None = None) -> int:
    args = _options(argv)
    output = Path(args.output).absolute()
    result = run(
        Path(args.root).resolve(),
        output,
        head=args.head,
        base=args.base,
        executable=args.executable,
        sensitivity=args.sensitivity,
    )
    text = summary(result)
    print(text)
    try:
        advisory._atomic_json(output / "duplicate-delta.json", result)
        advisory._atomic_write(
            output / "duplicate-delta.md", lambda stream: stream.write(text)
        )
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(
                os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8"
            ) as stream:
                stream.write(text)
    except OSError:
        print("::error::duplicate-code evidence could not be written", file=sys.stderr)
        return EXIT["not-qualified"]
    if result.get("policy_changed_paths"):
        print(
            "::warning::This change edits the duplicate-code gate's own policy; review those files."
        )
    for row in result["new_pairs"][:20]:
        detail = " duplicates ".join(_place(row[side]) for side in _SIDES)
        print(
            f"::error::{escape_workflow_command_value('New production duplication: ' + detail)}"
        )
    if "reason" in result:
        print(
            f"::error::{escape_workflow_command_value('Duplicate-code gate not qualified: ' + result['reason'])}"
        )
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
