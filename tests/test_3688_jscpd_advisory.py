"""Offline compatibility tests for the original #3688 default advisory lane."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.jscpd_advisory import SCOPE, VERSION, scan


@pytest.fixture
def pilot(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    for path in (*SCOPE, "outside_pilot", SCOPE[0] + "/tests"):
        f = root / path / "module.py"
        f.parent.mkdir(parents=True)
        f.write_text("".join(f"item_{i} = {i}\n" for i in range(12)), encoding="utf-8")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=QA", "-c", "user.email=qa@example.test", "commit", "-qm", "tracked pilot")
    return root, git("rev-parse", "HEAD"), tmp_path / "output"


def _fake_npx(tmp_path: Path, *, clones: int = 0, exits: int = 0, coverage: bool = True) -> str:
    """Exercise the real runner subprocess without installing or claiming native jscpd."""
    path = tmp_path / "fake-npx"
    path.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        f"assert args[:2] == ['--yes', 'jscpd@{VERSION}']\n"
        "if args[2:] == ['--version']:\n"
        f"    print({VERSION!r})\n"
        "    raise SystemExit(0)\n"
        f"if {exits}:\n"
        f"    raise SystemExit({exits})\n"
        "paths = sorted(str(x) for x in Path(args[2]).glob('*.py'))\n"
        "assert len(paths) == 2, paths\n"
        "assert '--threshold' not in args\n"
        "assert args[args.index('--min-lines') + 1] == '8'\n"
        "assert args[args.index('--min-tokens') + 1] == '60'\n"
        "report = {'duplicates': [{'format': 'python', 'lines': 9,\n"
        "                          'firstFile': {'name': paths[0], 'start': 1, 'end': 9},\n"
        "                          'secondFile': {'name': paths[1], 'start': 1, 'end': 9}}\n"
        f"                         for _ in range({clones})]}}\n"
        f"if {coverage}:\n"
        "    report['statistics'] = {'formats': {'python': {'sources': {\n"
        "        p: {'lines': 12, 'tokens': 75} for p in paths}}}, 'total': {\n"
        f"        'sources': 2, 'clones': {clones}, 'lines': 24, 'tokens': 150,\n"
        f"        'duplicatedLines': {9 if clones else 0}, 'duplicatedTokens': {75 if clones else 0}}}}}\n"
        "out = Path(args[args.index('--output') + 1])\n"
        "out.mkdir()\n"
        "(out / 'jscpd-report.json').write_text(json.dumps(report), encoding='utf-8')\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return str(path)


def test_success_and_clone_evidence(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, clones=1))
    assert result["status"] == "ok"
    assert result["scope"] == list(SCOPE)
    assert result["candidate_count"] == 1
    assert result["head_sha"] == head
    saved = json.loads((output / "jscpd-advisory.json").read_text())
    row = saved["candidates"][0]
    endpoints = {row[key]["name"] for key in ("firstFile", "secondFile")}
    assert endpoints == {path + "/module.py" for path in SCOPE}


def test_clean_report(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path))
    assert result["status"] == "ok"
    assert result["candidate_count"] == 0
    assert result["scanned_files"] == 2


def test_clean_needs_native_coverage(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, coverage=False))
    assert result["status"] == "scanner-error"
    assert result["detail"] == "missing-native-coverage"


def test_missing_binary_is_reported_not_fatal(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=str(tmp_path / "not-present"))
    assert result["status"] == "scanner-error"
    assert result["detail"] == "scanner-executable-missing"
    assert (output / "jscpd-advisory.md").exists()


def test_nonzero_exit_is_scanner_error(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, exits=1))
    assert result["status"] == "scanner-error"
    assert result["scanner_returncode"] == 1


def test_truncates_large_candidate_set(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, clones=105))
    assert result["truncated"]
    assert result["candidate_count"] == 105
    assert len(result["candidates"]) == 100
    assert result["raw_full"]
    raw = json.loads((output / "raw" / "jscpd-report.json").read_text())
    assert len(raw["duplicates"]) == 105
