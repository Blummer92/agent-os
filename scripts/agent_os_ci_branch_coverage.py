"""Validate the aggregate's bounded branch-coverage reports and emit a receipt."""
import argparse
import csv
from fractions import Fraction
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import re
from pathlib import Path

SCOPE = Path(__file__).with_name("ci-coverage-suites.tsv")


def load_scope():
    return load_scope_with_digest()[0]


def load_scope_with_digest():
    """Load canonical suite mappings and the digest of those exact input bytes."""
    data = _read_regular(SCOPE, MAX_MANIFEST_BYTES)
    packages = {}
    for line in data.decode("utf-8").splitlines():
        suite, package, display = line.split("\t")
        if (suite in packages or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", suite)
                or not re.fullmatch(r"[a-z][a-z0-9_]*", package)
                or display not in {"term", "term-missing"}):
            raise ValueError("invalid coverage scope")
        packages[suite] = package
    if not packages:
        raise ValueError("empty coverage scope")
    return packages, hashlib.sha256(data).hexdigest()


FLOOR = 80
KEYS = ("covered_lines", "num_statements", "covered_branches", "num_branches")
MAX_REPORT_BYTES = 20 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
_TOOL_VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}")


def _read_regular(path, cap):
    observed = path.lstat()
    if not stat.S_ISREG(observed.st_mode) or observed.st_size > cap:
        raise ValueError("not a bounded regular evidence file")
    # Nonblocking/no-follow flags protect the final component if the file
    # changes between lstat and open. fstat verifies the actual read handle.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_size > cap
            or (opened.st_dev, opened.st_ino) != (observed.st_dev, observed.st_ino)
        ):
            raise ValueError("changed or oversized evidence file")
        data = handle.read(cap + 1)
    if len(data) > cap:
        raise ValueError("oversized evidence file")
    return data


