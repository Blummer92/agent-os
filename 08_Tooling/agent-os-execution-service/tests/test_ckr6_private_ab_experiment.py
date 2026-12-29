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


# --- survivor-targeted exactness: _manifest_pair / _write_pair / _rollback_pair ---

def _pair_dir(tmp_path):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return ab, directory, ab._safe_output_dir(str(directory))


@pytest.mark.parametrize("bad", [[], "manifest", None, 7])
@pytest.mark.parametrize("side", ["control", "lesson"])
def test_manifest_pair_single_non_dict_arm_refused_exactly(bad, side):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    control, lesson = observed_pair()
    if side == "control":
        control = bad
    else:
        lesson = bad
    with pytest.raises(ValueError) as exc:
        ab._manifest_pair(control, lesson)
    assert str(exc.value) == "experiment-manifest-invalid"


def test_manifest_pair_dict_subclass_refused_exactly():
    from agent_os_execution_service import ckr6_private_ab_experiment as ab

    class Forged(dict):
        pass

    control, lesson = observed_pair()
    with pytest.raises(ValueError) as exc:
        ab._manifest_pair(Forged(control), lesson)
    assert str(exc.value) == "experiment-manifest-invalid"


@pytest.mark.parametrize("field", [
    "base_sha", "task_sha256", "setup_sha256", "rubric_sha256",
    "lesson_id", "lesson_revision", "guidance_sha256",
])
@pytest.mark.parametrize("side", ["control", "lesson"])
def test_manifest_pair_missing_plan_field_refused_exactly(field, side):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    control, lesson = observed_pair()
    del (control if side == "control" else lesson)[field]
    with pytest.raises(ValueError) as exc:
        ab._manifest_pair(control, lesson)
    assert str(exc.value) == "experiment-plan-mismatch"


def test_write_pair_non_ascii_bytes_and_exact_open_contract(tmp_path, monkeypatch):
    ab, directory, dir_fd = _pair_dir(tmp_path)
    manifests = pair()
    manifests["control"]["lesson_id"] = "LL-café-☃"
    manifests["lesson"]["lesson_id"] = "LL-café-☃"
    stat_calls, open_calls, fsync_calls = [], [], []
    real_stat, real_open, real_fsync = ab.os.stat, ab.os.open, ab.os.fsync

    def recording_stat(path, *args, **kwargs):
        stat_calls.append((path, args, kwargs))
        return real_stat(path, *args, **kwargs)

    def recording_open(path, flags, *args, **kwargs):
        open_calls.append((path, flags, args, kwargs))
        return real_open(path, flags, *args, **kwargs)

    def recording_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(ab.os, "stat", recording_stat)
    monkeypatch.setattr(ab.os, "open", recording_open)
    monkeypatch.setattr(ab.os, "fsync", recording_fsync)
    try:
        ab._write_pair(dir_fd, manifests)
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    # Both arms pre-checked in the pinned dir, never following symlinks.
    assert stat_calls == [
        ("control.json", (), {"dir_fd": dir_fd, "follow_symlinks": False}),
        ("lesson.json", (), {"dir_fd": dir_fd, "follow_symlinks": False}),
    ]
    expected_flags = (ab.os.O_WRONLY | ab.os.O_CREAT | ab.os.O_EXCL
                      | ab.os.O_NOFOLLOW | ab.os.O_CLOEXEC)
    assert open_calls == [
        ("control.json", expected_flags, (0o600,), {"dir_fd": dir_fd}),
        ("lesson.json", expected_flags, (0o600,), {"dir_fd": dir_fd}),
    ]
    # File fsyncs precede the directory fsync, which is last and exact.
    assert len(fsync_calls) == 3
    assert fsync_calls[-1] == dir_fd
    assert all(fd != dir_fd for fd in fsync_calls[:2])
    for arm in ("control", "lesson"):
        raw = (directory / (arm + ".json")).read_bytes()
        assert "café-☃".encode("utf-8") in raw
        assert b"\\u00e9" not in raw and b"\\u2603" not in raw
        assert raw == (json.dumps(manifests[arm], indent=2, sort_keys=True,
                                  ensure_ascii=False, allow_nan=False)
                       + "\n").encode("utf-8")
        assert (directory / (arm + ".json")).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("mutate", [
    lambda m: m["control"].update(end_to_end_tokens=float("nan")),
    lambda m: m["lesson"].update(end_to_end_ms=float("inf")),
    lambda m: m.pop("lesson"),
    lambda m: m["control"].update(payload=object()),
])
def test_write_pair_unserializable_refused_before_creating(tmp_path, mutate):
    ab, directory, dir_fd = _pair_dir(tmp_path)
    manifests = pair()
    mutate(manifests)
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, manifests)
    finally:
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-write-failed"
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("existing", ["control.json", "lesson.json"])
def test_write_pair_existing_arm_refused_exactly_without_opening(
        tmp_path, monkeypatch, existing):
    ab, directory, dir_fd = _pair_dir(tmp_path)
    (directory / existing).write_text("pre-existing")
    opened = []
    monkeypatch.setattr(ab.os, "open",
                        lambda *a, **kw: opened.append(a) or pytest.fail(
                            "existing manifest must refuse before open"))
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, pair())
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-exists"
    assert opened == []
    assert (directory / existing).read_text() == "pre-existing"
    assert [p.name for p in directory.iterdir()] == [existing]


