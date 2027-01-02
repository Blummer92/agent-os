"""Regression for #4534 / PR #4536 causal QA H3.

The four owner-selected "Prompts for Claude" paragraphs in the ChatGPT
Orchestrator overlay are the acceptance wording. Reversing any safeguard
(repeat planning, waive safeguards for brevity, invent priorities) must
fail here; before this test each such edit left the suite green.

Scope ceiling: this pins the overlay text ChatGPT reads while drafting a
manual handoff. It does not prove ChatGPT read it, that a prompt reached
an open Claude session, or any downstream execution improvement. The
automated Claude worker prompt (bounded packet, no session persistence)
is a separate contract and intentionally carries none of this text.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ORCHESTRATOR = ROOT / "02_Agent_Overlays/chatgpt-orchestrator.md"

PARAGRAPHS = (
    "Size prompts to the actual task. Include the goal, approved scope, "
    "any restriction or safety step Claude hasn't been told about, and "
    "expected result.",
    "If Claude already has an approved handoff in an open session, "
    "1–3 sentences are usually sufficient. Direct Claude to execute the "
    "approved work rather than repeating its investigation or planning.",
    "Do not assume Claude can see the ChatGPT Project instructions. For "
    "Agent OS work, direct Claude to follow the current `AGENTS.md`, "
    "including applicable CKR6 requirements. Do not restate repository "
    "rules or information already available in Claude's session. Brevity "
    "never waives a safeguard.",
    "For open-ended investigations, do not invent priorities or expand scope.",
)


def _section() -> str:
    text = ORCHESTRATOR.read_text(encoding="utf-8")
    assert text.count("## Prompts for Claude") == 1
    return text.split("## Prompts for Claude", 1)[1].split(
        "## Inherited Standards", 1
    )[0].strip()


def test_four_approved_paragraphs_exact_and_in_order() -> None:
    assert _section() == "\n\n".join(PARAGRAPHS)


def test_each_safeguard_clause_present() -> None:
    section = _section()
    for clause in (
        "Size prompts to the actual task",
        "approved scope",
        "restriction or safety step Claude hasn't been told about",
        "execute the approved work rather than repeating its investigation or planning",
        "Do not assume Claude can see the ChatGPT Project instructions",
        "follow the current `AGENTS.md`, including applicable CKR6 requirements",
        "Brevity never waives a safeguard",
        "do not invent priorities or expand scope",
    ):
        assert clause in section


def test_safeguard_inversions_absent() -> None:
    section = _section().lower()
    for inversion in (
        "repeat its investigation",
        "repeat the investigation",
        "repeat planning",
        "brevity waives",
        "waive safeguards",
        "invent priorities or expand scope when",
        "assume claude can see the chatgpt project instructions",
    ):
        # "rather than repeating..." / "do not invent..." are the approved
        # forms; the bare imperatives above must not appear standalone.
        assert inversion not in section.replace(
            "rather than repeating its investigation or planning", ""
        ).replace("do not invent priorities or expand scope", "").replace(
            "do not assume claude can see the chatgpt project instructions", ""
        ).replace("brevity never waives a safeguard", "")
