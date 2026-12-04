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


def make_projection(repo, output):
    lock = json.loads(LOCK.read_text())
    def git(*args):
        env = {k:v for k,v in os.environ.items() if k.startswith("LC_") or k == "PATH"}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0",
                   GIT_OPTIONAL_LOCKS="0", GIT_PAGER="cat")
        return subprocess.check_output(["git", "-C", str(repo), *args], env=env,
                                       timeout=10, stderr=subprocess.DEVNULL)
    output.mkdir(exist_ok=False, parents=True)
    for row in lock["blobs"]:
        commit, name, expected = (row[k] for k in ("commit", "path", "sha"))
        assert re.fullmatch(r"[a-f0-9]{40}", commit) and re.fullmatch(r"[a-f0-9]{40}", expected)
        assert name and not any(p in ("", ".", "..", ".git") for p in name.split("/"))
        revision = f"{commit}:{name}"
        observed = git("rev-parse", "--verify", revision).decode().strip()
        assert observed == expected and git("cat-file", "-t", observed) == b"blob\n"
        assert int(git("cat-file", "-s", observed)) <= 256*1024
        raw = git("cat-file", "blob", observed)
        assert sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == expected
        dest = output / f"{commit}/{name}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
    target = lock["target"]
    base, head, paths = target["base"], target["head"], lock["scope"]
    assert git("merge-base", base, head).decode().strip() == lock["compare"]["merge_base"]
    assert sorted(git("diff", "--no-renames", "--name-only", base, head, "--").decode().splitlines()) == sorted(lock["manifest"])
    patches = {}
    for file in paths:
        patch = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color",
                    "--unified=3", base, head, "--", file).decode("utf-8")
        start = next(i for i, line in enumerate(patch.splitlines(keepends=True)) if line.startswith("@@ "))
        patches[file] = "".join(patch.splitlines(keepends=True)[start:])
    receipt = {"repository":target["repository"], "repo_id":target["repository_id"],
               "pr":target["pr"], "base":base, "head":head, "manifest":lock["manifest"],
               "scope":paths, "patches":patches, "blobs":lock["blobs"],
               "provenance":"local fixed Git objects; use original readback for GitHub comparison"}
    (output/"receipt.json").write_text(json.dumps(receipt, indent=2))
    (output/"recheck.json").write_text(json.dumps(target, indent=2))
    print(f"Prepared {len(lock['blobs'])} exact source blobs, no repository changes.")


if __name__ == "__main__":
    make_projection(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]))
