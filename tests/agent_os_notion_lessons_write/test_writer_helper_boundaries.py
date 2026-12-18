"""Source-grounded Notion writer helper regression tests (offline, no provider writes).

Covers bounded rich-text parsing, canonical property decoding, and page-state
rejection. This file tests genuine public validation invariants rather than
mutation IDs or the internal implementation of mutmut.
"""

from copy import deepcopy

import pytest

from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
from scripts.agent_os_notion_lessons_write.catalog import SUPPORTING_CASES, SUPPORTING_SOURCE_LINKS
from scripts.agent_os_notion_lessons_write.writer import (
    _create_protected_fields_safe, _lesson_id, _lesson_properties, _page, _text, _values,
    activation_prerequisites,
)
from tests.agent_os_notion_lessons_write.test_writer import PAGE_ID, REVISION, SOURCE_ID


def assert_blocked_exact(fn, code):
    with pytest.raises(WriteBlocked) as exc:
        fn()
    assert str(exc.value) == code


def text_item(value="x", *, fallback=None):
    return {
        "type": "text",
        "plain_text": value,
        "text": {"content": value if fallback is None else fallback},
    }


def canonical_page(*, revision=REVISION):
    return {
        "id": PAGE_ID,
        "parent": {"type": "data_source_id", "data_source_id": SOURCE_ID},
        "last_edited_time": revision,
        "archived": False,
        "is_archived": False,
        "in_trash": False,
    }


def property_page(name, kind, data):
    return {"properties": {name: {"type": kind, kind: data}}}


# Rich-text item-count bounds are inclusive at 100, exclusive at 101.
@pytest.mark.parametrize("count", [0, 1, 99, 100])
def test_text_accepts_at_most_one_hundred_items(count):
    assert _text([text_item("a") for _ in range(count)]) == "a" * count


@pytest.mark.parametrize("count", [101, 102])
def test_text_rejects_oversize_item_collections(count):
    assert_blocked_exact(lambda: _text([text_item("x") for _ in range(count)]),
                         "malformed-page-properties")


@pytest.mark.parametrize("invalid", [42, None, ["x"], {"type": "mention", "plain_text": "x"}])
def test_text_non_text_items_fail_with_finite_code(invalid):
    assert_blocked_exact(lambda: _text([invalid]), "non-text-lesson-content")


def test_text_agreeing_representations_preserve_chunk_boundaries():
    items = [text_item("authoritative", fallback="authoritative"),
             text_item(" source", fallback=" source")]
    assert _text(items) == "authoritative source"


def test_text_conflicting_representations_fail_closed():
    assert_blocked_exact(
        lambda: _text([text_item("authoritative", fallback="different")]),
        "inconsistent-page-text",
    )


def test_text_plain_text_without_nested_text_is_valid():
    assert _text([{"type": "text", "plain_text": "already-rendered"}]) == "already-rendered"


@pytest.mark.parametrize("invalid", [None, 9, {"value": "x"}])
def test_text_rejects_non_string_content_with_correct_diagnostic(invalid):
    assert_blocked_exact(lambda: _text([text_item(invalid)]), "malformed-page-properties")


@pytest.mark.parametrize("text", ["bare", None, ["x"]])
def test_text_rejects_a_non_mapping_text_object_with_exact_code(text):
    item = {"type": "text", "plain_text": "x", "text": text}
    assert_blocked_exact(lambda: _text([item]), "malformed-page-properties")


@pytest.mark.parametrize("size", [0, 1, 1999, 2000])
def test_text_accepted_content_character_limit(size):
    assert _text([text_item("x" * size)]) == "x" * size


@pytest.mark.parametrize("size", [2001, 2002])
def test_text_oversize_content_has_exact_diagnostic(size):
    assert_blocked_exact(lambda: _text([text_item("x" * size)]),
                         "malformed-page-properties")


@pytest.mark.parametrize("bad", [None, [], "not-a-mapping"])
def test_values_rejects_non_mapping_properties_with_finite_diagnostic(bad):
    assert_blocked_exact(lambda: _values({"properties": bad}, ("Area",)),
                         "malformed-page-properties")


@pytest.mark.parametrize("bad", [None, "not-an-array", {"rich_text": []}])
def test_values_supporting_links_require_list_with_exact_diagnostic(bad):
    row = property_page(SUPPORTING_SOURCE_LINKS, "rich_text", bad)
    assert_blocked_exact(lambda: _values(row, (SUPPORTING_SOURCE_LINKS,)),
                         "malformed-page-properties")


