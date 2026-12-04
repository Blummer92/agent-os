from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from scripts.agent_os_ckr_code_annotations.annotations import compare, discover, packet, render
from scripts.agent_os_ckr_code_annotations.observations import Coverage, observe
from scripts.agent_os_ckr_code_annotations.replay import (
    HISTORY, PATH, fixture_row, real_fixture, reader, request,
)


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
        r = subprocess.run([sys.executable, "-P", "-c", code], timeout=10, capture_output=True)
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
