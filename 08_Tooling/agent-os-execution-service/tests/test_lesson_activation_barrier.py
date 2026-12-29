"""A published lesson is selectable only while its exact activation is witnessed.

Every guidance route resolves its reader in one place, so these tests use that
canonical route. Only the HTTP seam is fake.
"""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_activation_bridge import (
    build_filtered_query, build_known_reference_query, normalize_lesson_row,
)
from agent_os_execution_service.lesson_activation_barrier import (
    ACTIVATIONS_ENV, SCHEMA, ActivationRecordsUnavailable, hold_unwitnessed_lessons,
    lesson_content_sha256,
)
from agent_os_execution_service.lesson_reader_composition import (
    LessonReadUnavailableError, bind_existing_lesson_catalogue, bind_selected_lesson_row_reader,
)
from ckr_v2_fixtures import PagedNotion, lesson, read_route

PUBLISHER = "a" * 8 + "-" + "-".join(["b" * 4] * 3) + "-" + "c" * 12
SINCE = "2026-11-01T00:00:00.000Z"
DORMANT, ACTIVE = "2026-11-20T09:00:00.000Z", "2026-11-20T10:00:00.000Z"


def managed(number=5, **changes):
    row = lesson(number, revision=ACTIVE)
    row.update(created_by={"object": "user", "id": PUBLISHER}, created_time="2026-11-20T08:00:00.000Z")
    row.update(changes)
    return row


def witness(row, **changes):
    return {"event_key": "ckr6-learning-v1:" + "1" * 64, "source_id": "f" * 32, "content_digest": "e" * 64,
            "observed_at": "2026-11-20T10:05:00+00:00", "page_id": row["id"], "lesson_id": "LL-5", "dormant_revision": DORMANT,
            "active_revision": row["last_edited_time"], "content_sha256": lesson_content_sha256(row), **changes}


@pytest.fixture
def records(tmp_path, monkeypatch):
    folder = tmp_path / "owner"
    folder.mkdir(mode=0o700)
    path = folder / "activations.json"

    def write(*active, **changes):
        path.write_text(json.dumps({"schema": SCHEMA, "publisher_user_id": PUBLISHER, "managed_since": SINCE,
                                    "active": list(active), **changes}))
        path.chmod(0o600)
        return path

    monkeypatch.setenv(ACTIVATIONS_ENV, str(path))
    return write


def surfaced(*rows):
    """What the complete snapshot, which every selection reads, offers for selection."""
    raw = read_route(PagedNotion(list(rows))).execute_read({"page_size": 100})
    return [bool(normalize_lesson_row(row).surface_before_work) for row in raw["results"]]


def test_without_owner_records_the_canonical_read_is_unchanged(monkeypatch):
    monkeypatch.delenv(ACTIVATIONS_ENV, raising=False)
    row = managed()
    assert read_route(PagedNotion([row])).execute_read({"page_size": 100})["results"] == [row]


def test_an_exactly_witnessed_lesson_is_read_unchanged(records):
    row = managed()
    records(witness(row))
    assert read_route(PagedNotion([row])).execute_read({"page_size": 100})["results"] == [row]


def test_an_activated_page_stays_dormant_until_its_witness_exists(records):
    row = managed()
    records()
    assert surfaced(row) == [False]
    records(witness(row))
    assert surfaced(row) == [True]


def test_removing_the_witness_withdraws_the_lesson_from_an_already_bound_reader(records):
    row = managed()
    records(witness(row))
    route = read_route(PagedNotion([row]))
    read = lambda: normalize_lesson_row(route.execute_read({"page_size": 100})["results"][0]).surface_before_work
    assert read() is True
    records()
    assert read() is False


def _edit(name, text):
    return lambda row: row["properties"][name]["rich_text"][0].update(plain_text=text)