def _checkout_matches(root, head):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(LC_ALL="C", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")

    def git(*args):
        return subprocess.check_output(
            ["git", "--no-pager", "-C", str(root), *args],
            env=env, stderr=subprocess.DEVNULL, timeout=10,
        ).removesuffix(b"\n")

    try:
        return (
            git("rev-parse", "--verify", "HEAD") == head.encode("ascii")
            and Path(os.fsdecode(git("rev-parse", "--path-format=absolute", "--show-toplevel"))) == root
        )
    except (OSError, subprocess.SubprocessError):
        return False


def _counts(summary):
    if not isinstance(summary, dict):
        raise ValueError
    counts = tuple(summary.get(key) for key in KEYS)
    if any(type(n) is not int or n < 0 for n in counts):
        raise ValueError
    if counts[0] > counts[1] or counts[2] > counts[3]:
        raise ValueError
    return counts


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _raise_walk_error(error):
    raise error


class _SourceError(ValueError):
    """A bounded source-inventory diagnostic suitable for a receipt."""


def _source_files(root, suite, package):
    source = root
    for part in ("08_Tooling", suite, "src", package):
        source /= part
        try:
            mode = source.lstat().st_mode
        except FileNotFoundError as exc:
            raise _SourceError("coverage-source-missing") from exc
        if stat.S_ISLNK(mode):
            raise _SourceError("coverage-source-symlink")
        if not stat.S_ISDIR(mode):
            raise _SourceError("coverage-source-invalid")
    project = root / "08_Tooling" / suite
    paths = set()
    # Unlike Path.rglob, onerror makes an unreadable subtree observable.
    for directory, children, files in os.walk(source, onerror=_raise_walk_error):
        for name in children + files:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise _SourceError("coverage-source-symlink")
            if name.endswith(".py") and not stat.S_ISDIR(mode):
                if not stat.S_ISREG(mode):
                    raise _SourceError("coverage-source-invalid")
                paths.add(path.relative_to(project).as_posix())
    if not paths:
        raise _SourceError("coverage-source-empty")
    return paths


def _report(reason=None, **fields):
    return {
        "status": "fail" if reason else "pass", "reason_code": reason,
        "covered": None, "total": None, "tool_version": None, "source_files": None,
        "report_sha256": None, "report_digest_match": None, "minimum_file": None,
        "missing_files": [], "extra_files": [],
        "missing_file_count": 0, "extra_file_count": 0, **fields,
    }


def measure_report(path, expected_files, *, floor=FLOOR, expected_tool_version=None):
    """Measure exact per-file reports; floor=None is the advisory path."""
    try:
        data = _read_regular(path, MAX_REPORT_BYTES)
        report = json.loads(data, object_pairs_hook=_unique_object)
        meta = report["meta"]
        version = meta["version"]
        if meta["branch_coverage"] is not True or not _TOOL_VERSION.fullmatch(version):
            raise ValueError
        if expected_tool_version is not None and version != expected_tool_version:
            return _report("coverage-report-tool-version-mismatch", tool_version=version)
        lines, statements, branches, branch_total = totals = _counts(report["totals"])
        if not statements or (floor is not None and not branch_total):
            raise ValueError
        raw = report["files"]
        if not isinstance(raw, dict) or not raw:
            raise ValueError
        if not expected_files or raw.keys() != expected_files:
            missing = sorted(expected_files - raw.keys())
            extra = sorted(raw.keys() - expected_files)
            return _report(
                "coverage-report-file-set-mismatch", missing_files=missing[:100],
                extra_files=extra[:100], missing_file_count=len(missing), extra_file_count=len(extra),
            )
        files = {name: _counts(item["summary"]) for name, item in raw.items()}
        if tuple(map(sum, zip(*files.values()))) != totals:
            raise ValueError
    except FileNotFoundError:
        return _report("coverage-report-missing")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return _report("coverage-report-invalid")

    covered, total = lines + branches, statements + branch_total
    measured = (
        (name, a + c, b + d) for name, (a, b, c, d) in files.items() if b + d
    )
    # Statements are required for a measured report, so at least one row
    # has opportunities. Compare exact ratios and break ties by file path.
    name, covered_min, total_min = min(measured, key=lambda f: (Fraction(f[1], f[2]), f[0]))
    return _report(
        "coverage-below-floor" if floor is not None and covered * 100 < floor * total else None,
        covered=covered, total=total, tool_version=version, source_files=len(expected_files),
        report_sha256=hashlib.sha256(data).hexdigest(),
        minimum_file={"path": name, "covered": covered_min, "total": total_min},
    )


# Preserve current direct callers while new users rely on the public contract.
_measure = measure_report


def _suite_report(root, directory, name, package, expected_tool_version):
    try:
        files = _source_files(root, name, package)
    except _SourceError as exc:
        return _report(str(exc))
    except (OSError, ValueError):
        return _report("coverage-report-invalid")
    return measure_report(directory / f"{name}.json", files, expected_tool_version=expected_tool_version)


def _manifest_fingerprints(scope):
    directory = os.environ.get("CI_JUNIT_DIR")
    if not directory:
        raise ValueError
    data = _read_regular(Path(directory) / "manifest.tsv", MAX_MANIFEST_BYTES)
    rows = csv.reader(data.decode("utf-8").splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE)
    columns = next(rows, [])
    if len(columns) != len(set(columns)):
        raise ValueError
    suite_col, digest_col = columns.index("suite_name"), columns.index("coverage_sha256")
    names = {f"08_Tooling/{name}": f"{name}.json" for name in scope}
    fingerprints = {}
    for row in rows:
        if len(row) != len(columns):
            raise ValueError
        name = names.get(row[suite_col])
        if name is None:
            continue
        digest = row[digest_col]
        if name in fingerprints or not re.fullmatch(r"[a-f0-9]{64}|missing", digest):
            raise ValueError
        fingerprints[name] = digest
    if set(fingerprints) != set(names.values()):
        raise ValueError
    return fingerprints, hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--validation-exit", metavar="0..255")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Git checkout root (default: current directory)")
    parser.add_argument("--expected-tool-version", metavar="X.Y.Z", help="Require exact coverage metadata version")
    args = parser.parse_args()
    raw_exit = args.validation_exit or ""
    validation_exit = int(raw_exit) if re.fullmatch(r"[0-9]{1,3}", raw_exit) else None
    if validation_exit is not None and validation_exit > 255:
        validation_exit = None
    head = os.environ.get("CI_JUNIT_HEAD_SHA", "")
    run = os.environ.get("CI_JUNIT_RUN_ID", "")
    attempt = os.environ.get("CI_JUNIT_RUN_ATTEMPT", "")
    try:
        root = args.root.resolve(strict=True)
    except (OSError, RuntimeError):
        root = None
    bound = bool(re.fullmatch(r"[a-f0-9]{40}", head) and all(
        re.fullmatch(r"[1-9][0-9]{0,19}", value) for value in (run, attempt)
    ) and root is not None and _checkout_matches(root, head))
    origin = os.environ.get("CI_COVERAGE_ORIGIN", "")
    expected_tool_version = args.expected_tool_version
    valid_version = expected_tool_version is None or _TOOL_VERSION.fullmatch(expected_tool_version)
    try:
        scope = load_scope()
    except (OSError, ValueError):
        scope = {}
    reports = {
        f"{name}.json": _suite_report(root, args.directory, name, package,
                                       expected_tool_version if valid_version else None)
        for name, package in scope.items()
    } if root is not None else {}
    manifest_sha256 = None
    reason = None
    if not scope:
        reason = "coverage-scope-invalid"
    elif origin not in {"", "local", "hosted"}:
        reason = "coverage-origin-invalid"
    elif not bound:
        reason = "coverage-run-binding-invalid"
    elif validation_exit is None:
        reason = "coverage-validation-exit-invalid"
    elif validation_exit:
        reason = "coverage-validation-failed"
    elif not valid_version:
        reason = "coverage-tool-version-invalid"
    else:
        try:
            fingerprints, manifest_sha256 = _manifest_fingerprints(scope)
        except (OSError, ValueError, csv.Error):
            reason = "coverage-manifest-invalid"
        else:
            for name, report in reports.items():
                digest = report["report_sha256"]
                if digest is not None:
                    matches = digest == fingerprints[name]
                    report["report_digest_match"] = matches
                    if not matches and report["status"] == "pass":
                        report.update(status="fail", reason_code="coverage-report-digest-mismatch")
            if any(report["status"] != "pass" for report in reports.values()):
                reason = "coverage-reports-failed"
    if reason is None and not _checkout_matches(root, head):
        bound = False
        reason = "coverage-run-binding-invalid"
    passed = reason is None
    receipt = {
        "schema": "agent-os-ci-branch-coverage/1", "status": "pass" if passed else "fail",
        "head_sha": head if bound else None, "run_id": int(run) if bound else None,
        "attempt": int(attempt) if bound else None, "floor": FLOOR, "reports": reports,
        "validation_exit": validation_exit, "manifest_sha256": manifest_sha256,
        "origin": (origin or "hosted") if origin in {"", "local", "hosted"} else None,
        "expected_tool_version": expected_tool_version if valid_version else None,
    }
    receipt["reason_code"] = reason
    try:
        args.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=args.directory, encoding="utf-8", delete=False
        ) as output:
            path = Path(output.name)
            try:
                output.write(json.dumps(receipt, sort_keys=True) + "\n")
                output.close()
                path.replace(args.directory / "coverage-receipt.json")
            finally:
                path.unlink(missing_ok=True)
    except OSError:
        # A volume that cannot be written cannot hold a receipt. Never
        # certify it; publish a bounded diagnostic to the job log instead.
        print(json.dumps({**receipt, "status": "fail", "reason_code": "coverage-receipt-unwritable"}))
        return 2
    print(json.dumps(receipt, sort_keys=True))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
