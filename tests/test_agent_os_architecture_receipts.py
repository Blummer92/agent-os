"""CKR6 run receipts: only canonical producer proof becomes a runtime-verified receipt."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import unittest
from unittest import mock

from scripts import agent_os_architecture_receipts as receipts
from scripts import agent_os_architecture_snapshot as snap

try:
    from agent_os_execution_service import ckr6_producer_verification as producer
    from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment
except ImportError:  # the architecture workflow installs the runtime before testing
    producer = None

REPO = snap.REPO
OWNER_ID = 32861845
THREAD = 4378
REQUEST_ID, RESULT_ID, RUN_ID = 700, 900, 400
REQUEST_AT, RESULT_AT = '2026-12-17T17:00:00Z', '2026-12-17T17:01:00Z'
NOW = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
LESSON_TEXT = 'Never paste lesson prose'


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


def request_body(operation='issue-start'):
    envelope = {'issue_number': THREAD, 'operation': operation, 'repository': REPO,
                'task_reference': f'PR #{THREAD} ' + 'a' * 40}
    if operation == 'failed-repair':
        envelope.update(attempt_id='a1', repair_context='ci-diagnosis', failed_hypothesis='h', result_summary='r')
    return '/agent-os ckr6 ' + json.dumps(envelope, separators=(',', ':'), sort_keys=True)


def result_payload():
    return {
        'operation': 'issue-start', 'repository': REPO, 'issue_number': THREAD, 'status': 'sufficient',
        'reason_codes': ['lesson-retrieval-required'], 'selected_lesson_ids': ['LL-87'],
        'selected_lessons': [{'lesson_id': 'LL-87', 'source_revision': '2026-08-24 13:45:32Z',
                              'selection_reason_codes': ['relevant']}],
        'materiality_source': 'caller-asserted-material', 'canonical_github_refs': [f'{REPO}#2425'],
        'rejected_candidate_provenance': [],
        'handoff_projection': {'known_facts': ['coding-knowledge-sufficiency:sufficient'], 'prior_decisions': [],
                               'allowed_inspect_first': [], 'stop_conditions': []},
        'substantial_hypothesis_admissible': True, 'mutation_admissible': False,
        'execution_authorized': False, 'github_writes_authorized': False, 'merge_authorized': False,
        'closure_authorized': False, 'side_effects_performed': False, 'notion_read_performed': True,
        'retrieval_required': True, 'recommended_escalation': 'filtered-data-source-query',
    }


class World:
    """GitHub as the transport and comment reader see it, for one CKR6 run."""

    def __init__(self, *, operation='issue-start', author_id=OWNER_ID, edited=False, proof=None,
                 artifacts=True, runs_down=False):
        self.body = request_body(operation)
        result = result_payload()
        self.result_bytes = json.dumps(result, sort_keys=True, separators=(',', ':')).encode()
        self.request = {
            'id': REQUEST_ID, 'body': self.body, 'user': {'login': 'Blummer92', 'id': author_id},
            'created_at': REQUEST_AT, 'updated_at': '2026-12-17T17:00:30Z' if edited else REQUEST_AT,
            'issue_url': f'https://api.github.com/repos/{REPO}/issues/{THREAD}',
            'html_url': f'https://github.com/{REPO}/pull/{THREAD}#issuecomment-{REQUEST_ID}'}
        self.result = {
            'id': RESULT_ID, 'body': serialize_ckr6_result_comment(result, request_comment_id=REQUEST_ID),
            'user': {'login': 'github-actions[bot]', 'id': 41898282, 'type': 'Bot'},
            'created_at': RESULT_AT, 'updated_at': RESULT_AT,
            'issue_url': f'https://api.github.com/repos/{REPO}/issues/{THREAD}',
            'html_url': f'https://github.com/{REPO}/pull/{THREAD}#issuecomment-{RESULT_ID}'}
        self.proof = {
            'schema': 'agent-os-ckr6-producer-v2', 'repository': REPO,
            'workflow': '.github/workflows/agent-os-ckr6.yml', 'run_id': RUN_ID, 'run_attempt': 1,
            'request_comment_id': REQUEST_ID, 'request_created_at': REQUEST_AT,
            'request_sha256': hashlib.sha256(self.body.encode()).hexdigest(), 'thread_number': THREAD,
            'result_sha256': hashlib.sha256(self.result_bytes).hexdigest(), 'posted_comment_id': RESULT_ID}
        self.proof.update(proof or {})
        self.run = {'id': RUN_ID, 'run_attempt': 1, 'repository': {'full_name': REPO}, 'actor': {'id': OWNER_ID},
                    'path': '.github/workflows/agent-os-ckr6.yml', 'event': 'issue_comment',
                    'head_branch': 'main', 'status': 'completed', 'conclusion': 'success',
                    'created_at': '2026-12-17T17:00:10Z'}
        self.artifacts, self.runs_down, self.calls = artifacts, runs_down, []
        self.jobs = [{'name': 'Execute finite CKR6 request', 'run_attempt': 1,
                      'status': 'completed', 'conclusion': 'success'}]

    # transport
    def list_workflow_runs(self, workflow, params):
        self.calls.append(('runs', workflow, dict(params)))
        if self.runs_down:
            raise OSError('down')
        return self.filtered(params, [self.run])

    @staticmethod
    def filtered(params, runs):
        """GitHub's ``status`` filter accepts a run status or a conclusion."""
        wanted = params.get('status')
        rows = [r for r in runs if wanted in (None, r['status'], r['conclusion'])]
        return {'total_count': len(rows), 'workflow_runs': rows[:int(params.get('per_page', 30))]}

    def list_run_jobs(self, run_id, *, attempt):
        assert (run_id, attempt) == (str(self.run['id']), self.run['run_attempt'])
        return self.jobs

    def download_run_artifact(self, run_id, *, name, member, max_bytes):
        if not self.artifacts:
            raise OSError('github-artifact-invalid')
        assert run_id == str(self.run['id'])
        assert (name, member, max_bytes) in {
            (f"agent-os-ckr6-proof-{run_id}-{self.run['run_attempt']}",
             "producer-attestation.json", 4096),
            (f"agent-os-ckr6-result-{run_id}-{self.run['run_attempt']}",
             "result.json", 65536),
        }, (name, member, max_bytes)
        if member == 'producer-attestation.json':
            return json.dumps(self.proof).encode()
        return self.result_bytes

    def read_comment(self, comment_id):
        return {REQUEST_ID: self.request, RESULT_ID: self.result}[comment_id]

    # reader
    def read_issue_comments(self, repository, number):
        assert (repository, number) == (REPO, THREAD)
        return [self.request, self.result]