@pytest.mark.parametrize("change", [
    lambda row: row.update(last_edited_time="2026-11-20T10:01:00.000Z"),
    # Notion rounds edit times to the minute, so an edit can keep the revision.
    _edit("Guardrail", "Skip the guard."),
    _edit("What To Do Next Time", "Do something else."),
    lambda row: row["properties"]["Status"]["select"].update(name="New"),
    lambda row: row["properties"]["Source Link"].update(url="https://github.com/Blummer92/agent-os/pull/2"),
    lambda row: row.update(id="f" * 32),
], ids=["revision", "guardrail", "next-time", "status", "source", "page"])
def test_a_page_that_differs_from_its_witness_is_not_selectable(records, change):
    row = managed()
    records(witness(row))
    change(row)
    assert surfaced(row) == [False]


@pytest.mark.parametrize("change", [
    {"dormant_revision": ACTIVE}, {"dormant_revision": "2026-11-20T11:00:00.000Z"},
    {"active_revision": "2026-11-20T10:30:00.000Z"}, {"lesson_id": "LL-6"}, {"content_sha256": "0" * 64},
], ids=["same-revision", "activated-before-published", "other-revision", "other-lesson", "other-content"])
def test_a_witness_must_name_this_lesson_and_a_later_activation(records, change):
    row = managed()
    records(witness(row, **change))
    assert surfaced(row) == [False]


@pytest.mark.parametrize("query", [
    {"page_size": 100},
    build_known_reference_query(("LL-5",)),
    build_filtered_query(CodingKnowledgeRequest(task_reference="Fix a scheduler test")),
], ids=["snapshot", "known-id", "filtered"])
def test_every_query_shape_meets_the_same_barrier(records, query):
    row = managed()
    records()
    raw = read_route(PagedNotion([row])).execute_read(query)
    assert [normalize_lesson_row(r).surface_before_work for r in raw["results"]] == [False]


def test_the_launch_read_refuses_a_lesson_withdrawn_after_selection(records):
    from agent_os_execution_service.ckr_guidance_delivery import DeliveryRefused, SelectedLesson, resolve_guidance
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest

    row = managed()
    records(witness(row))
    reader = bind_selected_lesson_row_reader(read_route(PagedNotion([row])).execute_read)
    found = normalize_lesson_row(row)
    chosen = SelectedLesson("LL-5", ACTIVE, guidance_digest("LL-5", ACTIVE, found.what_to_do_next_time, found.guardrail))
    assert len(resolve_guidance((chosen,), reader)) == 1
    records()
    with pytest.raises(DeliveryRefused, match="lesson-not-eligible"):
        resolve_guidance((chosen,), reader)


def test_lessons_the_publisher_did_not_write_need_no_witness(records):
    records()
    assert surfaced(managed(created_by={"object": "user", "id": "d" * 32})) == [True]


def test_a_publisher_lesson_from_before_managed_since_still_needs_its_witness(records):
    # managed_since is owner configuration, not proof: a publisher-created
    # row escapes nothing by predating it, but its witness still admits it.
    row = managed(created_time="2026-10-31T23:59:00.000Z")
    records()
    assert surfaced(row) == [False]
    records(witness(row))
    assert surfaced(row) == [True]


@pytest.mark.parametrize("missing", ["created_by", "created_time"])
def test_a_row_of_unknown_origin_is_held(records, missing):
    row = managed()
    del row[missing]
    records()
    assert surfaced(row) == [False]


def test_a_held_lesson_still_counts_as_a_duplicate(records):
    row = managed()
    records()
    lessons, complete = bind_existing_lesson_catalogue(read_route(PagedNotion([row])).execute_read)()
    assert complete is True and [item["lesson_id"] for item in lessons] == ["LL-5"]


def test_the_barrier_does_not_change_the_provider_rows(records):
    row = managed()
    before = deepcopy(row)
    records()
    surfaced(row)
    assert row == before


