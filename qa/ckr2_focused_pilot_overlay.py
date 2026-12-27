"""Conservative, checksum-pinned repair of a frozen CKR2 research fixture producer.

Do not use this fixture normalization on production/untrusted inputs.
The untouched multiline ISSUE.md is supplied independently to mini-SWE-agent.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

ORIGINAL_SHA256 = "029bb922ff0112d0a06e9c9758e6faf57b2e3233d78497998f7b782a0488c698"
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


def patch(pilot_dir: Path) -> None:
    source_path = pilot_dir / "protocol_pilot.py"
    original = source_path.read_bytes()
    original_hash = hashlib.sha256(original).hexdigest()
    if original_hash != ORIGINAL_SHA256:
        raise SystemExit("STOP: frozen source hash changed; no patch applied")
    source = original.decode("utf-8")
    if source.count(OLD) != 1 or source.count(ANCHOR) != 1:
        raise SystemExit("STOP: fixture producer patch anchors not unique")
    patched = source.replace(ANCHOR, HELPER + ANCHOR).replace(OLD, NEW)
    compile(patched, str(source_path), "exec")
    source_path.write_text(patched)
    patched_hash = hashlib.sha256(patched.encode("utf-8")).hexdigest()
    (pilot_dir / "PATCHED_PROTOCOL_SHA256.txt").write_text(
        "baseline_sha256=" + original_hash + "\n"
        "patched_sha256=" + patched_hash + "\n"
        "change=trusted fixture-only task_reference whitespace folding; no truncation\n"
        "CKR2_production_verifier=UNMODIFIED\n",
        encoding="utf-8",
    )
    print("PASS: frozen source verified, fixture producer patched; model task body preserved")
    print("PATCHED_PROTOCOL_SHA256", patched_hash)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python qa/ckr2_focused_pilot_overlay.py PILOT_DIR")
    patch(Path(sys.argv[1]))