def test_write_pair_dangling_symlink_arm_refused_exactly(tmp_path):
    ab, directory, dir_fd = _pair_dir(tmp_path)
    (directory / "lesson.json").symlink_to(directory / "absent-target")
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, pair())
    finally:
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-exists"
    assert (directory / "lesson.json").is_symlink()
    assert not (directory / "control.json").exists()


def test_write_pair_stat_oserror_refused_exactly_without_opening(
        tmp_path, monkeypatch):
    ab, directory, dir_fd = _pair_dir(tmp_path)
    monkeypatch.setattr(
        ab.os, "stat",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("denied")))
    monkeypatch.setattr(ab.os, "open",
                        lambda *a, **kw: pytest.fail("stat failure opened"))
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, pair())
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-write-failed"
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("fault", ["non-regular", "hardlink", "foreign", "mode"])
def test_write_pair_created_file_single_fault_refused_exactly(
        tmp_path, monkeypatch, fault):
    from types import SimpleNamespace
    import stat as stat_module
    ab, directory, dir_fd = _pair_dir(tmp_path)
    real_fstat = ab.os.fstat
    info = SimpleNamespace(
        st_mode=stat_module.S_IFREG | 0o600, st_nlink=1,
        st_uid=ab.os.geteuid(), st_dev=7, st_ino=4242)
    if fault == "non-regular":
        info.st_mode = stat_module.S_IFDIR | 0o600
    elif fault == "hardlink":
        info.st_nlink = 2
    elif fault == "foreign":
        info.st_uid = ab.os.geteuid() + 1
    else:
        info.st_mode = stat_module.S_IFREG | 0o644
    monkeypatch.setattr(
        ab.os, "fstat",
        lambda fd: info if fd != dir_fd else real_fstat(fd))
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, pair())
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-write-failed"
    # Validation precedes the created-inode record, so the empty private
    # file remains and a retry fails closed as exists; lesson never made.
    assert (directory / "control.json").read_bytes() == b""
    assert not (directory / "lesson.json").exists()


def test_write_pair_value_error_after_first_arm_rolls_back_exact_inode(
        tmp_path, monkeypatch):
    from types import SimpleNamespace
    import stat as stat_module
    ab, directory, dir_fd = _pair_dir(tmp_path)
    real_fstat = ab.os.fstat
    calls = []

    def second_file_foreign(fd):
        if fd == dir_fd:
            return real_fstat(fd)
        calls.append(fd)
        if len(calls) == 1:
            return real_fstat(fd)
        return SimpleNamespace(
            st_mode=stat_module.S_IFREG | 0o600, st_nlink=1,
            st_uid=ab.os.geteuid() + 1, st_dev=7, st_ino=9999)

    monkeypatch.setattr(ab.os, "fstat", second_file_foreign)
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, pair())
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-write-failed"
    # Rollback removes the exact control inode this call created; the
    # unvalidated lesson file was never recorded and remains empty.
    assert not (directory / "control.json").exists()
    assert (directory / "lesson.json").read_bytes() == b""