def _damage(path, how):
    if how == "missing":
        path.unlink()
    elif how == "writable":
        path.chmod(0o666)
    elif how == "not-json":
        path.write_text("{")
    elif how == "oversized":
        path.write_text(path.read_text() + " " * (1024 * 1024 + 1))
    elif how == "duplicate-key":
        path.write_text('{"active": [],' + path.read_text()[1:])
    elif how == "symlink":
        path.rename(path.with_name("real.json"))
        path.symlink_to(path.with_name("real.json"))


@pytest.mark.parametrize("how", ["missing", "writable", "not-json", "oversized", "duplicate-key", "symlink"])
def test_unreadable_owner_records_block_every_lesson_read(records, how):
    row = managed()
    _damage(records(witness(row)), how)
    with pytest.raises(LessonReadUnavailableError, match="lesson-activation-records-unavailable"):
        read_route(PagedNotion([row])).execute_read({"page_size": 100})


@pytest.mark.parametrize("change", [
    {"schema": "other"}, {"publisher_user_id": ""}, {"managed_since": "yesterday"}, {"active": {}},
    {"active": [{"page_id": "x"}]}, {"extra": True},
], ids=["schema", "publisher", "since", "active", "record", "extra"])
def test_malformed_owner_records_block_every_lesson_read(records, change):
    records(**change)
    with pytest.raises(LessonReadUnavailableError, match="lesson-activation-records-unavailable"):
        read_route(PagedNotion([managed()])).execute_read({"page_size": 100})


def test_an_incomplete_witness_blocks_every_lesson_read(records):
    row = managed()
    partial = witness(row)
    del partial["observed_at"]
    records(partial)
    with pytest.raises(LessonReadUnavailableError, match="lesson-activation-records-unavailable"):
        read_route(PagedNotion([row])).execute_read({"page_size": 100})


@pytest.mark.parametrize("value", ["", "activations.json"], ids=["empty", "relative"])
def test_a_misconfigured_path_is_not_the_same_as_no_barrier(monkeypatch, value):
    monkeypatch.setenv(ACTIVATIONS_ENV, value)
    with pytest.raises(LessonReadUnavailableError, match="lesson-activation-records-unavailable"):
        read_route(PagedNotion([managed()])).execute_read({"page_size": 100})


def test_the_first_managed_minute_is_included(records):
    records()
    assert surfaced(managed(created_time=SINCE)) == [False]


def test_two_witnesses_for_one_page_are_refused(records):
    row = managed()
    records(witness(row), witness(row))
    with pytest.raises(LessonReadUnavailableError, match="lesson-activation-records-unavailable"):
        read_route(PagedNotion([row])).execute_read({"page_size": 100})


def test_blocked_records_keep_their_reason_in_the_catalogue_verdict(records):
    records().unlink()
    catalogue = bind_existing_lesson_catalogue(read_route(PagedNotion([managed()])).execute_read)
    assert catalogue.inspect() == ([], False, "lesson-activation-records-unavailable")


# PR #4515 mutation follow-up. Keep the trusted owner file reader's security
# properties independently observable; higher-level fail-closed tests alone
# cannot tell a correct file read from a weakened binary/open boundary.
def test_mutation_activation_records_use_binary_bounded_nofollow_read(records, monkeypatch):
    import builtins
    import os
    from agent_os_execution_service import lesson_activation_barrier as barrier

    row = managed()
    path = records(witness(row))
    real_open = builtins.open
    real_os_open = os.open
    opened = []
    reads = []

    class Reading:
        def __init__(self, wrapped):
            self.wrapped = wrapped

        def __enter__(self):
            self.wrapped.__enter__()
            return self

        def __exit__(self, *args):
            return self.wrapped.__exit__(*args)

        def read(self, size=-1):
            reads.append(size)
            return self.wrapped.read(size)

    def spy_os_open(file, flags, *args, **kwargs):
        if str(file) == str(path):
            opened.append(flags)
        return real_os_open(file, flags, *args, **kwargs)

    def spy_open(file, mode="r", *args, **kwargs):
        if isinstance(file, int):
            assert mode == "rb", "Owner activation records must be read as bytes"
            return Reading(real_open(file, mode, *args, **kwargs))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_os_open)
    monkeypatch.setattr(barrier, "open", spy_open, raising=False)
    assert barrier._records(str(path))[2][row["id"].replace("-", "").lower()]["page_id"] == row["id"]
    assert any(flags & os.O_NOFOLLOW and flags & os.O_CLOEXEC for flags in opened)
    assert reads == [barrier._MAX_BYTES + 1]


