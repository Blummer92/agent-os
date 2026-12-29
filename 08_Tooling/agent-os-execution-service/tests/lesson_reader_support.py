"""Selection identities derived from fixture rows, the way the authenticated CKR6 result carries them."""
from __future__ import annotations

from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from agent_os_execution_service.lesson_reader_composition import validate_selected_lesson_rows


def selection_for(rows):
    out = []
    for row in rows:
        prefix = row["properties"]["Lesson ID"]["unique_id"]
        lesson_id = f"{prefix['prefix']}-{prefix['number']}"
        lesson = validate_selected_lesson_rows(lesson_id, [row])
        out.append((lesson.lesson_id, lesson.source_revision,
                    guidance_digest(lesson.lesson_id, lesson.source_revision,
                                    lesson.what_to_do_next_time, lesson.guardrail)))
    return tuple(out)
