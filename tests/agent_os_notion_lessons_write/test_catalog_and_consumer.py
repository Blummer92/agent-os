"""Reviewed-request reuse and fail-closed catalog validation."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import pytest

from scripts.agent_os_notion_lessons_write.admission import admit, AdmittedRequest, WriteBlocked
from scripts.agent_os_notion_lessons_write.catalog import (
    LESSONS, LL93_METADATA_REQUEST_ID, PROTECTED_FIELDS, REQUEST_ID, SUPPORTING_CASES,
    SUPPORTING_SOURCE_LINKS, _valid_supporting_ref, _valid_value, entry_for, entry_values,
    lesson_for, target_for, valid_supporting_cases, validate_entry,
)
from scripts.agent_os_notion_lessons_write.writer import execute, properties
from tests.agent_os_notion_lessons_write.test_writer import Client, CONTEXT, event


def entry(properties, target=None):
    return {'target_lesson_id': target, 'properties': properties}


class CatalogTests(unittest.TestCase):
    def test_second_reviewed_request_uses_same_admission_and_writer(self):
        # #3417 onboarding: a reviewed catalog entry needs no executor change.
        lesson = {**lesson_for(REQUEST_ID), 'Lesson Learned': 'Synthetic reviewed second lesson',
                  'Area': 'Testing', 'Learning Type': 'Testing lesson'}
        with patch('scripts.agent_os_notion_lessons_write.catalog.LESSONS', {**LESSONS, 'second-lesson': entry(lesson)}):
            request = admit(event('/agent-os notion-write second-lesson', number=4000, state='closed'), **CONTEXT)
            client = Client()
            result = execute(request, client)
            self.assertEqual((result['request_id'], result['status']), ('second-lesson', 'persisted'))
            self.assertEqual(client.calls.count('write'), 1)
            self.assertEqual(set(client.sent[0]), set(lesson))
            client.rows = [deepcopy(client.page)]
            for name, prop in properties('second-lesson').items():
                client.rows[0]['properties'][name] = {'type': next(iter(prop)), **deepcopy(prop)}
            client.page = deepcopy(client.rows[0])
            self.assertEqual(execute(request, client)['status'], 'unchanged')
            self.assertEqual(client.calls.count('write'), 1)

    def test_shipped_catalog_entries_are_valid_and_activation_free(self):
        for request_id in LESSONS:
            with self.subTest(request_id=request_id):
                self.assertFalse(PROTECTED_FIELDS & set(lesson_for(request_id)))
        self.assertEqual(target_for(LL93_METADATA_REQUEST_ID), 'LL-93')
        self.assertIsNone(target_for(REQUEST_ID))

    def test_scanner_findings_candidate_is_create_only_and_keeps_version_context(self):
        key = 'scanner-findings-exact-source-2026-11-29'
        self.assertIn(key, LESSONS)
        self.assertIsNone(LESSONS[key]['target_lesson_id'])
        self.assertFalse(PROTECTED_FIELDS & set(LESSONS[key]['properties']))
        command = '/agent-os notion-write ' + key
        request = admit(event(command, number=3417, state='closed'), **CONTEXT)
        self.assertEqual(request.request_id, key)
        self.assertIsNone(request.expected_lesson_id)
        self.assertIsNone(target_for(key))
        lesson = lesson_for(key)
        self.assertEqual(lesson['Source Link'], 'https://github.com/Blummer92/agent-os/pull/4174')
        self.assertEqual((lesson['Area'], lesson['Learning Type']), ('Testing', 'QA feedback'))
        self.assertIn('validator rejected 16 of 55 mild rows', lesson['What Happened'])
        self.assertIn('25 of 111 strict rows', lesson['What Happened'])
        self.assertIn('unequal in-range spans, not just impossible coordinates', lesson['What Happened'])
        self.assertIn("version's convention", lesson['What To Do Next Time'])
        self.assertIn('separately from unequal but in-range spans', lesson['What To Do Next Time'])
        self.assertIn('never use a green aggregate as proof', lesson['Guardrail'])

    def test_unknown_or_unreviewed_payload_is_refused(self):
        for command in ('/agent-os notion-write unknown', '/agent-os notion-write https://other.example',
                        '/agent-os notion-write ' + REQUEST_ID + ' private student details'):
            with self.subTest(command=command), self.assertRaises(WriteBlocked):
                admit(event(command), **CONTEXT)
        base = dict(lesson_for(REQUEST_ID))
        invalid = {
            'governed': entry({**base, 'Approval': True}),
            'oversized': entry({**base, 'Guardrail': 'x' * 513}),
            'status': entry({**base, 'Status': 'Applied'}),
            'surface': entry({**base, 'Surface Before Work?': True}),
            'activation-update': entry({'Status': 'Applied'}, 'LL-93'),
            'foreign-link': entry({**base, 'Source Link': 'https://example.com/x'}),
            'missing-narrative': entry({'Area': 'Testing'}),
            'bad-target': entry({'Area': 'Testing'}, 'lesson-93'),
            'shape': {**entry(base), 'extra': 1},
        }
        for name, value in invalid.items():
            with self.subTest(name=name), patch('scripts.agent_os_notion_lessons_write.catalog.LESSONS', {name: value}):
                client = Client()
                self.assertEqual(execute(AdmittedRequest(1, request_id=name), client)['status'], 'blocked')
                self.assertEqual(client.calls, [])


class ContinuationConsumerLessonCatalogTests(unittest.TestCase):
    """#3690 reviewed knowledge only: preserve one-write and activation boundaries."""

    def test_reviewed_continuation_candidate_is_bounded_and_provenance_scoped(self):
        from scripts.agent_os_notion_lessons_write.catalog import (
            CONTINUATION_CONSUMER_REQUEST_ID, validate_entry,
        )
        key = CONTINUATION_CONSUMER_REQUEST_ID
        self.assertEqual(key, 'continuation-live-consumer-2026-10-30')
        self.assertIsNone(target_for(key))
        self.assertIs(validate_entry(LESSONS[key]), LESSONS[key])
        values = lesson_for(key)
        self.assertEqual(values['Source Link'], 'https://github.com/Blummer92/agent-os/issues/3690')
        self.assertEqual(values['Area'], 'Governance')
        self.assertEqual(values['Learning Type'], 'Mistake')
        self.assertFalse(PROTECTED_FIELDS & set(values))
        for name, value in values.items():
            if isinstance(value, str):
                self.assertLessEqual(len(value), 512, name)
        self.assertIn('30 MCP tests passed', values['What Happened'])
        self.assertIn('remains unverified', values['What Happened'])
        self.assertIn('Owner-reported Cloud Shell runs', values['What Happened'])
        self.assertIn('excludes all continuation-named tools', values['What Happened'])
        self.assertIn('separate owner decision', values['Guardrail'])

    def test_new_candidate_uses_existing_owner_comment_admission(self):
        from scripts.agent_os_notion_lessons_write.catalog import CONTINUATION_CONSUMER_REQUEST_ID
        command = '/agent-os notion-write ' + CONTINUATION_CONSUMER_REQUEST_ID
        request = admit(event(command, number=3417, state='closed'), **CONTEXT)
        self.assertEqual(request.request_id, CONTINUATION_CONSUMER_REQUEST_ID)
        self.assertEqual(request.expected_lesson_id, None)
        with self.assertRaises(WriteBlocked):
            admit(event(command + ' LL-93 2026-10-06T23:07:00.000Z', number=3417), **CONTEXT)

    def test_reviewed_candidate_does_not_prove_notion_write_or_activation(self):
        from scripts.agent_os_notion_lessons_write.catalog import CONTINUATION_CONSUMER_REQUEST_ID
        key = CONTINUATION_CONSUMER_REQUEST_ID
        self.assertNotIn('Status', lesson_for(key))
        self.assertNotIn('Surface Before Work?', lesson_for(key))
        self.assertNotIn('Applies To', lesson_for(key))
        self.assertNotIn('Owner / Agent', lesson_for(key))