def test_values_supporting_links_do_not_skip_subsequent_metadata():
    link = "https://github.com/Blummer92/agent-os/issues/3305"
    row = {
        "properties": {
            SUPPORTING_SOURCE_LINKS: {"type": "rich_text", "rich_text": [text_item(link)]},
            "Area": {"type": "select", "select": {"name": "Governance"}},
        }
    }
    assert _values(row, (SUPPORTING_SOURCE_LINKS, "Area")) == {
        SUPPORTING_SOURCE_LINKS: (link,), "Area": "Governance"
    }


@pytest.mark.parametrize("bad", [None, "string-not-list", {"name": "one"}, 7])
def test_values_multi_select_rejects_non_list_with_finite_diagnostic(bad):
    row = property_page("Applies To", "multi_select", bad)
    assert_blocked_exact(lambda: _values(row, ("Applies To",)),
                         "malformed-page-properties")


@pytest.mark.parametrize("count", [0, 1, 99, 100])
def test_values_multi_select_accepts_up_to_one_hundred_options(count):
    names = tuple(f"lesson {n}" for n in range(count))
    row = property_page("Applies To", "multi_select", [{"name": name} for name in names])
    assert _values(row, ("Applies To",)) == {"Applies To": names}


@pytest.mark.parametrize("count", [101, 102])
def test_values_multi_select_rejects_oversize_with_exact_diagnostic(count):
    row = property_page("Applies To", "multi_select", [{"name": "lesson"}] * count)
    assert_blocked_exact(lambda: _values(row, ("Applies To",)),
                         "malformed-page-properties")


@pytest.mark.parametrize("bad", [None, [], 23, "not-a-page"])
def test_page_requires_mapping_with_finite_reason_code(bad):
    assert_blocked_exact(lambda: _page(bad, SOURCE_ID), "malformed-page")


@pytest.mark.parametrize("flag", ["archived", "is_archived", "in_trash"])
def test_page_any_inactive_flag_blocks_with_exact_reason(flag):
    record = canonical_page()
    record[flag] = True
    assert_blocked_exact(lambda: _page(record, SOURCE_ID, PAGE_ID), "inactive-page")


def test_page_active_page_preserves_exact_identity():
    assert _page(deepcopy(canonical_page()), SOURCE_ID, PAGE_ID) == PAGE_ID

# --- Exact decoding of the reviewed fields the guarded writer compares. ---
# A changed refusal code or a relaxed bound here changes which pages the
# writer treats as already holding the reviewed lesson.
CASES = "Apply when a runner maps exit codes to a verdict; Do not apply to display-only logs"
LINK = "https://github.com/Blummer92/agent-os/issues/3305"


def cases_page(items):
    return property_page(SUPPORTING_CASES, "rich_text", items)


def case_segment(value, **extra):
    return {"type": "text", "text": {"content": value}, **extra}


@pytest.mark.parametrize("prop", [None, {"type": "select", "select": None}, "rich_text"])
def test_values_property_type_mismatch_has_exact_code(prop):
    row = {"properties": {"Guardrail": prop}}
    assert_blocked_exact(lambda: _values(row, ("Guardrail",)), "page-property-type-mismatch")


@pytest.mark.parametrize("name,kind,data", [
    ("Lesson Learned", "title", [text_item("t")]),
    ("Guardrail", "rich_text", [text_item("g")]),
    ("Applies To", "multi_select", [{"name": "Notion"}]),
])
@pytest.mark.parametrize("more", [{"has_more": True}, {"next_cursor": "c-2"}])
def test_values_paginated_text_and_options_are_incomplete(name, kind, data, more):
    row = property_page(name, kind, data)
    row["properties"][name].update(more)
    assert_blocked_exact(lambda: _values(row, (name,)), "incomplete-page-property")


def test_values_pagination_markers_do_not_apply_to_single_values():
    row = {"properties": {"Area": {"type": "select", "select": {"name": "Testing"},
                                   "has_more": True, "next_cursor": "c-2"}}}
    assert _values(row, ("Area",)) == {"Area": "Testing"}


def test_values_empty_cases_are_refused_unless_comparing_a_page_before_update():
    row = cases_page([])
    row["properties"]["Area"] = {"type": "select", "select": {"name": "Testing"}}
    assert_blocked_exact(lambda: _values(row, (SUPPORTING_CASES,)), "malformed-supporting-cases")
    assert _values(row, (SUPPORTING_CASES, "Area"), allow_old_cases=True) == {
        SUPPORTING_CASES: "", "Area": "Testing"}


def test_values_legacy_link_cases_compare_empty_only_before_update():
    row = cases_page([case_segment("DIRECT: " + LINK)])
    assert _values(row, (SUPPORTING_CASES,), allow_old_cases=True) == {SUPPORTING_CASES: ""}
    assert_blocked_exact(lambda: _values(row, (SUPPORTING_CASES,)), "malformed-supporting-cases")


