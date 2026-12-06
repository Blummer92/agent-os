"""One-time package validation for #4026 (deleted at retirement with the rest of
08_Tooling/ckr6-4026-one-time/).

Revised 2026-12-05 after owner correction: no frozen input is committed to
public main (the requests, arms, cohort, and proposals are staged through the
approved private input path and hash-verified in-run); ZIP B and the arm key
are out of the selector job; the dry-run preflight runs before capture.

Asserts: no input data file is committed here; the workflow takes a mode
input (dry-run | full) plus a dry-run receipt hash for full mode; the
preflight gate precedes the capture step; the replay step carries no Notion
token; the workflow contains no arm key, no ZIP B reference, and no artifact
export; the dry-run fixture is a complete synthetic snapshot. The committed code files have pinned review hashes.

Run: pytest 08_Tooling/ckr6-4026-one-time/test_package.py -v
"""
import hashlib
import json
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]  # the repo root (in the staging package: pr-package/)
WORKFLOW = ROOT / ".github" / "workflows" / "agent-os-ckr6-4026-capture-replay.yml"

EXPECTED_CODE = {
    "capture_snapshot.py": "072bf22dca2c05f86a53a17dff48d7ebfefadc87aecf0a1454b38da6b082e96d",
    "replay.py": "2ca9f0a472ad037866c3f6db7472eaf08cd70782b85ec81b7b829f0886ee2ff8",
}

EXPECTED_INPUT_HASHES = {
    "requests.jsonl": "31705f531d0745f90081f4b8cd995a582985d1428c1165f066f272805baf9a41",
    "LL122_WORDING_ARMS.json": "6e83415ec420f7c7c2842647821f92f033fee3acb5235d59eb15f553e703801f",
    "COHORT_500_SOURCE_INDEX.csv": "5b722510defe946f784f4e926db537cc54e6cdf84387a45ad4baaa2ce5261637",
    "NEW_PROPOSALS_OFFLINE_ONLY.json": "1aa4539309a3189d505298be2895e2336a92cceee294c8008683f16b80adfcf1",
}


def _workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def _code():
    text = WORKFLOW.read_text()
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))


def test_reviewed_code_hashes():
    for name, expected in EXPECTED_CODE.items():
        actual = hashlib.sha256((HERE / name).read_bytes()).hexdigest()
        assert actual == expected, f"{name}: {actual} != {expected}"


def test_no_input_data_committed():
    for name in (*EXPECTED_INPUT_HASHES, "drafts-empty.json"):
        assert not (HERE / name).exists(), f"{name} must not be committed to public main"


def test_workflow_mode_inputs():
    wf = _workflow()
    # PyYAML (YAML 1.1) parses the `on:` key as boolean True.
    trigger = wf.get("on", wf.get(True))
    assert list(trigger) == ["workflow_dispatch"], trigger
    inputs = trigger["workflow_dispatch"]["inputs"]
    assert inputs["mode"]["type"] == "choice"
    assert inputs["mode"]["options"] == ["dry-run", "full"]
    assert inputs["mode"]["default"] == "dry-run"
    assert "dry_run_receipt_sha256" in inputs
    assert wf["name"] == "Agent OS CKR6 #4026 One-Time Capture and Replay"
    assert wf["permissions"] == {"contents": "read"}


def test_workflow_is_owner_gated_read_only_and_existing_binding_only():
    wf = _workflow()
    job = wf["jobs"]["capture-replay"]
    gate = job["if"]
    for fragment in (
        "github.actor == 'Blummer92'",
        "github.actor_id == 32861845",
        "github.triggering_actor == 'Blummer92'",
        "github.ref == 'refs/heads/main'",
    ):
        assert fragment in gate, fragment
    code = _code()
    assert code.count("secrets.NOTION_TOKEN") >= 1
    assert "secrets." not in code.replace("secrets.NOTION_TOKEN", "").replace("secrets.CKR6_4026_PRIVATE_TOKEN", "")
    assert code.count("vars.AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID") >= 1
    assert "vars." not in code.replace("vars.AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", "").replace("vars.CKR6_4026_PRIVATE_REPO", "")
    assert "issues: write" not in code and "pull-requests: write" not in code
    assert "issue_comment" not in code
    # (No raw-text "schedule" check: the package path "workflow-scheduler"
    # contains that substring. workflow_dispatch-only is proven by the
    # parsed trigger in test_workflow_mode_inputs.)
    assert "cd068fc9af0e9bdb5310fa1adaa798fcb2f934c5" in code


def test_private_input_hashes_pinned_in_workflow():
    code = _code()
    for name, sha in EXPECTED_INPUT_HASHES.items():
        assert sha in code, f"expected hash for {name} missing from workflow"


