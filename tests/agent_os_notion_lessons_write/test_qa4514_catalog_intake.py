"""PR4514 canonical lesson intake contract, non-activating source-only proposals.

The source catalogue is reviewable; these tests do not authorize a Notion
write, CKR6 admission, lesson activation, or publication.
"""
import pytest

from scripts.agent_os_notion_lessons_write import catalog

KEYS = {
    "qa4514-optional-review-retirement-20261228":
        "A missing optional lesson reviewer must not hold a completed coding assignment",
    "qa4514-pr-evidence-provenance-20261228":
        "Pull-request-produced regression results cannot certify independently proven evidence",
    "qa4514-reviewer-identity-alias-20261228":
        "Lesson reviewer independence requires canonical provider-model identity",
    "qa4514-repair-explicit-disabled-gate-20261228":
        "An unconnected repair path needs an explicit deny guard, not presumed safety",
}
SOURCE = "https://github.com/Blummer92/agent-os/pull/4514"
INTAKE = "https://github.com/Blummer92/agent-os/issues/4516"

@pytest.mark.parametrize("key,title", sorted(KEYS.items()))
def test_qa4514_candidate_is_reviewed_narrative_only(key, title):
    entry = catalog.entry_for(key)
    assert entry["target_lesson_id"] is None
    properties = dict(entry["properties"])
    assert properties["Lesson Learned"] == title
    assert properties["Source Link"] == SOURCE
    assert INTAKE in properties["Supporting Source Links"]
    assert properties["Learning Type"] == "QA feedback"
    assert properties["Area"] in {"Governance", "Testing"}
    assert properties["Supporting Cases"].startswith("Apply when ")
    assert "; Do not apply when " in properties["Supporting Cases"]
    assert set(catalog.NARRATIVE_TYPES).issubset(properties)
    assert not (set(properties) & catalog.PROTECTED_FIELDS)
    assert len(properties["Guardrail"]) <= catalog.MAX_TEXT

def test_qa4514_candidates_have_unique_titles_and_request_ids():
    assert len(KEYS) == len(set(KEYS))
    assert len(set(KEYS.values())) == len(KEYS)
    assert all(key in catalog.LESSONS for key in KEYS)
    assert len({
        catalog.entry_for(key)["properties"]["Lesson Learned"].casefold()
        for key in KEYS
    }) == len(KEYS)

def test_qa4514_catalog_refuses_activation_or_unreviewed_overrides():
    candidate = dict(catalog.entry_for(
        "qa4514-pr-evidence-provenance-20261228"))
    properties = dict(candidate["properties"])
    for forbidden in sorted(catalog.PROTECTED_FIELDS):
        altered = {"target_lesson_id": None,
                   "properties": {**properties, forbidden: "Applied"}}
        with pytest.raises(ValueError, match="protected-activation-field-refused"):
            catalog.validate_entry(altered)
