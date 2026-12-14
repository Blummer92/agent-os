"""Bounded, deterministic natural-language interpretation of verified CKR6 v6 evidence.

The renderer is NOT a new selector, a Notion reader, or a QA authority.
Caller validates the signed finite source projection before invoking it.
"""
from __future__ import annotations

from collections.abc import Mapping

_SOURCE_STATE = {
    "verified": "The protected selected-row read verified the original Notion source.",
    "url-unavailable": "The original Notion page URL could not be verified.",
    "reader-unavailable": "The trusted selected-row reader was unavailable.",
    "read-failed": "The selected-row read failed or was incomplete.",
    "revision-mismatch": "The selected lesson revision no longer matches the receipt.",
    "digest-mismatch": "The selected lesson guidance digest no longer matches the receipt.",
    "record-invalid": "The selected lesson row was missing or invalid.",
    "lesson-not-eligible": "The selected lesson is no longer eligible.",
}


def render_v6_evidence_story(
    *, lesson_id: str, selection_explanation: str,
    projection: Mapping[str, object], anchors: list[dict],
) -> str:
    """Narrate only validated selected-source and exact-head code observations.

    The caller supplies a known-code selection explanation, not model-generated
    text or raw private guidance. Unknown readback is never made positive.
    """
    statuses = projection.get("readback")
    status = statuses.get(lesson_id) if isinstance(statuses, Mapping) else None
    source = _SOURCE_STATE.get(status, "The selected source has no verified readback.")
    head = projection.get("head")
    head_text = head[:12] if type(head) is str and len(head) == 40 else "unverified"

    if anchors:
        anchor = anchors[0]
        name = anchor["name"]
        path = anchor["path"]
        line = anchor["changed_line"]
        code = (
            f"At commit {head_text}, a reviewed code-structure condition identifies "
            f"changed line {line} in `{path}` (`{name}`). "
            "A code-level match does not prove the lesson was followed."
        )
    else:
        code = (
            f"At commit {head_text}, no lesson-specific changed-code line was verified. "
            "The selection reason does not itself establish code applicability."
        )

    if status == "verified" and anchors:
        action = "Compare the verified private lesson instructions with the linked change."
    elif status == "verified":
        action = "Inspect the verified lesson and obtain a changed-code match before asserting applicability."
    elif anchors:
        action = "Restore or validate the selected-row source before comparing private guidance with the verified code."
    else:
        action = "Resolve the source readback and establish an exact code match before claiming compliance."

    return (
        f"**Evidence interpretation:** CKR6 recorded this selection because "
        f"{selection_explanation[0].lower() + selection_explanation[1:] if selection_explanation else 'no displayable reason was supplied'}. "
        + source + " " + code + " "
        + f"**Evidence-derived action:** {action}"
    )