# --- Exact catalog refusals and inclusive bounds. ---

CASE = "Apply when a runner maps exit codes"
EXCLUDE = "Do not apply to display-only logs"


@pytest.mark.parametrize("value,ok", [
    (CASE + "; " + EXCLUDE, True),
    ("When reviewing ingress parsing. Not for unrelated route handlers", False),
    ("When reviewing ingress parsing; Not for unrelated route handlers", False),
    ("When reviewing ingress parsing, never for unrelated routes", False),
    ("When reviewing ingress parsing, MUST NOT run for unrelated routes", False),
    ("When reviewing ingress parsing, should not run for unrelated routes", False),
    ("When reviewing ingress parsing, does not apply to unrelated routes", False),
    ("When reviewing ingress parsing, NOT APPLICABLE to unrelated routes", False),
    ("When reviewing ingress parsing, excludes unrelated routes", False),
    ("Apply when reviewing ingress parsing; Do not apply to unrelated route handlers", True),
    ("Apply when reviewing ingress parsing; Never for unrelated route handlers", True),
    ("Apply when reviewing ingress parsing; Must not run for unrelated route handlers", True),
    ("Apply when retrieval returns no qualified lesson or fails and replacement guidance must not be invented; Do not apply when ranking alone is disputed", True),
    ("Apply when a dispatched workflow run never appears despite a trigger comment containing extra prose", True),
    ("When reviewing ingress parsing, Never for unrelated routes", False),
    # Embedded vetoes are rejected whatever punctuation precedes them, and
    # unrecognized clause-leading veto synonyms/prefixes never invert.
    ("When reviewing ingress parsing,Never for unrelated routes", False),
    ("When reviewing ingress parsing.Never for unrelated routes", False),
    ("When reviewing ingress parsing - never for unrelated routes", False),
    ("When reviewing ingress parsing — never for unrelated routes", False),
    ("When reviewing ingress parsing (never for unrelated routes)", False),
    ("When reviewing ingress parsing / never for unrelated routes", False),
    ("When reviewing ingress parsing but never for unrelated routes", False),
    ("When reviewing ingress parsing never for unrelated routes", False),
    ("When reviewing ingress parsing excludes unrelated routes", False),
    ("Apply when reviewing ingress parsing; - Never for unrelated routes", False),
    ('Apply when reviewing ingress parsing; "Never for unrelated routes"', False),
    ("Apply when reviewing ingress parsing; (Never for unrelated routes)", False),
    ("Apply when reviewing ingress parsing; Exclude unrelated routes", False),
    ("Apply when reviewing ingress parsing; Avoid unrelated routes", False),
    ("Apply when reviewing ingress parsing; Not apply to unrelated routes", False),
    ("When reviewing ingress parsing, don’t apply to unrelated routes", False),
    ("When reviewing ingress parsing, do  not  apply to unrelated routes", False),
    # CKR2 normalization agreement: curly/double-space exclusions are real
    # exclusions, so exclusion-only records have no positive case.
    ("Apply when reviewing ingress parsing; Don’t apply to unrelated routes", True),
    ("Apply when reviewing ingress parsing; Do  not  apply to unrelated routes", True),
    ("Don’t apply to unrelated handlers", False),
    ("Do  not  apply to unrelated handlers", False),
    # A path-shaped clause is file scope to CKR2, never the positive case.
    ("scripts/agent_os_notion_lessons_write/catalog.py; " + EXCLUDE, False),
    ("catalog.py; " + EXCLUDE, False),
    # Legitimate negative prose is not a veto.
    ("Apply when a workflow run, never appears despite a trigger, needs triage; " + EXCLUDE, True),
    ("Apply when guidance, must not be invented, is missing; " + EXCLUDE, True),
    # Unrecognized veto synonyms/contractions never invert, embedded or
    # clause-leading; descriptive prose with the same verbs stays valid.
    ("Apply when reviewing ingress parsing; Skip unrelated routes", False),
    ("Apply when reviewing ingress parsing; Omit unrelated routes", False),
    ("Apply when reviewing ingress parsing; Forbid unrelated routes", False),
    ("Apply when reviewing ingress parsing; Prohibit unrelated routes", False),
    ("Apply when reviewing ingress parsing; Refrain from unrelated routes", False),
    ("Apply when reviewing ingress parsing; Unsuitable for unrelated routes", False),
    ("Apply when reviewing ingress parsing; Inapplicable to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Irrelevant to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Not intended for unrelated routes", False),
    ("Apply when reviewing ingress parsing; Not meant for unrelated routes", False),
    ("Apply when reviewing ingress parsing; Not suitable for unrelated routes", False),
    ("Apply when reviewing ingress parsing; No application to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Doesn't apply to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Isn't applicable to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Cannot apply to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Can't use for unrelated routes", False),
    ("Apply when reviewing ingress parsing, doesn't apply to unrelated routes", False),
    ("Apply when reviewing ingress parsing.Exclude unrelated routes", False),
    ("Apply when reviewing ingress parsing!Exclude unrelated routes", False),
    ("Apply when reviewing ingress parsing?Avoid unrelated routes", False),
    ("Apply when the parser skips duplicate rows and omits empty ones; " + EXCLUDE, True),
    ("Apply when an agent cannot use the cache; " + EXCLUDE, True),
    ("Apply when reviewing ingress parsing; Except for unrelated routes", False),
    ("Apply when reviewing ingress parsing; Other than unrelated routes", False),
    ("Apply when reviewing ingress parsing; Not relevant to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Out of scope for unrelated routes", False),
    ("Apply when reviewing ingress parsing; Shouldn't apply to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Mustn't apply to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Wouldn't apply to unrelated routes", False),
    ("Apply when reviewing ingress parsing; • Exclude unrelated routes", False),
    ("Apply when reviewing ingress parsing; * Skip unrelated routes", False),
    ("Apply when reviewing ingress parsing; “Exclude unrelated routes”", False),
    ("Apply when reviewing ingress parsing but skip unrelated routes", False),
    ("Apply when reviewing ingress parsing and exclude unrelated routes", False),
    ("Apply when reviewing ingress parsing, except unrelated routes", False),
    ("Apply when reviewing ingress parsing, shouldn't apply to unrelated routes", False),
    ("Apply when reviewing ingress parsing; Excluding unrelated routes", False),
    ("Apply when reviewing ingress parsing; Forbidden for unrelated routes", False),
    ("Apply when reviewing ingress parsing; Apart from unrelated routes", False),
    ("Apply when reviewing ingress parsing; Not required for unrelated routes", False),
    ("x" * 512, True), ("x" * 513, False),
    ("; ".join(f"Case {n}" for n in "ABCDEFGH"), True),
    ("; ".join(f"Case {n}" for n in "ABCDEFGHI"), False),
    ("Apply when QA runs; CI", True),                 # a case of capitals only
    ("apply when tests run; " + EXCLUDE.lower(), True),  # lower case only
    ("Apply when a page has a://b", False),          # no link fragment
    ("Apply when tests run; see a://b", False),      # a link beside a plain case
    ("Scope: runners; " + EXCLUDE, False),           # no plain applicability
    (5, False), (None, False), ("", False),
])
def test_supporting_cases_bounds(value, ok):
    assert valid_supporting_cases(value) is ok


