from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import scripts.agent_os_ckr_code_annotations as module_package
from scripts.agent_os_ckr_code_annotations.annotations import compare, discover, packet, render
from scripts.agent_os_ckr_code_annotations.observations import Coverage, Refusal, observe, read_fixture
from scripts.agent_os_ckr_code_annotations.replay import (
    HISTORY, PATH, fixture_row, real_fixture, reader, request,
)


# `python -P` children get no working-directory import path; pass the repository
# root explicitly (compare tests/agent_os_notion_lessons_write/test_junit_subtest_evidence.py).
REPOSITORY_ROOT = Path(module_package.__file__).resolve().parents[2]
CHILD_ENV = {**os.environ, "PYTHONPATH": os.pathsep.join(
    filter(None, (str(REPOSITORY_ROOT), os.environ.get("PYTHONPATH"))))}


class IntegrationBoundaryTests(unittest.TestCase):
    def test_contradictory_qualified_history_is_withheld_not_used_as_a_tie_breaker(self):
        work = Path(os.environ["CKR_REPLAY_ROOT"])
        s, scope, binding = real_fixture(work)
        obs = observe(s.subject, s, s.subject, scope)
        positive = replace(HISTORY, case_id="fixture-positive", mechanism=binding.mechanism,
                           lesson_id=binding.lesson_id, lesson_revision=binding.lesson_revision)
        conflicting = replace(positive, case_id="fixture-conflict", mechanism="scoped-api-read")
        kwargs = {"cutoff":"2026-12-03T19:27:44Z", "family":"notion-writer"}
        self.assertEqual(discover((positive,), (binding,), obs, **kwargs), (positive,))
        for history in ((positive, conflicting), (conflicting, positive)):
            self.assertEqual(discover(history, (binding,), obs, **kwargs), ())
            c = compare(request(), reader(fixture_row(cases=("Notion testing readback dual representation",))), obs)
            view, advisories = packet(obs, c, (binding,), history=history, **kwargs)
            self.assertEqual(view["baseline"]["selected_ids"], [binding.lesson_id])
            self.assertEqual(advisories[0].historical_case_ids, ())
            self.assertFalse(advisories[0].authority_created)

    def test_whole_missing_hunk_does_not_produce_a_verified_observation(self):
        work = Path(os.environ["CKR_REPLAY_ROOT"])
        s, scope, binding = real_fixture(work)
        f = s.files[0]
        sections = f.patch.split("\n@@ ")
        self.assertGreater(len(sections), 2)
        bad = replace(f, patch="\n@@ ".join(sections[:-1]))
        obs = observe(s.subject, replace(s, files=(bad,)), s.subject, scope)
        self.assertEqual(obs.status, Coverage.INCOMPLETE)
        self.assertFalse(obs.shadow_findings())
        c = compare(request(), reader(fixture_row(cases=("Notion testing readback dual representation",))), obs)
        view, advisories = packet(obs, c, (binding,))
        self.assertEqual(view["baseline"], view["shadow"])
        self.assertFalse(advisories or render(advisories, obs, s.subject, bindings=(binding,)))

    def test_disabled_by_absence_of_runtime_registration_import_no_external_io(self):
        code = """
from unittest.mock import patch
def forbidden(*a, **k): raise AssertionError('unexpected external effect')
with patch('socket.create_connection', forbidden), patch('socket.socket.connect', forbidden), \
     patch('subprocess.Popen', forbidden), patch('urllib.request.urlopen', forbidden):
    from scripts.agent_os_ckr_code_annotations import annotations, observations
    from scripts.agent_os_ckr_code_annotations import discovery_bridge, replay
    import sys
    assert 'ast_grep_py' not in sys.modules
"""
        r = subprocess.run([sys.executable, "-P", "-c", code], timeout=10, capture_output=True, env=CHILD_ENV)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8"))
        self.assertFalse(r.stdout or r.stderr)

    def test_stale_revision_conflict_and_current_head_no_cross_leak(self):
        work = Path(os.environ["CKR_REPLAY_ROOT"])
        s, scope, binding = real_fixture(work)
        obs = observe(s.subject, s, s.subject, scope)
        rows = [fixture_row(cases=("Notion testing readback dual representation",),
                            guidance="PRIVATE_GUIDANCE_MARKER"),
                fixture_row(revision="2026-12-03T15:00:00Z",
                            cases=("Notion testing readback dual representation",))]
        c = compare(request(), reader(*rows), obs)
        view, advisories = packet(obs, c, (binding,))
        self.assertFalse(advisories)
        self.assertNotIn("PRIVATE_GUIDANCE_MARKER", json.dumps(view))
        self.assertEqual(render(advisories, obs, replace(s.subject, head="e" * 40),
                                bindings=(binding,)), ())


