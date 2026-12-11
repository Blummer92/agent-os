"""Materialize fixed replay blobs from an already authorized Git object store.

No git fetch, no checkout, no source edits, no external diff/textconv command.
Supplied Git store must already contain every named object. Local Git hunks
are a reproducibility fallback, not a new GitHub diff attestation.
"""
from hashlib import sha1
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
LOCK = ROOT / "fixtures/replay-lock.json"
OID = re.compile(r"[a-f0-9]{40}")
REPO_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")


class ProjectionError(ValueError):
    """A replay input is not valid for this fixed projection."""


def _oid(value):
    return isinstance(value, str) and OID.fullmatch(value) is not None


def _path(value):
    return (isinstance(value, str) and REPO_PATH.fullmatch(value) is not None
            and not {".", "..", ".git"}.intersection(part.casefold() for part in value.split("/")))


def _require(condition, reason):
    if not condition:
        raise ProjectionError(reason)


def make_projection(repo, output):
    repo = Path(repo).resolve(strict=True)
    output = Path(output).resolve()
    _require(not output.is_relative_to(repo), "projection-output-inside-repository")
    lock = json.loads(LOCK.read_text())
    target = lock["target"]
    base, head, paths = target["base"], target["head"], lock["scope"]
    manifest = lock["manifest"]
    _require(_oid(base) and _oid(head) and _oid(lock["compare"]["merge_base"]), "invalid-revision")
    _require(all(_path(path) for path in (*manifest, *paths)), "invalid-repository-path")
    for row in lock["blobs"]:
        _require(_oid(row["commit"]) and _oid(row["sha"]), "invalid-blob-identity")
        _require(_path(row["path"]), "invalid-repository-path")

    def git(*args):
        env = {"PATH": os.defpath, "LC_ALL": "C",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0",
               "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat",
               "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
        return subprocess.check_output(["git", "-C", str(repo), *args], env=env,
                                       timeout=10, stderr=subprocess.DEVNULL)
    output.mkdir(exist_ok=False, parents=True)
    for row in lock["blobs"]:
        commit, name, expected = (row[k] for k in ("commit", "path", "sha"))
        revision = f"{commit}:{name}"
        observed = git("rev-parse", "--verify", revision).decode().strip()
        _require(observed == expected and git("cat-file", "-t", observed) == b"blob\n",
                 "git-blob-identity-mismatch")
        _require(0 <= int(git("cat-file", "-s", observed)) <= 256 * 1024, "blob-size-bound")
        raw = git("cat-file", "blob", observed)
        _require(sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == expected,
                 "blob-content-mismatch")
        dest = output / f"{commit}/{name}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
    _require(git("merge-base", base, head).decode().strip() == lock["compare"]["merge_base"],
             "merge-base-mismatch")
    observed_manifest = git("diff", "--no-renames", "--name-only", base, head, "--").decode().splitlines()
    _require(sorted(observed_manifest) == sorted(manifest), "changed-manifest-mismatch")
    patches = {}
    for file in paths:
        patch = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color",
                    "--unified=3", base, head, "--", file).decode("utf-8")
        lines = patch.splitlines(keepends=True)
        start = next((i for i, line in enumerate(lines) if line.startswith("@@ ")), None)
        _require(start is not None, "diff-hunks-unavailable")
        patches[file] = "".join(lines[start:])
    receipt = {"repository":target["repository"], "repo_id":target["repository_id"],
               "pr":target["pr"], "base":base, "head":head, "manifest":lock["manifest"],
               "scope":paths, "patches":patches, "blobs":lock["blobs"],
               "provenance":"local fixed Git objects; use original readback for GitHub comparison"}
    (output/"receipt.json").write_text(json.dumps(receipt, indent=2))
    (output/"recheck.json").write_text(json.dumps(target, indent=2))
    print(f"Prepared {len(lock['blobs'])} exact source blobs, no repository changes.")


if __name__ == "__main__":
    make_projection(sys.argv[1], sys.argv[2])
