"""An advisory review cannot call a noncanonical supporting ref complete."""
import pytest

from scripts.agent_os_notion_lessons_write.admission import AdmittedRequest
from scripts.agent_os_notion_lessons_write.writer import execute
from tests.agent_os_notion_lessons_write import test_writer as fixtures


@pytest.mark.parametrize(
    ("supporting", "comparison"),
    [
        (("historical source pending",), "unavailable"),
        (("01_Shared_Standards/github/safe-implementation-lane.md",), "complete"),
        (("https://github.com/Blummer92/agent-os/issues/3485",), "complete"),
    ],
)
def test_duplicate_evidence_uses_canonical_supporting_ref_shape(supporting, comparison):
    client, request_id = fixtures.DuplicateEvidenceReviewTests()._duplicate_client(supporting=supporting)
    result = execute(AdmittedRequest(100, request_id=request_id), client)
    assert result["reason_code"] == "possible-semantic-duplicate"
    assert result["write_attempts"] == 0
    review, = result["duplicate_evidence_reviews"]
    assert review["source_comparison"] == comparison
    if comparison == "unavailable":
        assert review["new_source_refs_to_review"] == []