def test_write_pair_fd_zero_is_closed_on_failure(tmp_path, monkeypatch):
    ab, directory, dir_fd = _pair_dir(tmp_path)
    closed = []
    monkeypatch.setattr(ab.os, "open", lambda *a, **kw: 0)
    monkeypatch.setattr(
        ab.os, "fchmod",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("synthetic")))
    monkeypatch.setattr(ab.os, "close", lambda fd: closed.append(fd))
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, pair())
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-write-failed"
    assert closed == [0]
    assert list(directory.iterdir()) == []


def test_rollback_pair_unlinks_only_exact_inode_and_never_symlink_target(
        tmp_path, monkeypatch):
    ab, directory, dir_fd = _pair_dir(tmp_path)
    target = directory / "target.json"
    target.write_text("keep")
    link = directory / "control.json"
    link.symlink_to(target)
    other = directory / "lesson.json"
    other.write_text("keep-too")
    created = [
        ("control.json", link.lstat().st_dev, link.lstat().st_ino),
        ("lesson.json", other.stat().st_dev, other.stat().st_ino + 1),
        ("absent.json", 7, 4242),
    ]
    stat_calls = []
    real_stat = ab.os.stat

    def recording_stat(path, *args, **kwargs):
        stat_calls.append((path, args, kwargs))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(ab.os, "stat", recording_stat)
    try:
        ab._rollback_pair(dir_fd, created)
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert stat_calls == [
        (name, (), {"dir_fd": dir_fd, "follow_symlinks": False})
        for name in ("control.json", "lesson.json", "absent.json")
    ]
    assert not link.exists() and not link.is_symlink()
    assert target.read_text() == "keep"
    assert other.read_text() == "keep-too"


# --- survivor-targeted exactness: _project single faults / _write_pair race ---

@pytest.mark.parametrize("mutate", [
    # Arm mismatch alone: every other observation field is valid.
    lambda r: r.update(arm="lesson"),
    # Blank run_id alone (isolation_id stays a valid string).
    lambda r: r.update(run_id="  "),
    # Blank isolation_id alone (guidance_observed stays non-None).
    lambda r: r.update(isolation_id=" \t"),
    # guidance_observed None alone.
    lambda r: r.update(guidance_observed=None),
    # Non-string run_id / isolation_id alone.
    lambda r: r.update(run_id=7),
    lambda r: r.update(isolation_id=7),
], ids=["arm-mismatch", "blank-run-id", "blank-isolation-id",
        "guidance-none", "non-str-run-id", "non-str-isolation-id"])
def test_project_single_fault_refused_exactly(mutate):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab
    control, lesson = observed_pair()
    plan = ab._manifest_pair(control, lesson)
    record = deepcopy(control)
    mutate(record)
    with pytest.raises(ValueError) as exc:
        ab._project(record, plan, "control")
    assert str(exc.value) == "experiment-observation-invalid"
    assert exc.value.args == ("experiment-observation-invalid",)


@pytest.mark.parametrize("race_at", ["control.json", "lesson.json"])
def test_write_pair_open_race_refused_exactly_and_rolls_back(
        tmp_path, monkeypatch, race_at):
    # The pre-check stat sees no manifest; a concurrent creator wins the
    # race before the exclusive open, which raises FileExistsError.
    ab, directory, dir_fd = _pair_dir(tmp_path)
    real_open = ab.os.open
    open_calls = []

    def racing_open(path, flags, *args, **kwargs):
        open_calls.append((path, flags, args, kwargs))
        if path == race_at:
            raise FileExistsError("concurrent creator")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(ab.os, "open", racing_open)
    try:
        with pytest.raises(ValueError) as exc:
            ab._write_pair(dir_fd, pair())
    finally:
        monkeypatch.undo()
        ab.os.close(dir_fd)
    assert str(exc.value) == "experiment-manifest-exists"
    assert exc.value.args == ("experiment-manifest-exists",)
    assert exc.value.__suppress_context__ is True
    expected_flags = (ab.os.O_WRONLY | ab.os.O_CREAT | ab.os.O_EXCL
                      | ab.os.O_NOFOLLOW | ab.os.O_CLOEXEC)
    expected_names = (["control.json"] if race_at == "control.json"
                      else ["control.json", "lesson.json"])
    assert open_calls == [
        (name, expected_flags, (0o600,), {"dir_fd": dir_fd})
        for name in expected_names
    ]
    # Nothing this call created survives: a first-arm race created
    # nothing, a second-arm race rolls back the exact control file.
    assert list(directory.iterdir()) == []
