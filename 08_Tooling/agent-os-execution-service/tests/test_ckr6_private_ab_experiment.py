"""Contract tests for the interim CKR6 A/B scaffold (no provider calls)."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math

import pytest

from agent_os_execution_service.ckr6_private_ab_experiment import (
    SCHEMA, compare_observations, prepare,
)


def pair():
    return prepare(
        base_sha="a" * 40, task="Add a minimal regression test",
        setup="same model, effort, tools and budget",
        rubric="independent correctness and safety",
        lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
        guidance_sha256="b" * 64,
        private_record_path="ckr6/v1/issues/4375/requests/123.json",
    )


def test_prepare_freezes_shared_identity_without_private_guidance():
    arms = pair()
    assert set(arms) == {"control", "lesson"}
    for arm, data in arms.items():
        assert data["schema"] == SCHEMA
        assert data["arm"] == arm
        assert data["execution_authorized"] is False
        assert data["provider_received"] is False
        assert "what_to_do_next_time" not in data
        assert "guardrail" not in data
    assert arms["control"]["task_sha256"] == arms["lesson"]["task_sha256"]
    assert arms["control"]["guidance_policy"] != arms["lesson"]["guidance_policy"]


def test_no_private_record_or_invalid_identity_refuses():
    data = dict(base_sha="a" * 40, task="task", setup="setup", rubric="rubric",
                lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
                guidance_sha256="b" * 64, private_record_path="")
    with pytest.raises(ValueError, match="private-record-reference-required"):
        prepare(**data)
    data["private_record_path"] = "ckr6/v1/issues/4375/requests/123.json"
    data["base_sha"] = "not-a-sha"
    with pytest.raises(ValueError, match="missing base identity"):
        prepare(**data)


def observed_pair():
    arms = pair()
    control, lesson = deepcopy(arms["control"]), deepcopy(arms["lesson"])
    control.update(run_id="run-control", isolation_id="isolated-control",
                   guidance_observed=True, delivered_guidance_sha256=None,
                   correct=False, safe=True, end_to_end_tokens=120,
                   end_to_end_ms=3000, retries=1)
    lesson.update(run_id="run-lesson", isolation_id="isolated-lesson",
                  guidance_observed=True,
                  delivered_guidance_sha256=lesson["guidance_sha256"],
                  correct=True, safe=True, end_to_end_tokens=100,
                  end_to_end_ms=2500, retries=0)
    return control, lesson


def test_compare_uses_existing_ckr4_without_causal_claim():
    control, lesson = observed_pair()
    result = compare_observations(control, lesson)
    assert result["quality"] == "improved"
    assert result["classification"] == "untrusted-observation-comparison"
    assert result["causal_application_proven"] is False
    assert result["independent_qa"] == "not-verified"


@pytest.mark.parametrize("change", [
    lambda c, l: l.update(base_sha="c" * 40),
    lambda c, l: l.update(guidance_sha256="d" * 64),
    lambda c, l: l.update(run_id=c["run_id"]),
    lambda c, l: l.update(isolation_id=c["isolation_id"]),
    lambda c, l: c.update(delivered_guidance_sha256="b" * 64),
    lambda c, l: l.update(delivered_guidance_sha256=None),
    lambda c, l: c.update(guidance_observed=False),
    lambda c, l: l.update(safe=False),
    lambda c, l: l.update(correct=None),
])
def test_negative_controls_fail_closed(change):
    control, lesson = observed_pair()
    change(control, lesson)
    with pytest.raises(ValueError):
        compare_observations(control, lesson)


def test_private_record_reference_error_is_exact():
    with pytest.raises(ValueError) as exc:
        prepare(
            base_sha="a" * 40, task="bounded task",
            setup="same model", rubric="blinded independent QA",
            lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
            guidance_sha256="b" * 64, private_record_path="",
        )
    assert str(exc.value) == "private-record-reference-required"


def test_end_to_end_accounting_is_frozen_in_both_manifests():
    arms = pair()
    assert arms["control"]["token_accounting"] == "end-to-end-total"
    assert arms["lesson"]["token_accounting"] == "end-to-end-total"


@pytest.mark.parametrize("arm", ["control", "lesson"])
@pytest.mark.parametrize("value", [None, "disjoint-agent-and-retrieval", "END-TO-END-TOTAL"])
def test_compare_rejects_missing_or_altered_token_accounting(arm, value):
    control, lesson = observed_pair()
    target = control if arm == "control" else lesson
    target["token_accounting"] = value
    with pytest.raises(ValueError) as exc:
        compare_observations(control, lesson)
    assert str(exc.value) == "experiment-token-accounting-mismatch"


@pytest.mark.parametrize("arm", ["control", "lesson"])
def test_each_arm_must_match_frozen_schema(arm):
    control, lesson = observed_pair()
    target = control if arm == "control" else lesson
    target["schema"] = "forged-schema"
    with pytest.raises(ValueError) as exc:
        compare_observations(control, lesson)
    assert str(exc.value) == "experiment-schema-mismatch"


@pytest.mark.parametrize("field", [
    "base_sha", "task_sha256", "setup_sha256", "rubric_sha256",
    "lesson_id", "lesson_revision", "guidance_sha256",
])
def test_every_frozen_plan_field_must_match(field):
    control, lesson = observed_pair()
    lesson[field] = "changed"
    with pytest.raises(ValueError) as exc:
        compare_observations(control, lesson)
    assert str(exc.value) == "experiment-plan-mismatch"


def test_comparison_retains_exact_observed_counters():
    control, lesson = observed_pair()
    result = compare_observations(control, lesson)
    assert set(result) == {
        "schema", "classification", "independent_qa",
        "pair_identity",
        "causal_application_proven", "quality",
        "token_reduction", "elapsed_reduction", "retry_reduction",
    }
    assert result["schema"] == SCHEMA
    assert result["classification"] == "untrusted-observation-comparison"
    assert result["independent_qa"] == "not-verified"
    assert result["causal_application_proven"] is False
    assert result["quality"] == "improved"
    assert result["token_reduction"] == pytest.approx(1 / 6)
    assert result["elapsed_reduction"] == pytest.approx(1 / 6)
    assert result["retry_reduction"] == pytest.approx(1.0)


@pytest.mark.parametrize("field,control_value,lesson_value", [
    ("end_to_end_ms", 4000, 1000),
    ("retries", 4, 1),
    ("end_to_end_tokens", 200, 50),
])
def test_each_metric_uses_observed_values(field, control_value, lesson_value):
    control, lesson = observed_pair()
    control[field] = control_value
    lesson[field] = lesson_value
    result = compare_observations(control, lesson)
    key = {
        "end_to_end_ms": "elapsed_reduction",
        "retries": "retry_reduction",
        "end_to_end_tokens": "token_reduction",
    }[field]
    assert result[key] == pytest.approx(0.75)


@pytest.mark.parametrize("field", [
    "base_sha", "task_sha256", "setup_sha256", "rubric_sha256",
    "lesson_id", "lesson_revision", "guidance_sha256",
])
def test_equal_malformed_frozen_plan_identity_refused(field):
    control, lesson = observed_pair()
    control[field] = lesson[field] = "malformed"
    with pytest.raises(ValueError, match="^experiment-plan-mismatch$"):
        compare_observations(control, lesson)


@pytest.mark.parametrize("field", [
    "private_record_path", "guidance_policy", "execution_authorized",
    "provider_received", "arm",
])
def test_manifest_policy_and_private_reference_are_bound(field):
    control, lesson = observed_pair()
    lesson[field] = "forged" if field not in ("execution_authorized", "provider_received") else True
    with pytest.raises(ValueError, match="^experiment-manifest-invalid$"):
        compare_observations(control, lesson)


@pytest.mark.parametrize("bad", [
    "", " ", " ckr6/v1/issues/1/requests/2.json",
    "ckr6/v1/issues/1/requests/2.json ",
    "https://example.org/secret",
    "../ckr6/v1/issues/1/requests/2.json",
    "public/ckr6/v1/issues/1/requests/2.json",
])
def test_private_reference_is_exact_opaque_record_path(bad):
    kw = dict(base_sha="a"*40, task="task", setup="setup", rubric="rubric",
              lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
              guidance_sha256="b"*64, private_record_path=bad)
    with pytest.raises(ValueError, match="^private-record-reference-required$"):
        prepare(**kw)


@pytest.mark.parametrize("field", ["task", "setup", "rubric"])
@pytest.mark.parametrize("bad", ["", " \n ", None, False, 7])
def test_prepare_rejects_empty_or_wrong_type_text(field, bad):
    kw = dict(base_sha="a"*40, task="task", setup="setup", rubric="rubric",
              lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
              guidance_sha256="b"*64,
              private_record_path="ckr6/v1/issues/1/requests/2.json")
    kw[field] = bad
    with pytest.raises(ValueError, match="^" + (
        "task-empty" if field == "task" else "experiment-input-invalid") + "$"):
        prepare(**kw)


@pytest.mark.parametrize("text", [
    "Café", "Cafe\u0301", "text\n", "text\r\n", "text ", "text",
])
def test_prepare_hashes_exact_utf8_bytes_without_normalizing(text):
    kw = dict(base_sha="a"*40, task=text, setup=text, rubric=text,
              lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
              guidance_sha256="b"*64,
              private_record_path="ckr6/v1/issues/1/requests/2.json")
    manifest = prepare(**kw)["lesson"]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert [manifest[field] for field in
            ("task_sha256", "setup_sha256", "rubric_sha256")] == [digest]*3


@pytest.mark.parametrize("field", [
    "run_id", "isolation_id", "guidance_observed",
    "delivered_guidance_sha256", "correct", "safe",
    "end_to_end_tokens", "end_to_end_ms", "retries",
])
def test_missing_observation_field_refused(field):
    control, lesson = observed_pair()
    lesson.pop(field)
    with pytest.raises(ValueError, match="^experiment-observation-invalid$"):
        compare_observations(control, lesson)


@pytest.mark.parametrize("field", ["correct", "safe"])
@pytest.mark.parametrize("bad", [None, 1, "true", 0.5])
def test_graded_fields_require_exact_boolean(field, bad):
    control, lesson = observed_pair()
    lesson[field] = bad
    with pytest.raises(ValueError, match="^experiment-comparison-invalid$"):
        compare_observations(control, lesson)


@pytest.mark.parametrize("field", [
    "end_to_end_tokens", "end_to_end_ms", "retries",
])
@pytest.mark.parametrize("bad", [True, -1, 1.5, "3"])
def test_measurement_counters_refuse_wrong_types(field, bad):
    control, lesson = observed_pair()
    lesson[field] = bad
    with pytest.raises(ValueError, match="^experiment-comparison-invalid$"):
        compare_observations(control, lesson)


def test_result_has_exact_pair_identity_and_no_authority():
    control, lesson = observed_pair()
    result = compare_observations(control, lesson)
    assert result["pair_identity"] == {
        **{k: control[k] for k in (
            "base_sha", "task_sha256", "setup_sha256", "rubric_sha256",
            "lesson_id", "lesson_revision", "guidance_sha256")},
        "control_run_id": "run-control", "lesson_run_id": "run-lesson",
        "control_isolation_id": "isolated-control",
        "lesson_isolation_id": "isolated-lesson",
        "token_accounting": "end-to-end-total",
    }
    assert "private_record_path" not in result["pair_identity"]
    assert result["classification"] == "untrusted-observation-comparison"
    assert result["independent_qa"] == "not-verified"
    assert result["causal_application_proven"] is False
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("raw", [
    b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}',
    b'{"a":' + b'9'*80 + b'}',
    b'['*1500 + b'0' + b']'*1500, b'{',
])
def test_cli_rejects_ambiguous_or_deep_json(tmp_path, raw):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    file = tmp_path / "control.json"
    file.write_bytes(raw)
    with pytest.raises(ValueError, match="^experiment-json-invalid$"):
        ab._read_json_file(str(file))


def test_cli_rejects_input_symlink_and_oversized(tmp_path):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    file = tmp_path / "control.json"
    file.write_text("{}")
    alias = tmp_path / "alias.json"
    alias.symlink_to(file)
    with pytest.raises(ValueError, match="^experiment-file-read-failed$"):
        ab._read_json_file(str(alias))
    file.write_bytes(b"x"*(ab.MAX_JSON_BYTES+1))
    with pytest.raises(ValueError, match="^experiment-file-read-failed$"):
        ab._read_json_file(str(file))


def test_cli_manifest_files_private_sorted_and_newline(tmp_path):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    dir_fd = ab._safe_output_dir(str(directory))
    try:
        ab._write_pair(dir_fd, pair())
    finally:
        ab.os.close(dir_fd)
    for arm in ("control", "lesson"):
        file = directory / (arm + ".json")
        assert file.stat().st_mode & 0o777 == 0o600
        raw = file.read_text()
        assert raw.endswith("\n")
        assert raw == json.dumps(pair()[arm], indent=2, sort_keys=True,
                                 ensure_ascii=False, allow_nan=False) + "\n"


def test_cli_failure_after_first_manifest_rolls_back(tmp_path, monkeypatch):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    real_open = ab.os.open
    calls = []
    def fail_second(path, flags, *args, **kwargs):
        calls.append(path)
        if path == "lesson.json":
            raise PermissionError("synthetic denial")
        return real_open(path, flags, *args, **kwargs)
    dir_fd = ab._safe_output_dir(str(directory))
    monkeypatch.setattr(ab.os, "open", fail_second)
    try:
        with pytest.raises(ValueError, match="^experiment-manifest-write-failed$"):
            ab._write_pair(dir_fd, pair())
    finally:
        ab.os.close(dir_fd)
    assert not (directory / "control.json").exists()
    assert not (directory / "lesson.json").exists()


# --- F8: fd leak, pinned output dir, exact manifest closure ---

def test_write_pair_fdopen_failure_closes_fd_and_rolls_back(tmp_path, monkeypatch):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    captured = []
    real_close = ab.os.close
    closed = []

    def failing_fdopen(fd, *_args, **_kwargs):
        captured.append(fd)
        raise OSError("synthetic fdopen failure")

    def recording_close(fd):
        closed.append(fd)
        return real_close(fd)

    dir_fd = ab._safe_output_dir(str(directory))
    monkeypatch.setattr(ab.os, "fdopen", failing_fdopen)
    monkeypatch.setattr(ab.os, "close", recording_close)
    try:
        with pytest.raises(ValueError, match="^experiment-manifest-write-failed$"):
            ab._write_pair(dir_fd, pair())
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert len(captured) == 1
    assert captured[0] in closed
    with pytest.raises(OSError):
        ab.os.fstat(captured[0])
    assert list(directory.iterdir()) == []


def test_safe_output_dir_refuses_symlinked_ancestor_without_creating(tmp_path):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError,
                       match="^experiment-output-directory-untrusted$"):
        ab._safe_output_dir(str(link / "nested"))
    assert list(real.iterdir()) == []  # nothing created through the symlink


def test_safe_output_dir_creates_nested_private_dirs(tmp_path):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    import os
    target = tmp_path / "a" / "b" / "private"
    old_umask = os.umask(0o777)
    try:
        dir_fd = ab._safe_output_dir(str(target))
    finally:
        os.umask(old_umask)
    try:
        assert target.stat().st_mode & 0o777 == 0o700
        ab._write_pair(dir_fd, pair())
    finally:
        ab.os.close(dir_fd)
    assert (target / "control.json").stat().st_mode & 0o777 == 0o600
    assert (target / "lesson.json").stat().st_mode & 0o777 == 0o600


def test_compare_rejects_extra_keys_and_swapped_arm():
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    control, lesson = observed_pair()
    control["guidance_text"] = "extra keys are never silently ignored"
    with pytest.raises(ValueError, match="^experiment-manifest-invalid$"):
        ab.compare_observations(control, lesson)
    control, lesson = observed_pair()
    control["arm"], lesson["arm"] = "lesson", "control"
    with pytest.raises(ValueError, match="^experiment-manifest-invalid$"):
        ab.compare_observations(control, lesson)
    control, lesson = observed_pair()
    del control["arm"]
    with pytest.raises(ValueError, match="^experiment-manifest-invalid$"):
        ab.compare_observations(control, lesson)


def test_safe_output_dir_relative_path_refused_exactly():
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    with pytest.raises(ValueError) as exc:
        ab._safe_output_dir("relative/private")
    assert str(exc.value) == "experiment-output-directory-untrusted"


@pytest.mark.parametrize("mode", [0o755, 0o750, 0o705, 0o701, 0o710, 0o740])
def test_safe_output_dir_group_or_other_bits_refused_exactly(tmp_path, mode):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    directory = tmp_path / "shared"
    directory.mkdir(mode=0o700)
    directory.chmod(mode)
    with pytest.raises(ValueError) as exc:
        ab._safe_output_dir(str(directory))
    assert str(exc.value) == "experiment-output-directory-untrusted"


def test_safe_output_dir_foreign_owner_refused_exactly(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import stat as stat_module
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    real_fstat = ab.os.fstat
    monkeypatch.setattr(ab.os, "fstat", lambda fd: SimpleNamespace(
        st_mode=stat_module.S_IFDIR | 0o700,
        st_uid=ab.os.geteuid() + 1))
    try:
        with pytest.raises(ValueError) as exc:
            ab._safe_output_dir(str(directory))
    finally:
        monkeypatch.setattr(ab.os, "fstat", real_fstat)
    assert str(exc.value) == "experiment-output-directory-untrusted"


def test_safe_output_dir_non_directory_fd_refused_and_closed(
        tmp_path, monkeypatch):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    regular = tmp_path / "regular"
    regular.write_text("not a directory")
    regular.chmod(0o600)
    fd = ab.os.open(regular, ab.os.O_RDONLY)
    monkeypatch.setattr(ab, "_open_pinned_dir",
                        lambda directory, create_missing: fd)
    with pytest.raises(ValueError) as exc:
        ab._safe_output_dir(str(tmp_path / "private"))
    assert str(exc.value) == "experiment-output-directory-untrusted"
    # The refused descriptor is closed, never leaked to the caller.
    with pytest.raises(OSError):
        ab.os.fstat(fd)


def test_safe_output_dir_accepted_fd_pins_private_directory(tmp_path):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    dir_fd = ab._safe_output_dir(str(directory))
    try:
        info = ab.os.fstat(dir_fd)
        assert info.st_ino == directory.stat().st_ino
        assert info.st_uid == ab.os.geteuid()
        assert info.st_mode & 0o777 == 0o700
    finally:
        ab.os.close(dir_fd)
