"""Child-process oracles for source-mutated approval and projection entry points.

Run only from a copied source root. The parent pytest campaign verifies the
observed source paths and compares clean vs mutated public API behavior.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys

from scripts.agent_os_issue_acceptance import approval_records as records
from scripts.agent_os_issue_acceptance import approved_execution_projection as projection


def _rejects_value_error(entrypoint, payload, expected_fragment):
    try:
        entrypoint(payload)
    except ValueError as exc:
        return expected_fragment in str(exc)
    except Exception:
        return False
    return False


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("usage: transport_mutant_api_runner.py FIXTURE_JSON ISOLATED_ROOT MUTANT_ID")
    fixture_file, root_arg, mutant_id = sys.argv[1:]
    root = Path(root_arg).resolve()
    for module in (records, projection):
        path = Path(module.__file__).resolve()
        if not path.is_relative_to(root / "scripts"):
            raise RuntimeError(f"production module escaped isolated source root: {path}")
    payload = json.loads(Path(fixture_file).read_text(encoding="utf-8"))
    binding = payload["approval_binding"]
    record = payload["approval_record"]
    approved_projection = payload["approved_projection"]
    observations = {}

    if mutant_id == "MUT-SRC-001-allow-nonlist-arrays":
        bad = copy.deepcopy(binding)
        bad["allowed_files"] = tuple(bad["allowed_files"])
        observations["approval_binding"] = _rejects_value_error(
            records.reconstruct_approval_binding, bad, "must be a JSON array"
        )
        bad = copy.deepcopy(approved_projection)
        bad["allowed_files"] = tuple(bad["allowed_files"])
        observations["approved_projection"] = _rejects_value_error(
            projection.reconstruct_approved_execution_projection, bad, "must be a JSON array"
        )
    elif mutant_id == "MUT-SRC-002-allow-nonstring-array-members":
        bad = copy.deepcopy(binding)
        bad["allowed_files"] = [None]
        observations["approval_binding"] = _rejects_value_error(
            records.reconstruct_approval_binding, bad, "must contain only strings"
        )
        bad = copy.deepcopy(approved_projection)
        bad["allowed_files"] = [None]
        observations["approved_projection"] = _rejects_value_error(
            projection.reconstruct_approved_execution_projection, bad, "must contain only strings"
        )
    elif mutant_id in ("MUT-SRC-003-ignore-authority-true", "MUT-SRC-004-ignore-side-effects-true"):
        name = "execution_authorized" if "003" in mutant_id else "side_effects_performed"
        bad = copy.deepcopy(record)
        bad[name] = True
        observations["approval_record"] = _rejects_value_error(
            records.reconstruct_approval_record, bad, f"{name} must be false"
        )
        bad = copy.deepcopy(approved_projection)
        bad[name] = True
        observations["approved_projection"] = _rejects_value_error(
            projection.reconstruct_approved_execution_projection, bad, f"{name} must be false"
        )
    elif mutant_id == "MUT-SRC-005-allow-unknown-fields":
        bad = copy.deepcopy(binding)
        bad["unexpected"] = 1
        observations["approval_binding"] = _rejects_value_error(
            records.reconstruct_approval_binding, bad, "contains unknown fields"
        )
        bad = copy.deepcopy(approved_projection)
        bad["unexpected"] = 1
        observations["approved_projection"] = _rejects_value_error(
            projection.reconstruct_approved_execution_projection, bad, "contains unknown fields"
        )
    elif mutant_id == "MUT-SRC-006-allow-missing-fields":
        bad = copy.deepcopy(binding)
        bad.pop("allowed_files")
        observations["approval_binding"] = _rejects_value_error(
            records.reconstruct_approval_binding, bad, "is missing fields"
        )
        bad = copy.deepcopy(approved_projection)
        bad.pop("allowed_files")
        observations["approved_projection"] = _rejects_value_error(
            projection.reconstruct_approved_execution_projection, bad, "is missing fields"
        )
    elif mutant_id == "MUT-SRC-007-noncanonical-json-spacing":
        binding_obj = records.reconstruct_approval_binding(copy.deepcopy(binding))
        actual = records.serialize_approval_binding(binding_obj)
        observations["approval_binding"] = (
            actual == json.dumps(json.loads(actual), ensure_ascii=False,
                                 sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        bad = copy.deepcopy(approved_projection)
        bad["projection_id"] = ""  # allow content identity recomputation in each source version
        projection_obj = projection.reconstruct_approved_execution_projection(bad)
        actual = projection.serialize_approved_execution_projection(projection_obj)
        observations["approved_projection"] = (
            actual == json.dumps(json.loads(actual), ensure_ascii=False,
                                 sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
        )
    else:
        raise RuntimeError(f"unknown source mutant: {mutant_id}")

    if set(observations) not in (
        {"approval_binding", "approved_projection"},
        {"approval_record", "approved_projection"},
    ):
        raise RuntimeError("missing public API oracle for one domain")
    print(json.dumps({
        "mutant_id": mutant_id,
        "isolated_source_root": str(root),
        "approval_records_sha256": hashlib.sha256(
            Path(records.__file__).read_bytes()
        ).hexdigest(),
        "projection_source_sha256": hashlib.sha256(
            Path(projection.__file__).read_bytes()
        ).hexdigest(),
        "public_api_oracles": observations,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