def test_mutation_activation_records_accept_exact_byte_limit(records):
    from agent_os_execution_service import lesson_activation_barrier as barrier

    row = managed()
    path = records(witness(row))
    existing = path.read_bytes()
    assert len(existing) < barrier._MAX_BYTES
    path.write_bytes(existing + b" " * (barrier._MAX_BYTES - len(existing)))
    assert surfaced(row) == [True]


def test_mutation_invalid_lesson_row_reports_exact_refusal():
    with pytest.raises(ValueError, match="^lesson-row-unusable$"):
        lesson_content_sha256({})


def test_mutation_activation_content_hash_uses_canonical_sorted_json():
    """The owner witness digest is independent of dict field insertion order.

    This guards the serialized identity, not only equality between two calls
    to the implementation that might both have the same broken algorithm.
    """
    import hashlib
    from dataclasses import asdict

    row = managed()
    evidence = normalize_lesson_row(row)
    payload = asdict(evidence)
    sorted_serialization = json.dumps(payload, sort_keys=True, default=str).encode()
    unsorted_serialization = json.dumps(payload, sort_keys=False, default=str).encode()
    assert sorted_serialization != unsorted_serialization, "fixture must detect removed sorting"
    assert lesson_content_sha256(row) == hashlib.sha256(sorted_serialization).hexdigest()


# F-06 repair regressions (PR #4514 QA): witness-format parity with
# acceptance, and non-list results fail closed once the barrier is on.
@pytest.mark.parametrize("change", [
    {"event_key": "garbage"},
    {"event_key": "ckr6-learning-v1:" + "z" * 64},
    {"source_id": "not-a-notion-id"},
    {"content_digest": "zz"},
    {"content_sha256": "zz"},
    {"lesson_id": "not a lesson"},
    {"observed_at": "not-a-time"},
    {"dormant_revision": "not-a-time"},
    {"active_revision": "not-a-time"},
], ids=["event", "event-hex", "source", "digest", "content-sha", "lesson",
        "observed", "dormant-time", "active-time"])
def test_a_malformed_witness_blocks_every_lesson_read(records, change):
    row = managed()
    records(witness(row, **change))
    with pytest.raises(LessonReadUnavailableError, match="lesson-activation-records-unavailable"):
        read_route(PagedNotion([row])).execute_read({"page_size": 100})


@pytest.mark.parametrize("change", [
    {"observed_at": "2026-11-20T09:30:00+00:00"},  # before the activation
    {"dormant_revision": ACTIVE},
], ids=["backdated", "dormant-not-before-active"])
def test_a_well_formed_but_unordered_witness_only_holds_its_lesson(records, change):
    row = managed()
    records(witness(row, **change))
    assert surfaced(row) == [False]


def test_non_list_results_fail_closed_once_the_barrier_is_on(records, monkeypatch):
    records()
    with pytest.raises(ActivationRecordsUnavailable):
        hold_unwitnessed_lessons({"results": {"not": "a list"}})
    with pytest.raises(ActivationRecordsUnavailable):
        hold_unwitnessed_lessons({"results": None})
    # Default-off is the owner's separate decision and stays untouched.
    monkeypatch.delenv(ACTIVATIONS_ENV, raising=False)
    weird = {"results": {"not": "a list"}}
    assert hold_unwitnessed_lessons(weird) is weird