def test_no_arm_key_no_zip_b_no_artifact():
    # Check the code, not the comments: the header and freeze steps document
    # in prose that ZIP B and the arm key are out of this job.
    code = _code()
    # The arm key must not exist in this job in any form: no mapping
    # constant, no manifest field, no masked-name table.
    assert "ARM_MAP" not in code
    assert "arm_mask" not in code
    assert '"baseline": "A"' not in code
    assert "ZIP B" not in code and "zip_b" not in code
    assert "upload-artifact" not in code
    assert "actions/upload-artifact" not in code


def test_preflight_gate_precedes_capture():
    wf = _workflow()
    steps = wf["jobs"]["capture-replay"]["steps"]
    names = [s["name"] for s in steps]
    preflight = next(i for i, n in enumerate(names) if n.startswith("Preflight gate"))
    capture = next(i for i, n in enumerate(names) if n.startswith("Capture canonical"))
    reserve = next(i for i, n in enumerate(names) if n.startswith("Reserve one"))
    assert preflight < reserve < capture
    assert steps[reserve]["if"] == "${{ inputs.mode == 'full' }}"
    assert "NOTION_TOKEN" not in steps[reserve].get("env", {})
    dry_run = next(i for i, n in enumerate(names) if n.startswith("Dry-run"))
    assert dry_run < capture, "dry-run must run before capture"
    freeze_dry = next(i for i, n in enumerate(names) if n.startswith("Freeze dry-run"))
    assert dry_run < freeze_dry < capture


def test_replay_step_carries_no_token():
    wf = _workflow()
    steps = wf["jobs"]["capture-replay"]["steps"]
    replay = next(s for s in steps if s["name"].startswith("Run frozen retrospective"))
    env = replay.get("env", {})
    assert "--current-only" in replay["run"] and "--historical-map" not in replay["run"]
    assert "NOTION_TOKEN" not in env
    assert "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID" not in env
    dry = next(s for s in steps if s["name"].startswith("Dry-run"))
    assert "NOTION_TOKEN" not in dry.get("env", {})


def test_dry_run_fixture_is_complete_synthetic_snapshot():
    snap = HERE / "dry-run-fixture" / "snapshot"
    receipt = json.loads((snap / "receipt.json").read_text())
    page = json.loads((snap / "page_000.json").read_text())
    assert receipt["pages"][0]["sha256"] == hashlib.sha256((snap / "page_000.json").read_bytes()).hexdigest()
    assert page["has_more"] is False
    assert len(page["results"]) == 3
    ids = {r["properties"]["Lesson ID"]["rich_text"][0]["plain_text"] for r in page["results"]}
    assert "SYNTH-122" in ids
    cases = (HERE / "dry-run-fixture" / "cases.txt").read_text().split()
    assert cases == ["dry-run-001"]
    req = json.loads((HERE / "dry-run-fixture" / "requests-one-case.jsonl").read_text())
    assert req["case_id"] == "dry-run-001" and req["status"] == "scorable"


def _run_python_step(name, monkeypatch, tmp_path, **extra):
    import re

    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    for key, value in {
        "GITHUB_SHA": "fixture", "GITHUB_WORKFLOW_SHA": "fixture",
        "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", **extra,
    }.items():
        monkeypatch.setenv(key, value)
    steps = _workflow()["jobs"]["capture-replay"]["steps"]
    step = next(s for s in steps if s["name"].startswith(name))
    source = re.search(r"<<'(PY(?:BLOCK)?)'\n(.*?)\n\1(?:\n|$)", step["run"], re.S)[2]
    # Execute only the actual local Python export/preflight, never shell or git.
    exec(compile(source, name, "exec"), {})