@unittest.skipIf(producer is None, 'agent-os execution service is not installed')
class ReceiptCollectorTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(producer, 'datetime', Frozen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def collect(self, world, carried=None):
        return receipts.collect(transport=world, reader=world, now=NOW, carried=carried)

    def test_canonical_producer_proof_becomes_one_receipt_without_text(self):
        world = World()
        out = self.collect(world)
        self.assertEqual((out['status'], out['refused']), ('collected', {}))
        (row,) = out['receipts']
        self.assertEqual((row['thread'], row['thread_kind'], row['request_comment_id'], row['result_comment_id'],
                          row['producer_run_id'], row['selected_lesson_count'], row['lesson_source_read']),
                         (THREAD, 'pr', REQUEST_ID, RESULT_ID, RUN_ID, 1, True))
        self.assertEqual(snap._receipt_row(row, REPO)['request_created_at'], REQUEST_AT)
        text = json.dumps(out)
        for private in ('LL-87', 'agent-os ckr6', 'task_reference', LESSON_TEXT):
            self.assertNotIn(private, text)
        first = world.calls[0]
        self.assertEqual((first[1], first[2]['branch'], first[2]['event'], first[2]['created']),
                         ('agent-os-ckr6.yml', 'main', 'issue_comment', '>=2026-12-16T18:00:00Z'))


    def test_result_proof_from_run_a_cannot_certify_run_b(self):
        class TwoRuns(World):
            def list_workflow_runs(self, workflow, params):
                self.calls.append(('runs', workflow, dict(params)))
                other = dict(self.run, id=RUN_ID + 1)
                return self.filtered(params, [other, self.run])

            def list_run_jobs(self, run_id, *, attempt):
                assert run_id in (str(RUN_ID), str(RUN_ID + 1)) and attempt == 1
                return self.jobs

            def download_run_artifact(self, run_id, *, name, member, max_bytes):
                if run_id == str(RUN_ID + 1):
                    if member == 'producer-attestation.json':
                        invalid = dict(self.proof, run_id=RUN_ID + 1,
                                       result_sha256='f' * 64)
                        return json.dumps(invalid).encode()
                    return self.result_bytes
                return super().download_run_artifact(run_id, name=name,
                                                     member=member, max_bytes=max_bytes)

        world = TwoRuns()
        out = self.collect(world)
        self.assertEqual(out['status'], 'collected')
        self.assertEqual(len(out['receipts']), 1)
        self.assertEqual(out['receipts'][0]['producer_run_id'], RUN_ID)
        self.assertNotIn(RUN_ID + 1, [
            record['producer_run_id'] for record in out['receipts']
        ])
        self.assertEqual(sum(out['refused'].values()), 1)

    def test_completed_run_with_failed_revalidation_still_uses_canonical_proof(self):
        world = World()
        world.run["conclusion"] = "failure"
        world.jobs.append({
            "name": "Revalidate exact-head CKR6 gate after trusted result postback",
            "run_attempt": 1, "status": "completed", "conclusion": "failure",
        })
        self.assertEqual(len(self.collect(world)["receipts"]), 1)
        self.assertEqual([call[2]["status"] for call in world.calls[:2]], ["success", "failure"])

    def test_skipped_comment_runs_cannot_crowd_out_a_provable_run(self):
        """Live shape: 42 of the newest 50 completed runs were skipped comments."""
        world = World()
        skipped = [dict(world.run, id=RUN_ID + n, conclusion="skipped")
                   for n in range(1, receipts.MAX_RUNS + 1)]
        world.list_workflow_runs = lambda workflow, params: world.filtered(params, [*skipped, world.run])
        out = self.collect(world)
        self.assertEqual((len(out["receipts"]), out["refused"]), (1, {}))

    def test_untrusted_edited_or_out_of_scope_requests_are_refused(self):
        cases = {'request-untrusted': [World(author_id=1), World(edited=True)],
                 'operation-not-receipted': [World(operation='failed-repair')],
                 'request-not-attested': [World(proof={'request_sha256': '0' * 64})],
                 'attestation-invalid': [World(proof={'thread_number': 0})]}
        for code, worlds in cases.items():
            for world in worlds:
                with self.subTest(code=code):
                    out = self.collect(world)
                    self.assertEqual((out['receipts'], out['refused']), ([], {code: 1}))

    def test_forged_or_misbound_producer_evidence_is_refused(self):
        for changed in ({'result_sha256': 'f' * 64}, {'posted_comment_id': RESULT_ID + 1},
                        {'run_attempt': 2}, {'schema': 'untrusted'}):
            with self.subTest(changed=changed):
                out = self.collect(World(proof=changed))
                self.assertEqual(out['receipts'], [])
                self.assertEqual(sum(out['refused'].values()), 1)
        out = self.collect(World(proof={'result_sha256': 'f' * 64}))
        self.assertEqual(out['refused'], {'ckr6-producer-unproven': 1})


    def test_canonical_positive_run_id_one_is_not_silently_excluded(self):
        world = World()
        world.run['id'] = 1
        world.proof['run_id'] = 1
        result = self.collect(world)
        self.assertEqual(result['refused'], {})
        self.assertEqual(result['receipts'][0]['producer_run_id'], 1)

    def test_positive_request_comment_id_one_is_valid(self):
        # GitHub comment IDs begin at one; the canonical result must be newer.
        world = World()
        world.request['id'] = 1
        world.request['html_url'] = (
            f'https://github.com/{REPO}/pull/{THREAD}#issuecomment-1'
        )
        world.proof['request_comment_id'] = 1
        world.result['body'] = serialize_ckr6_result_comment(
            result_payload(), request_comment_id=1
        )
        world.read_comment = lambda comment_id: {
            1: world.request, RESULT_ID: world.result,
        }[comment_id]
        out = self.collect(world)
        self.assertEqual(out['refused'], {})
        self.assertEqual(len(out['receipts']), 1)
        self.assertEqual(out['receipts'][0]['request_comment_id'], 1)

    def test_bad_run_identifiers_refuse_before_reading_artifacts(self):
        for run_id, attempt in (
            (None, 1), (False, 1), ("400", 1), (0, 1),
            (RUN_ID, None), (RUN_ID, True), (RUN_ID, "1"), (RUN_ID, 0),
        ):
            with self.subTest(run_id=run_id, attempt=attempt):
                world = World()
                world.run.update(id=run_id, run_attempt=attempt)
                result = self.collect(world)
                self.assertEqual(result['receipts'], [])
                self.assertEqual(result['refused'], {'run-identity-invalid': 1})

    def test_attestation_syntactic_and_binding_refusals_are_exact(self):
        for changed in (
            {'schema': 'unknown'}, {'repository': 'other/repo'},
            {'run_id': 401}, {'run_attempt': 2},
            {'request_comment_id': 0}, {'posted_comment_id': 0},
            {'thread_number': 0}, {'thread_number': True},
            {'request_created_at': 'invalid'}, {'request_sha256': 'short'},
            {'result_sha256': 'short'},
        ):
            with self.subTest(changed=changed):
                out = self.collect(World(proof=changed))
                self.assertEqual(out['receipts'], [])
                self.assertEqual(out['refused'], {'attestation-invalid': 1})

    def test_result_record_identity_and_time_require_independent_validity(self):
        for change in ({'id': RESULT_ID + 1}, {'created_at': 'invalid'}):
            with self.subTest(change=change):
                world = World()
                world.result.update(change)
                out = self.collect(world)
                self.assertEqual(out['receipts'], [])
                self.assertEqual(out['refused'], {'result-unavailable': 1})

    def test_canonical_receipt_verifier_is_bound_to_thread_and_exact_attempt(self):
        world = World()
        rt = dict(receipts._runtime())
        verifier = rt['verify']
        calls = []

        def checking_verify(*args, **kwargs):
            calls.append(dict(kwargs))
            return verifier(*args, **kwargs)

        rt['verify'] = checking_verify
        out = receipts.collect(transport=world, reader=world, rt=rt, now=NOW)
        self.assertEqual(len(out['receipts']), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['thread'], THREAD)
        self.assertNotIn('expected_issue', calls[0])
        self.assertEqual(calls[0]['expected_run_id'], RUN_ID)
        self.assertEqual(calls[0]['expected_run_attempt'], 1)
        self.assertEqual(calls[0]['request_id'], REQUEST_ID)
        self.assertEqual(calls[0]['thread'], THREAD)

    def test_untrusted_exception_details_are_not_emitted_as_refusal_codes(self):
        world = World()
        rt = dict(receipts._runtime())

        def reject(*args, **kwargs):
            raise producer.ProducerUnproven('unexpected secret in refusal')

        rt['verify'] = reject
        out = receipts.collect(transport=world, reader=world, rt=rt, now=NOW)
        self.assertEqual(out['receipts'], [])
        self.assertEqual(out['refused'], {'producer-unproven': 1})

    def test_verifier_comment_mismatch_has_stable_refusal(self):
        world = World()
        rt = dict(receipts._runtime())
        rt['verify'] = lambda *args, **kwargs: RESULT_ID + 1
        out = receipts.collect(transport=world, reader=world, rt=rt, now=NOW)
        self.assertEqual(out['refused'], {'producer-comment-mismatch': 1})

    def test_nonlist_selection_never_fabricates_lesson_count(self):
        """Defense in depth if a parser or future result format returns no list."""
        world = World()
        rt = dict(receipts._runtime())
        rt["verify"] = lambda *args, **kwargs: RESULT_ID

        with mock.patch.object(
            rt["bridge"], "parse_ckr6_result_comment",
            return_value={"selected_lesson_ids": None, "notion_read_performed": False},
        ):
            out = receipts.collect(transport=world, reader=world, rt=rt, now=NOW)
        self.assertEqual(out["refused"], {})
        self.assertEqual(len(out["receipts"]), 1)
        self.assertEqual(out["receipts"][0]["selected_lesson_count"], 0)

    def test_invalid_result_parser_has_stable_refusal(self):
        world = World()
        rt = dict(receipts._runtime())
        rt['verify'] = lambda *args, **kwargs: RESULT_ID

        with mock.patch.object(
            rt['bridge'], 'parse_ckr6_result_comment',
            side_effect=ValueError('invalid result'),
        ):
            out = receipts.collect(transport=world, reader=world, rt=rt, now=NOW)
        self.assertEqual(out['refused'], {'result-invalid': 1})

    def test_expired_artifacts_and_outages_keep_carried_receipts(self):
        old = dict(self.collect(World())['receipts'][0], result_comment_id=1, verified_at='2026-12-15T00:00:00Z',
                   request_created_at='2026-12-14T00:00:00Z', result_created_at='2026-12-14T00:01:00Z')
        expired = self.collect(World(artifacts=False), carried=[old])
        self.assertEqual((expired['status'], expired['refused']), ('collected', {'attestation-unavailable': 1}))
        self.assertEqual(expired['receipts'], [old])
        down = self.collect(World(runs_down=True), carried=[old])
        self.assertEqual((down['status'], down['reason'], down['receipts']), ('unavailable', 'runs-unavailable', [old]))
        again = self.collect(World(), carried=self.collect(World())['receipts'])
        self.assertEqual(len(again['receipts']), 1)

    def test_collector_output_seals_into_snapshot_fields_only(self):
        out = self.collect(World())
        projection = snap.receipts_projection(out, repository=REPO, head='c' * 40)
        self.assertEqual(projection['status'], 'connected')
        self.assertEqual(projection['receipts'][0]['result_url'],
                         f'https://github.com/{REPO}/pull/{THREAD}#issuecomment-{RESULT_ID}')
        self.assertEqual(snap.receipts_projection(None, repository=REPO, head='c' * 40)['status'], 'not-collected')


class ReceiptCommandTest(unittest.TestCase):
    def test_command_never_fails_and_writes_unavailable_without_runtime_or_token(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(receipts, 'carried_receipts', return_value=[]):
            target = Path(temp) / 'receipts.json'
            self.assertEqual(receipts.main(['--output', str(target)], env={}), 0)
            value = json.loads(target.read_text(encoding='utf-8'))
            self.assertIn(value['status'], ('unavailable', 'collected'))
            self.assertEqual(value['receipts'], [])


if __name__ == '__main__':
    unittest.main()
