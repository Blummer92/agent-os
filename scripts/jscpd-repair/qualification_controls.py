"""Exercise the native scanner and unchanged Agent OS normalizer together."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def _program(*, wrapped: bool) -> str:
    formulas = []
    for index in range(24):
        name = f"score_{index:02}"
        first = f"{index + 1000} * 3"
        second = f"{index + 2000} * 5"
        if wrapped:
            formulas.append(f"{name} = (\n    {first}\n    + {second}\n)")
        else:
            formulas.append(f"{name} = ({first} + {second})")
    return "\n".join(formulas) + "\n"


def _scan(advisory, scanner: Path, root: Path, label: str, *, wrapped: bool):
    scope = root / label
    inputs = scope / "inputs"
    inputs.mkdir(parents=True)
    files = {}
    for name, content in (("left.py", _program(wrapped=True)), ("right.py", _program(wrapped=wrapped))):
        data = content.encode("utf-8")
        (inputs / name).write_bytes(data)
        files[name] = {"path": name, "blob": advisory._blob(data), "physical_lines": len(data.splitlines())}
    settings = advisory._load_config(advisory.PROFILES.read_bytes())
    bounds = settings["thresholds"][settings["profiles"]["pilot"]["sensitivity"]]
    args = [
        str(scanner), str(inputs), "--min-lines", str(bounds["min_lines"]),
        "--min-tokens", str(bounds["min_tokens"]), "--max-lines", str(advisory.MAX_LINES + 1),
        "--max-size", f"{advisory.MAX_FILE}b", "--mode", "strict", "--absolute",
        "--reporters", "json", "--output", "native", "--silent",
    ]
    if advisory._run_scanner(args, scope).returncode:
        raise RuntimeError(f"{label}: scanner failed")
    report = scope / "native" / "jscpd-report.json"
    with report.open("rb") as stream:
        payload = stream.read(advisory.MAX_RAW + 1)
    if len(payload) > advisory.MAX_RAW:
        raise RuntimeError(f"{label}: report exceeds budget")
    native = json.loads(payload)
    accepted, _, covered, rejected = advisory._normalized(native, files, inputs, quarantine=True)
    if {name for _, name in covered} != files.keys() or rejected:
        raise RuntimeError(f"{label}: missing coverage or invalid source coordinates")
    return native, files, inputs, accepted


def check(advisory, scanner: Path) -> None:
    with TemporaryDirectory(prefix="jscpd-qualification-controls-") as tmp:
        root = Path(tmp)
        positive, files, inputs, accepted = _scan(advisory, scanner, root, "positive", wrapped=True)
        if not any({row["firstFile"]["name"], row["secondFile"]["name"]} == files.keys() for row in accepted):
            raise RuntimeError("positive: missing a verified clone across both files")

        damaged = deepcopy(positive)
        endpoint = damaged["duplicates"][0]["firstFile"]
        scanned_path = advisory._file_key(endpoint["name"], inputs, files)
        endpoint["end"] = files[scanned_path]["physical_lines"] + 1
        try:
            advisory._normalized(damaged, files, inputs)
        except advisory.ScanError as exc:
            if str(exc) != "out-of-range-clone-location":
                raise
        else:
            raise RuntimeError("broken coordinates: verifier accepted a span beyond EOF")

        negative, _, _, _ = _scan(advisory, scanner, root, "different-layout", wrapped=False)
        if negative["duplicates"]:
            raise RuntimeError("different layout: strict mode emitted a clone")
        print("jscpd controls pass: verified positive, invalid coordinate rejected, strict layout negative")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit("usage: qualification_controls.py AGENT_OS_CHECKOUT SCANNER")
    checkout, scanner = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
    sys.path.insert(0, str(checkout / "scripts"))
    import jscpd_advisory
    check(jscpd_advisory, scanner)


if __name__ == "__main__":
    main()