def test_both_export_manifests_and_dry_run_gate(tmp_path, monkeypatch):
    import shutil

    root = tmp_path / "ckr6-4026"
    replay = root / "replay"
    replay.mkdir(parents=True)
    snapshot = root / "snapshot"
    snapshot.mkdir()
    (snapshot / "receipt.json").write_text(json.dumps(
        {"complete": True, "total_rows": 1, "pages": [{}], "captured_utc": "fixture"}
    ))
    for mode, name, count in (
        ("dry-run", "Freeze dry-run", 15), ("full", "Freeze predictions", 5000),
    ):
        if mode == "dry-run":
            counts = _dry_output(replay)
        else:
            _full_output(replay)
            counts = [{"view": v, "status": "complete", "count": 2500}
                      for v in ("draft", "retrospective")]
        _run_python_step(name, monkeypatch, tmp_path)
        export = root / "export"
        payload = (export / "manifest.json").read_bytes()
        receipt = json.loads(payload)
        assert receipt["counts"] == {
            "predictions_total": count,
            "by_view_status": counts,
        }
        assert receipt["mode"] == mode
        if mode == "full":
            assert receipt["historical_view"] == "not-run-no-verified-runtime-snapshots"
        assert receipt["exports"] == {
            name: hashlib.sha256((export / name).read_bytes()).hexdigest()
            for name in ("predictions.jsonl", "diagnostics.jsonl")
            + (("receipt.json",) if mode == "full" else ())
        }
        if mode == "dry-run":
            received = tmp_path / "ckr6-4026-private/runs/dry-run"
            shutil.copytree(export, received)
            sha = hashlib.sha256(payload).hexdigest()
            _run_python_step("Preflight gate", monkeypatch, tmp_path, EXPECTED_RECEIPT_SHA256=sha)
            with pytest.raises(SystemExit, match="did not verify"):
                _run_python_step("Preflight gate", monkeypatch, tmp_path,
                                 EXPECTED_RECEIPT_SHA256=sha, GITHUB_WORKFLOW_SHA="wrong")
            with pytest.raises(SystemExit, match="did not verify"):
                _run_python_step("Preflight gate", monkeypatch, tmp_path,
                                 EXPECTED_RECEIPT_SHA256=sha, GITHUB_SHA="different-checkout")
            with pytest.raises(SystemExit, match="did not verify"):
                _run_python_step("Preflight gate", monkeypatch, tmp_path, EXPECTED_RECEIPT_SHA256="0" * 64)
            (received / "predictions.jsonl").write_text("unexpected contents")
            with pytest.raises(SystemExit, match="did not verify"):
                _run_python_step("Preflight gate", monkeypatch, tmp_path, EXPECTED_RECEIPT_SHA256=sha)


def _full_output(replay, defect=None):
    frozen = replay.parents[1] / "ckr6-4026-private" / "inputs" / "requests.jsonl"
    frozen.parent.mkdir(parents=True)
    cases = [f"case-{n}" for n in range(500)]
    frozen.write_text("".join(json.dumps({"case_id": case}) + "\n" for case in cases))
    rows = [{"case_id": case, "view": view, "arm": arm, "status": "complete"}
            for case in cases for view in ("retrospective", "draft")
            for arm in ("baseline", "V5.71", "V5.73", "V5.74", "V5.77")]
    report = rows.copy()
    if defect == "missing":
        report.pop()
    if defect == "wrong-status":
        report[0] = dict(report[0], status="unavailable")
    if defect == "wrong-key":
        report[0] = report[1]
    if defect == "duplicate-prediction":
        rows[0] = report[0] = rows[1]
    for name, items in (("predictions", rows), ("selection_report", report)):
        (replay / f"{name}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in items))


@pytest.mark.parametrize("defect,message", [
    ("missing", "rows disagree"), ("wrong-status", "rows disagree"),
    ("wrong-key", "rows disagree"), ("duplicate-prediction", "frozen 500-case"),
])
def test_full_export_refuses_inconsistent_rows(tmp_path, monkeypatch, defect, message):
    root = tmp_path / "ckr6-4026"
    replay = root / "replay"
    replay.mkdir(parents=True)
    (root / "snapshot").mkdir()
    (root / "snapshot" / "receipt.json").write_text(json.dumps(
        {"complete": True, "total_rows": 1, "pages": [{}], "captured_utc": "fixture"}
    ))
    _full_output(replay, defect)
    with pytest.raises(SystemExit, match=message):
        _run_python_step("Freeze predictions", monkeypatch, tmp_path)
    assert not (root / "export" / "manifest.json").exists()


def test_full_reservation_is_single_use(tmp_path, monkeypatch):
    import os
    import subprocess

    def git(*args, cwd=tmp_path):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    git("init", "--bare", "--initial-branch=main", "private.git")
    git("clone", "private.git", "seed")
    seed = tmp_path / "seed"
    git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "input preimage", cwd=seed)
    git("push", "origin", "main", cwd=seed)
    # Local stand-in verifies Git exclusion; it does not verify a hosted route.
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\nif [ "$1" = repo ]; then echo owner/private; fi\n')
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    steps = _workflow()["jobs"]["capture-replay"]["steps"]
    code = next(s["run"] for s in steps if s["name"].startswith("Reserve one"))
    for name in ("first", "stale"):
        (tmp_path / name).mkdir()
        git("clone", str(tmp_path / "private.git"), "ckr6-4026-private", cwd=tmp_path / name)

    def reserve(name, run_id):
        return subprocess.run(["bash", "-c", code], capture_output=True, env=dict(
            os.environ, RUNNER_TEMP=str(tmp_path / name), PRIVATE_REPO="owner/private",
            GITHUB_RUN_ID=run_id, GITHUB_RUN_ATTEMPT="1", GITHUB_SHA="checkout",
        ))

    assert reserve("first", "123").returncode == 0
    stale = reserve("stale", "456")
    assert stale.returncode != 0 and b"rejected" in stale.stderr
    (tmp_path / "new").mkdir()
    git("clone", str(tmp_path / "private.git"), "ckr6-4026-private", cwd=tmp_path / "new")
    assert reserve("new", "789").returncode != 0
    assert (tmp_path / "new/ckr6-4026-private/runs/full-reservation/claim").read_text() == "123\n1\ncheckout\n"