@pytest.mark.parametrize("name,value,ok", [
    ("Applies To", tuple(f"Tag {n}" for n in range(8)), True),
    ("Applies To", tuple(f"Tag {n}" for n in range(9)), False),
    ("Applies To", ("A",), True), ("Applies To", ("",), False),
    ("Applies To", ("n" * 100,), True), ("Applies To", ("n" * 101,), False),
    (SUPPORTING_SOURCE_LINKS, tuple(f"https://github.com/Blummer92/agent-os/issues/{n}" for n in range(1, 6)), True),
    (SUPPORTING_SOURCE_LINKS, tuple(f"https://github.com/Blummer92/agent-os/issues/{n}" for n in range(1, 7)), False),
    ("Guardrail", "x" * 512, True), ("Guardrail", "x" * 513, False),
    ("Area", "a" * 100, True), ("Area", "a" * 101, False),
    ("Area", " Testing", False), ("Area", "Testing ", False),
    (SUPPORTING_CASES, CASE, True),
])
def test_reviewed_value_bounds(name, value, ok):
    assert _valid_value(name, value) is ok


@pytest.mark.parametrize("entry_value,code", [
    ([], "reviewed-entry-shape-required"),
    ({"target_lesson_id": None}, "reviewed-entry-shape-required"),
    ({"target_lesson_id": 93, "properties": {"Area": "Testing"}}, "reviewed-target-lesson-id-invalid"),
    ({"target_lesson_id": "LL-0", "properties": {"Area": "Testing"}}, "reviewed-target-lesson-id-invalid"),
    ({"target_lesson_id": "LL-93", "properties": "Area"}, "reviewed-narrative-fields-required"),
    ({"target_lesson_id": "LL-93", "properties": {}}, "reviewed-narrative-fields-required"),
    ({"target_lesson_id": None, "properties": {"Area": "Testing"}}, "reviewed-narrative-fields-required"),
    ({"target_lesson_id": "LL-93", "properties": {"Status": "New"}}, "protected-activation-field-refused"),
    ({"target_lesson_id": "LL-93", "properties": {"Area": " Testing"}}, "reviewed-field-value-invalid"),
])
def test_validate_entry_refusals_have_exact_codes(entry_value, code):
    with pytest.raises(ValueError) as exc:
        validate_entry(entry_value)
    assert str(exc.value) == code


def test_unknown_request_has_exact_code():
    with pytest.raises(ValueError) as exc:
        entry_for("not-a-reviewed-request")
    assert str(exc.value) == "reviewed-request-unknown"


@pytest.mark.parametrize("ref,ok", [
    ("00_Governance/" + "x" * 498, True), ("00_Governance/" + "x" * 499, False),
    ("https://github.com/Blummer92/agent-os/issues/1", True),
    ("https://example.com/x", False), ("docs/notes.md", False),
])
def test_supporting_ref_bounds(ref, ok):
    assert _valid_supporting_ref(ref) is ok


def test_entry_values_converts_only_json_lists_of_list_fields():
    assert entry_values({
        "Applies To": ["Notion"], SUPPORTING_SOURCE_LINKS: ["00_Governance/a.md"],
        "Guardrail": ["kept as a list"], "Area": "Testing",
    }) == {
        "Applies To": ("Notion",), SUPPORTING_SOURCE_LINKS: ("00_Governance/a.md",),
        "Guardrail": ["kept as a list"], "Area": "Testing",
    }
    assert entry_values({SUPPORTING_SOURCE_LINKS: "00_Governance/a.md"}) == {
        SUPPORTING_SOURCE_LINKS: "00_Governance/a.md"}