def test_values_current_cases_keep_their_text_before_update():
    row = cases_page([case_segment(CASES[:20]), case_segment(CASES[20:])])
    assert _values(row, (SUPPORTING_CASES,), allow_old_cases=True) == {SUPPORTING_CASES: CASES}
    assert _values(row, (SUPPORTING_CASES,)) == {SUPPORTING_CASES: CASES}


@pytest.mark.parametrize("count", [1, 20])
def test_values_cases_accept_one_to_twenty_segments(count):
    width = -(-len(CASES) // count)
    parts = [CASES[i:i + width] for i in range(0, len(CASES), width)]
    parts += [""] * (count - len(parts))
    assert _values(cases_page([case_segment(p) for p in parts]), (SUPPORTING_CASES,)) == {
        SUPPORTING_CASES: CASES}


@pytest.mark.parametrize("items", [
    None, "not-a-list",
    [case_segment(CASES)] + [case_segment("")] * 20,
    ["segment"], [{"type": "mention", "text": {"content": CASES}}],
    [{"type": "text", "text": "flat"}], [{"type": "text", "text": {"content": 7}}],
    [case_segment(CASES, href=LINK)],
    [{"type": "text", "text": {"content": CASES, "link": {"url": LINK}}}],
    [case_segment(CASES, plain_text="Rendered differently; Do not apply here")],
    [case_segment("https://github.com/Blummer92/agent-os/pull/1")],
])
def test_values_malformed_cases_have_exact_code(items):
    assert_blocked_exact(lambda: _values(cases_page(items), (SUPPORTING_CASES,)),
                         "malformed-supporting-cases")


def test_values_cases_without_rendered_text_use_content():
    assert _values(cases_page([case_segment(CASES)]), (SUPPORTING_CASES,)) == {
        SUPPORTING_CASES: CASES}


def links_page(items):
    return property_page(SUPPORTING_SOURCE_LINKS, "rich_text", items)


def test_values_supporting_link_without_nested_text_is_read():
    row = links_page([{"type": "text", "plain_text": LINK}])
    assert _values(row, (SUPPORTING_SOURCE_LINKS,)) == {SUPPORTING_SOURCE_LINKS: (LINK,)}


def test_values_supporting_link_with_empty_nested_text_is_read():
    row = links_page([{"type": "text", "plain_text": LINK, "text": {}}])
    assert _values(row, (SUPPORTING_SOURCE_LINKS,)) == {SUPPORTING_SOURCE_LINKS: (LINK,)}


def test_values_supporting_link_accepts_exactly_512_characters():
    ref = "08_Tooling/" + "x" * 501
    assert _values(links_page([text_item(ref)]), (SUPPORTING_SOURCE_LINKS,)) == {
        SUPPORTING_SOURCE_LINKS: (ref,)}


@pytest.mark.parametrize("items", [
    [text_item("   ")], [text_item("08_Tooling/" + "x" * 502)], [text_item(LINK), text_item(LINK)],
    [{**text_item(LINK), "href": "https://example.com/"}],
    [{"type": "text", "plain_text": LINK, "text": {"content": LINK, "link": {"url": "https://example.com/"}}}],
])
def test_values_malformed_supporting_links_have_exact_code(items):
    assert_blocked_exact(lambda: _values(links_page(items), (SUPPORTING_SOURCE_LINKS,)),
                         "malformed-duplicate-source-state")


def test_values_multi_select_rejects_one_hundred_and_one_distinct_options():
    row = property_page("Applies To", "multi_select", [{"name": f"o{n}"} for n in range(101)])
    assert_blocked_exact(lambda: _values(row, ("Applies To",)), "malformed-page-properties")


@pytest.mark.parametrize("size", [1, 100])
def test_values_option_names_accept_one_to_one_hundred_characters(size):
    row = property_page("Applies To", "multi_select", [{"name": "n" * size}])
    assert _values(row, ("Applies To",)) == {"Applies To": ("n" * size,)}


@pytest.mark.parametrize("options", [
    ["Notion"], [{"name": None}], [{"name": ""}], [{"name": "n" * 101}],
    [{"name": " Notion "}], [{"name": "Notion"}, {"name": "Notion"}],
])
def test_values_malformed_options_have_exact_code(options):
    row = property_page("Applies To", "multi_select", options)
    assert_blocked_exact(lambda: _values(row, ("Applies To",)), "malformed-page-properties")


def test_lesson_properties_link_only_github_supporting_refs():
    refs = (LINK, "08_Tooling/agent-os-execution-service/docs/CKR6_4333.md")
    assert _lesson_properties({SUPPORTING_SOURCE_LINKS: refs}) == {SUPPORTING_SOURCE_LINKS: {"rich_text": [
        {"type": "text", "text": {"content": LINK, "link": {"url": LINK}}},
        {"type": "text", "text": {"content": refs[1]}},
    ]}}


@pytest.mark.parametrize("lesson", [
    {"Status": "Active"}, {"Guardrail": "Ask first", "Surface Before Work?": True},
])
def test_lesson_properties_refuse_owner_activation_fields_by_code(lesson):
    assert_blocked_exact(lambda: _lesson_properties(lesson), "protected-activation-field-refused")


def protected_page(status=None, surface=False, *, status_type="select", surface_type="checkbox"):
    return {"properties": {
        "Status": {"type": status_type, "select": status},
        "Surface Before Work?": {"type": surface_type, "checkbox": surface},
    }}


@pytest.mark.parametrize(("page", "require_new", "expected"), [
    (protected_page(), False, True),
    (protected_page({"name": "New"}), False, True),
    (protected_page({"name": "New"}), True, True),
    (protected_page(), True, False),                       # a fresh draft must say New
    (protected_page(), None, False),                       # only an explicit False relaxes it
    (protected_page({"name": "Active"}), False, False),    # activated by default
    (protected_page({"name": "Active"}), True, False),
    (protected_page(surface=True), False, False),
    (protected_page(status_type="rich_text"), False, False),
    (protected_page(surface_type="rich_text"), False, False),
    ({"properties": {"Surface Before Work?": {"type": "checkbox", "checkbox": False}}}, False, False),
    ({"properties": {"Status": {"type": "select", "select": None}}}, False, False),
    ({}, False, False),
    ({"properties": None}, False, False),
])
def test_created_page_cannot_arrive_with_owner_activation(page, require_new, expected):
    assert _create_protected_fields_safe(page, require_new=require_new) is expected


@pytest.mark.parametrize(("data", "kind", "expected"), [
    ({"prefix": "LL", "number": 93}, "unique_id", "LL-93"),
    ({"prefix": "XX", "number": 93}, "unique_id", None),     # another sequence
    ({"prefix": "LL", "number": "93"}, "unique_id", None),
    ({"prefix": None, "number": None}, "unique_id", None),
    (None, "unique_id", None),
    (93, "number", None),
])
def test_lesson_id_reads_only_a_canonical_ll_unique_id(data, kind, expected):
    assert _lesson_id(property_page("Lesson ID", kind, data)) == expected


def test_lesson_id_of_a_page_without_properties_is_none():
    assert _lesson_id({}) is None


OWNER_ONLY = ["Status", "Surface Before Work?"]
REVIEWED = ["Area", "Learning Type", "Source Link"]


def activation_page(**changes):
    props = {
        "Area": {"type": "select", "select": {"name": "Governance"}},
        "Learning Type": {"type": "select", "select": {"name": "Mistake"}},
        "Status": {"type": "select", "select": {"name": "Active"}},
        "Source Link": {"type": "url", "url": LINK},
        "Surface Before Work?": {"type": "checkbox", "checkbox": True},
    }
    props.update(changes)
    return {"properties": props}


def gaps(owner=(), reviewed=()):
    return {"required_fields_present": not (owner or reviewed),
            "missing_owner_activation": list(owner), "missing_reviewed_metadata": list(reviewed)}


@pytest.mark.parametrize(("page", "expected"), [
    (activation_page(), gaps()),
    (None, gaps(OWNER_ONLY, REVIEWED)),
    ({}, gaps(OWNER_ONLY, REVIEWED)),
    ({"properties": []}, gaps(OWNER_ONLY, REVIEWED)),
    (activation_page(Area="Governance"), gaps(reviewed=["Area"])),
    (activation_page(Area={"type": "select", "select": {"name": "  "}}), gaps(reviewed=["Area"])),
    (activation_page(**{"Learning Type": {"type": "select", "select": None}}), gaps(reviewed=["Learning Type"])),
    (activation_page(Status={"type": "select", "select": {"name": 7}}), gaps(owner=["Status"])),
    (activation_page(**{"Source Link": {"type": "url", "url": None}}), gaps(reviewed=["Source Link"])),
    (activation_page(**{"Source Link": {"type": "url", "url": "   "}}), gaps(reviewed=["Source Link"])),
    (activation_page(**{"Source Link": LINK}), gaps(reviewed=["Source Link"])),
    (activation_page(**{"Surface Before Work?": {"type": "checkbox", "checkbox": False}}),
     gaps(owner=["Surface Before Work?"])),
])
def test_activation_prerequisites_names_each_missing_field_exactly(page, expected):
    assert activation_prerequisites(page) == expected