def _dry_output(replay, defect=None):
    predictions, diagnostics, counts = [], [], []
    for view in ("draft", "historical", "retrospective"):
        historical = view == "historical"
        status = "unavailable" if historical else "complete"
        counts.append({"view": view, "status": status, "count": 5})
        for arm in ("baseline", "V5.71", "V5.73", "V5.74", "V5.77"):
            identity = dict(case_id="dry-run-001", view=view, arm=arm, status=status)
            selected = None if historical else ["SYNTH-122"]
            predictions.append(dict(identity, selected_ids=selected))
            diagnostics.append(dict(identity, ran=not historical, selected_lesson_ids=selected,
                                    replay_calls=[] if historical else ["page-0"],
                                    diagnostics={"selection_basis": "generic-unique", "read_count": 1}))
    if defect == "bypass":
        diagnostics[0].update(ran=False, replay_calls=[])
    if defect == "wrong":
        predictions[0]["selected_ids"] = diagnostics[0]["selected_lesson_ids"] = ["LL-900"]
    if defect == "historical":
        predictions[5]["selected_ids"] = []
    for name, rows in (("predictions.jsonl", predictions), ("selection_report.jsonl", diagnostics)):
        (replay / name).write_text("".join(json.dumps(row) + "\n" for row in rows))
    return counts


@pytest.mark.parametrize(("defect", "message"), (
    ("bypass", "expected selector"), ("wrong", "expected selector"),
    ("historical", "historical view"),
))
def test_dry_run_refuses_false_evidence_with_15_rows(tmp_path, monkeypatch, defect, message):
    replay = tmp_path / "ckr6-4026/replay"
    replay.mkdir(parents=True)
    _dry_output(replay, defect)
    with pytest.raises(SystemExit, match=message):
        _run_python_step("Freeze dry-run", monkeypatch, tmp_path)


def test_dry_run_has_no_frozen_inputs_and_reads_back_after_push():
    steps = _workflow()["jobs"]["capture-replay"]["steps"]
    full = next(s for s in steps if s["name"].startswith("Verify frozen private"))
    assert full["if"] == "${{ inputs.mode == 'full' }}"
    clone = next(s for s in steps if s["name"].startswith("Clone the approved"))
    assert "blob:none --no-checkout" in clone["run"]
    assert "sparse-checkout set --no-cone /dry-run-inputs/ /runs/dry-run/" in clone["run"]
    dry = next(s for s in steps if s["name"].startswith("Dry-run"))
    assert all(name not in dry["run"] for name in EXPECTED_INPUT_HASHES)
    export = next(s for s in steps if s["name"].startswith("Freeze dry-run"))["run"]
    assert "mkdir runs/dry-run" in export and "rm -rf runs/dry-run" not in export
    assert export.index("git push") < export.index("gh api")
    assert "ref=$published" in export and 'test "$actual" = "$expected"' in export


def test_capture_refuses_incomplete_terminal_provider_page():
    import ast

    class Adapter:
        def _post_query_data_source(self, page):
            return page

    guard = next(n for n in ast.parse((HERE / "capture_snapshot.py").read_text()).body
                 if isinstance(n, ast.ClassDef) and n.name == "_CompleteSnapshotAdapter")
    namespace = {"NotionReadOnlyAdapter": Adapter, "NotionReadOnlyAdapterError": ValueError}
    exec(compile(ast.Module(body=[guard], type_ignores=[]), "capture-guard", "exec"), namespace)
    adapter = namespace[guard.name]()
    assert adapter._post_query_data_source({"has_more": False}) == {"has_more": False}
    complete = {"has_more": False, "request_status": {"type": "complete"}}
    assert adapter._post_query_data_source(complete) == complete
    for status in ({"type": "incomplete"}, None, {}):
        with pytest.raises(ValueError, match="incomplete"):
            adapter._post_query_data_source({"has_more": False, "request_status": status})
