"""Fresh test inputs from the existing instructional workflow fixtures."""

import json
from pathlib import Path


def material_requirement_with_local_handoff() -> dict[str, object]:
    """Use the golden v1 packet but not its integration-specific handoff digest."""
    requirement = json.loads(
        Path(__file__).with_name("valid_material_requirement.json").read_text(encoding="utf-8")
    )
    requirement["handoff_reference"]["fingerprint"] = "b" * 64
    return requirement
