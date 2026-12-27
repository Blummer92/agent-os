"""Conservative, checksum-pinned repair of a frozen CKR2 research fixture producer.

Do not use this fixture normalization on production/untrusted inputs.
The untouched multiline ISSUE.md is supplied independently to mini-SWE-agent.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile

ORIGINAL_SHA256 = "029bb922ff0112d0a06e9c9758e6faf57b2e3233d78497998f7b782a0488c698"
ORIGINAL_MINI_AB_SHA256 = "4f8c1c6391be8000ce258ecceb00e0cf258de6b2595bc0694d847263cfcb94d8"
CLI_OLD = "    if help_.returncode or not all(x in help_.stdout + help_.stderr for x in ('--task', '--config', '--output')):"
CLI_NEW = r"    plain_help = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', help_.stdout + help_.stderr)" + "\n" + "    if help_.returncode or not all(x in plain_help for x in ('--task', '--config', '--output')):"
OLD = "'body':{'task_reference':issue,'specialized_knowledge_required':True,"
NEW = "'body':{'task_reference':fixture_task_reference(issue, name),'specialized_knowledge_required':True,"
ANCHOR = "def coding_case(name):"

HELPER = '''def fixture_task_reference(issue, name):
    """Convert line breaks in trusted ISSUE.md to spaces, without losing task words.

    This is a frozen test-fixture producer, not a CKR2 input validator.
    """
    if type(issue) is not str or type(name) is not str:
        raise ValueError('Invalid frozen fixture source')
    if any(ord(ch) < 32 and ch not in '\\r\\n\\t' for ch in issue):
        raise ValueError('Disallowed control character in frozen fixture: ' + name)
    result = ' '.join(issue.split())
    if not result or len(result) > 512 or any(ord(ch) < 32 for ch in result):
        raise ValueError('Unsafe or oversized frozen fixture task reference: ' + name)
    return result


'''


def _install_patches(replacements: tuple[tuple[Path, bytes], ...]) -> None:
    """Stage all files first, then replace with rollback if a commit fails.

    No filesystem supports an atomic transaction spanning multiple files.
    A failed restore is raised explicitly rather than silently hidden.
    """
    staged: dict[Path, Path] = {}
    originals: dict[Path, bytes | None] = {}
    original_modes: dict[Path, int | None] = {}
    committed: list[Path] = []
    try:
        for destination, payload in replacements:
            existing = destination.exists()
            originals[destination] = destination.read_bytes() if existing else None
            original_modes[destination] = stat.S_IMODE(destination.stat().st_mode) if existing else None
            fd, name = tempfile.mkstemp(
                prefix=f".{destination.name}.ckr2-", dir=destination.parent
            )
            temp = Path(name)
            staged[destination] = temp
            with os.fdopen(fd, "wb") as out:
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            if existing:
                temp.chmod(stat.S_IMODE(destination.stat().st_mode))
        for destination, _ in replacements:
            os.replace(staged[destination], destination)
            committed.append(destination)
    except Exception:
        failed_restores: list[str] = []
        for destination in reversed(committed):
            try:
                original = originals[destination]
                if original is None:
                    destination.unlink()
                else:
                    fd, name = tempfile.mkstemp(
                        prefix=f".{destination.name}.rollback-", dir=destination.parent
                    )
                    rollback = Path(name)
                    try:
                        with os.fdopen(fd, "wb") as out:
                            out.write(original)
                            out.flush()
                            os.fsync(out.fileno())
                        rollback.chmod(original_modes[destination])
                        os.replace(rollback, destination)
                    finally:
                        rollback.unlink(missing_ok=True)
            except OSError:
                failed_restores.append(str(destination))
        if failed_restores:
            raise RuntimeError("STOP: overlay rollback incomplete: " + ", ".join(failed_restores)) from None
        raise
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)


def patch(pilot_dir: Path) -> None:
    source_path = pilot_dir / "protocol_pilot.py"
    mini_path = pilot_dir / "coding_suite" / "pilot_ab.py"
    original = source_path.read_bytes()
    mini_original = mini_path.read_bytes()
    original_hash = hashlib.sha256(original).hexdigest()
    mini_original_hash = hashlib.sha256(mini_original).hexdigest()

    # Validate BOTH frozen inputs and BOTH sets of anchors before any write.
    if original_hash != ORIGINAL_SHA256:
        raise SystemExit("STOP: frozen source hash changed; no patch applied")
    if mini_original_hash != ORIGINAL_MINI_AB_SHA256:
        raise SystemExit("STOP: frozen mini agent runner hash changed; no patch applied")
    source = original.decode("utf-8")
    mini_source = mini_original.decode("utf-8")
    if source.count(OLD) != 1 or source.count(ANCHOR) != 1:
        raise SystemExit("STOP: fixture producer patch anchors not unique")
    if mini_source.count(CLI_OLD) != 1:
        raise SystemExit("STOP: mini CLI preflight anchor not unique")

    patched = source.replace(ANCHOR, HELPER + ANCHOR).replace(OLD, NEW)
    mini_patched = mini_source.replace(CLI_OLD, CLI_NEW)
    compile(patched, str(source_path), "exec")
    compile(mini_patched, str(mini_path), "exec")
    patched_bytes = patched.encode("utf-8")
    mini_patched_bytes = mini_patched.encode("utf-8")
    patched_hash = hashlib.sha256(patched_bytes).hexdigest()
    mini_hash = hashlib.sha256(mini_patched_bytes).hexdigest()

    protocol_report = (
        "baseline_sha256=" + original_hash + "\n"
        "patched_sha256=" + patched_hash + "\n"
        "change=trusted fixture-only task_reference whitespace folding; no truncation\n"
        "CKR2_production_verifier=UNMODIFIED\n"
    ).encode("utf-8")
    mini_report = (
        "baseline_sha256=" + mini_original_hash + "\n"
        "patched_sha256=" + mini_hash + "\n"
        "change=strip Rich ANSI from --help presentation; require unchanged three CLI flags\n"
    ).encode("utf-8")
    _install_patches((
        (source_path, patched_bytes),
        (mini_path, mini_patched_bytes),
        (pilot_dir / "PATCHED_PROTOCOL_SHA256.txt", protocol_report),
        (pilot_dir / "PATCHED_MINI_CLI_SHA256.txt", mini_report),
    ))
    print("PASS: verified frozen source and mini runner before both edits")
    print("PATCHED_PROTOCOL_SHA256", patched_hash)
    print("PATCHED_MINI_CLI_SHA256", mini_hash)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python qa/ckr2_focused_pilot_overlay.py PILOT_DIR")
    patch(Path(sys.argv[1]))
