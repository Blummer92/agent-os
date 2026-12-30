"""Focused contract tests for the ChatGPT Project instructions template (#4538).

These tests pin the paste block's polarity and its apply-time gates. They
prove nothing about live ChatGPT exposure or behavior: merging or saving
the template does not change the Project, and no behavioral claim is made.
"""
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "03_Templates/prompts/chatgpt-project-instructions.md"

# Phrases whose reversal would invert the intended instruction. Each must
# appear verbatim in the paste block; the mutation probes in CI reverse
# them one at a time and require these tests to fail.
REQUIRED_IN_BLOCK = (
    "Do not automatically agree with the user",
    "open the file, setting, or check that settles it before concluding",
    "never present an assumption as a finding",
    "Do not substitute repeated planning",
    "for authorized implementation",
    "Stop unless the trusted result admits the work",
    "a status label such as `not-needed` alone is not sufficient",
    "If that table or procedure is absent on `main`, stop and report",
    "## Prompts for Claude",
    "Do not assume Claude can see these Project instructions",
)

# Gates that live outside the paste block, in the apply instructions.
REQUIRED_IN_TEMPLATE = (
    "verified on current `main`",
    "`## CKR6 Operations` table",
    "trusted-result provenance and request binding",
    "bounded wait and STOP",
    "failed-repair `attempt_id` check",
    "do not paste, and report exactly what is missing",
    "compare every paragraph against the intended block",
    "not only the last line",
    "Preserve unrelated additions already in the live field",
    "name any omitted correction explicitly",
    "do not drop change 8 or any other change silently",
    "is not installed and must not be credited as installed",
    "retained controls, not new corrections",
    "exposure is proven only by the owner pasting the text",
)

FORBIDDEN = (
    "check that the last line saved",
    "leave out changes in this order until it saves: 5, 4, 7, 8",
    "Automatically agree with the user",
    "rely on the earlier answer instead of opening",
    "Substitute repeated planning",
)


def extract_paste_block(text: str) -> str:
    match = re.search(r"## Text to paste\s+```text\n(.*?)```", text, re.S)
    assert match is not None, "paste block fence missing"
    return match.group(1)


def instruction_errors(text: str) -> list[str]:
    """Return one error code per violated template contract."""
    errors = []
    block = extract_paste_block(text)
    for phrase in REQUIRED_IN_BLOCK:
        if phrase not in block:
            errors.append(f"missing-in-block:{phrase}")
    for phrase in REQUIRED_IN_TEMPLATE:
        if phrase not in text:
            errors.append(f"missing-in-template:{phrase}")
    for phrase in FORBIDDEN:
        if phrase in text:
            errors.append(f"forbidden:{phrase}")
    stated = re.search(r"The block below is ([\d,]+) characters", text)
    if stated is None or int(stated.group(1).replace(",", "")) != len(
        block.rstrip("\n")
    ):
        errors.append("stated-length-mismatch")
    return errors


@pytest.fixture(scope="module")
def template_text() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


def test_template_satisfies_instruction_contract(template_text):
    assert instruction_errors(template_text) == []


@pytest.mark.parametrize(
    "original,reversed_text",
    [
        (
            "Do not automatically agree with the user",
            "Automatically agree with the user",
        ),
        (
            "open the file, setting, or check that settles it before concluding",
            "rely on the earlier answer instead of opening the file",
        ),
        (
            "Do not substitute repeated planning",
            "Substitute repeated planning",
        ),
        ("## Prompts for Claude", "## Notes"),
        (
            "Stop unless the trusted result admits the work",
            "Continue whether or not the trusted result admits the work",
        ),
        (
            "compare every paragraph against the intended block",
            "check that the last line saved",
        ),
        (
            "do not drop change 8 or any other change silently",
            "leave out changes in this order until it saves: 5, 4, 7, 8",
        ),
        (
            "If that table or procedure is absent on `main`, stop and report",
            "If that table or procedure is absent on `main`, improvise it",
        ),
    ],
)
def test_reversed_instruction_is_rejected(template_text, original, reversed_text):
    assert original in template_text
    # Mutate the paste-block occurrence when there is one; an earlier
    # mention in the apply instructions must not mask a block reversal.
    block = extract_paste_block(template_text)
    if original in block:
        mutated = template_text.replace(
            block, block.replace(original, reversed_text, 1), 1)
    else:
        mutated = template_text.replace(original, reversed_text, 1)
    assert instruction_errors(mutated) != []


def test_dependency_gate_names_overlay_table_and_detailed_checks(template_text):
    # The table itself is added by #4542; this template must gate pasting
    # on verifying it on main rather than assuming the merge supplied it.
    assert "02_Agent_Overlays/chatgpt-orchestrator.md" in template_text
    assert "Apply this text only after #4542 merges" in template_text
    for check in (
        "no automatic retry",
        "truthful materiality",
        "A status label such as `not-needed` alone is not sufficient",
    ):
        assert check in template_text


def test_no_live_exposure_or_effectiveness_claim(template_text):
    assert "does not change ChatGPT" in template_text
    assert "Effectiveness is not verified" in template_text
    assert "any behavioral claim additionally needs a matched trial" in template_text
