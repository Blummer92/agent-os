"""Contract tests for the interim CKR6 A/B scaffold (no provider calls)."""
from __future__ import annotations

from copy import deepcopy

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