class ProjectionTrustTests(unittest.TestCase):
    def test_git_uses_sanitized_path_and_never_requests_remote_objects(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from scripts.agent_os_ckr_code_annotations import prepare_projection as projector

        with TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            with patch.dict(os.environ, {"PATH": "/caller/bin", "GIT_DIR": "/caller/repo"}):
                with patch.object(projector.subprocess, "check_output", return_value=b"") as git:
                    with self.assertRaisesRegex(ValueError, "git-blob-identity-mismatch"):
                        projector.make_projection(repo, Path(directory) / "out")
        env = git.call_args.kwargs["env"]
        self.assertEqual(env["PATH"], os.defpath)
        self.assertEqual(env["GIT_NO_LAZY_FETCH"], "1")
        self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "")
        self.assertNotIn("GIT_DIR", env)

    def test_optimized_python_preserves_explicit_projection_validation(self):
        code = r'''
from hashlib import sha1
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from scripts.agent_os_ckr_code_annotations import prepare_projection as p
revision = "a" * 40
good = b"known source"
digest = sha1(b"blob 12\0" + good).hexdigest()
lock = {"target":{"base":revision,"head":revision},"scope":[],"manifest":[],
        "compare":{"merge_base":revision},"blobs":[{"commit":revision,"sha":digest,"path":"scripts/file.py"}]}
def expect(reason, directory, out, fake):
    path = directory / "lock.json"
    path.write_text(json.dumps(lock))
    with patch.object(p, "LOCK", path), patch.object(p.subprocess,"check_output",side_effect=fake):
        try:
            p.make_projection(directory, out)
        except ValueError as err:
            if str(err) == reason:
                return
            raise
    raise RuntimeError("projection accepted invalid input")
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)
    repo=d/"repo"
    repo.mkdir()
    expect("blob-content-mismatch",repo,d/"contents",[digest.encode(),b"blob\n",b"12\n",b"changed"])
    lock["blobs"][0]["path"]="../unconfined.py"
    expect("invalid-repository-path",repo,d/"path",RuntimeError("must reject before invoking Git"))
    if (d/"path").exists():
        raise RuntimeError("wrote output before validating paths")
'''
        r = subprocess.run([sys.executable, "-O", "-P", "-c", code], capture_output=True, timeout=10, env=CHILD_ENV)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8"))

    def test_projection_refuses_repo_output_before_git_or_mkdir(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from scripts.agent_os_ckr_code_annotations import prepare_projection as projector

        with TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            alias = root / "alias"
            alias.symlink_to(repo, target_is_directory=True)
            with patch.object(projector.subprocess, "check_output") as git:
                for output in (repo / "replay", alias / "replay"):
                    with self.subTest(output=output), self.assertRaisesRegex(
                        projector.ProjectionError, "^projection-output-inside-repository$",
                    ):
                        projector.make_projection(repo, output)
                    self.assertFalse(output.exists())
                git.assert_not_called()

    def test_frozen_replay_refuses_changed_receipt_identity(self):
        from tempfile import TemporaryDirectory

        work = Path(os.environ["CKR_REPLAY_ROOT"])
        receipt = json.loads((work / "receipt.json").read_text())
        recheck = json.loads((work / "recheck.json").read_text())
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for change, recheck_change in (
                ({"pr": receipt["pr"] + 1}, {"pr": receipt["pr"] + 1}),
                ({"base": "a" * 40}, {"base": "a" * 40}),
                ({"repo_id": receipt["repo_id"] + 1}, {"repository_id": receipt["repo_id"] + 1}),
                ({"head": "b" * 40}, {"head": "b" * 40}),
                ({"scope": []}, {}),
            ):
                (root / "receipt.json").write_text(json.dumps(receipt | change))
                (root / "recheck.json").write_text(json.dumps(recheck | recheck_change))
                with self.subTest(field=tuple(change)), self.assertRaisesRegex(
                    Refusal, "^fixture-identity-mismatch$",
                ):
                    real_fixture(root)

    def test_incomplete_fixture_readback_has_a_finite_refusal(self):
        work = Path(os.environ["CKR_REPLAY_ROOT"])
        receipt = json.loads((work / "receipt.json").read_text())
        path, = receipt["scope"]
        for changed, reason in (
            ({"patches": {}}, "incomplete-fixture-readback"),
            ({"blobs": [row for row in receipt["blobs"]
                        if (row["commit"], row["path"]) != (receipt["head"], path)]},
             "incomplete-fixture-readback"),
            ({"scope": ["scripts/.GiT/source.py"]}, "scope-invalid"),
        ):
            with self.subTest(changed=tuple(changed)), self.assertRaisesRegex(Refusal, f"^{reason}$"):
                read_fixture(work, receipt | changed)

    def test_optimized_source_replay_selects_pinned_projection_before_checkout(self):
        from shutil import copytree
        from tempfile import TemporaryDirectory

        here = Path(module_package.__file__).resolve().parent
        work = Path(os.environ["CKR_REPLAY_ROOT"]).resolve(strict=True)
        head = "af9bc0ad39df5a9e13d4cbb0393d4a20604182b0"
        with TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            module = scripts / here.name
            copytree(here, module)
            stock_writer = "agent_os_notion_lessons_write"
            copytree(work / head / "scripts" / stock_writer, scripts / stock_writer)
            result = subprocess.run(
                ["bash", str(module / "run-source-replays.sh"), str(work)],
                env={**os.environ, "PYTHON_BIN": sys.executable, "PYTHONOPTIMIZE": "1"},
                timeout=12, capture_output=True, text=True,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("RED: base accepted conflicting representations", result.stdout)
        self.assertIn("GREEN: head refused divergence", result.stdout)
        self.assertIn("historical denied: 1 authenticated double calls", result.stdout)
