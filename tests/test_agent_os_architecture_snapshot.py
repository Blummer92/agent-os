"""Published architecture snapshot: projections, seal, retrieval and admission brief."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from urllib.error import URLError
from urllib.parse import unquote, urlsplit

from scripts import agent_os_architecture_live as arch
from scripts import agent_os_architecture_snapshot as snap


SOURCE = '''class TrustedCoderHost:
    def __init__(self, service):
        self.service = service
    def start_task(self, metadata, *, request_id):
        return observe_task_start(request_id)

def observe_task_start(request_id):
    return request_id

def main():
    return TrustedCoderHost(None).start_task({}, request_id=1)
'''
YAML = '''name: CKR6
on:
  issue_comment:
    types: [created]
jobs:
  prewrite-admission:
    name: Verify CKR6
    if: >-
      github.actor == 'Blummer92' &&
      vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED == 'true'
    runs-on: ubuntu-latest
    steps:
      - name: Evaluate
        if: ${{ success() }}
        run: python -m pkg.ckr6_alpha
  claim-bound-coding:
    needs: [prewrite-admission]
    if: needs.prewrite-admission.result == 'success'
    runs-on: self-hosted
    steps:
      - run: echo "blocked unless protected host exists"
'''
MAIN = 'f' * 40


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeGitHub:
    """Serves a published branch from a local bundle, like the GitHub REST API."""

    def __init__(self, bundle: Path, branch: str, *, main: str, comment: str = '', files=()):
        self.bundle, self.branch, self.main = bundle, branch, main
        self.branch_commit = 'e' * 40
        self.comment, self.files, self.down, self.calls = comment, list(files), False, []

    def __call__(self, request, timeout=None):
        self.calls.append(request.full_url)
        if self.down:
            raise URLError('unavailable')
        parts = urlsplit(request.full_url)
        path, query = unquote(parts.path), parts.query
        if path == f'/repos/{arch.REPO}/branches/{self.branch}':
            return Response(json.dumps({'commit': {'sha': self.branch_commit}}).encode())
        prefix = f'/repos/{arch.REPO}/contents/'
        if path.startswith(prefix):
            assert query == f'ref={self.branch_commit}', query
            target = self.bundle / path[len(prefix):]
            if not target.is_file():
                raise URLError('404')
            return Response(target.read_bytes())
        if path == f'/repos/{arch.REPO}/commits/main':
            return Response(json.dumps({'sha': self.main}).encode())
        if path.startswith(f'/repos/{arch.REPO}/issues/comments/'):
            return Response(json.dumps({'body': self.comment}).encode())
        if path.startswith(f'/repos/{arch.REPO}/pulls/'):
            return Response(json.dumps([{'filename': f} for f in self.files]).encode())
        if path.startswith(f'/repos/{arch.REPO}/actions/workflows/'):
            return Response(json.dumps({'workflow_runs': [{
                'id': 7, 'event': 'issue_comment', 'status': 'completed', 'conclusion': 'success',
                'head_sha': MAIN, 'created_at': '2026-12-15T00:00:00Z'}]}).encode())
        if path.startswith(f'/repos/{arch.REPO}/actions/runs/'):
            return Response(json.dumps({'jobs': [
                {'name': 'Verify CKR6', 'status': 'completed', 'conclusion': 'success'},
                {'name': 'claim-bound-coding', 'status': 'completed', 'conclusion': 'skipped'}]}).encode())
        raise URLError('unexpected ' + path)


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'repo'
        self.source = 'src/ckr6_alpha.py'
        (self.root / 'src').mkdir(parents=True)
        (self.root / self.source).write_text(SOURCE, encoding='utf-8')
        (self.root / '.github/workflows').mkdir(parents=True)
        self.workflow = '.github/workflows/agent-os-ckr6.yml'
        (self.root / self.workflow).write_text(YAML, encoding='utf-8')
        for args in (['init', '-q'], ['config', 'user.email', 'test@example.com'],
                     ['config', 'user.name', 'Unit Test'], ['add', '.'], ['commit', '-qm', 'fixture']):
            subprocess.run(['git', '-C', str(self.root), *args], check=True, stdout=subprocess.DEVNULL)
        self.head = arch.git_head(self.root)
        nodes = [
            {'id': 'pkg.ckr6_alpha', 'kind': 'module', 'file': self.source, 'line': None},
            {'id': 'pkg.ckr6_alpha.TrustedCoderHost', 'kind': 'class', 'file': self.source, 'line': 1},
            {'id': 'pkg.ckr6_alpha.TrustedCoderHost.__init__', 'kind': 'method', 'file': self.source, 'line': 2},
            {'id': 'pkg.ckr6_alpha.TrustedCoderHost.start_task', 'kind': 'method', 'file': self.source, 'line': 4},
            {'id': 'pkg.ckr6_alpha.observe_task_start', 'kind': 'function', 'file': self.source, 'line': 7},
            {'id': 'pkg.ckr6_alpha.main', 'kind': 'function', 'file': self.source, 'line': 10},
        ]
        edges = [{'from': 'pkg.ckr6_alpha.TrustedCoderHost.start_task',
                  'to': 'pkg.ckr6_alpha.observe_task_start', 'type': 'uses'},
                 {'from': 'pkg.ckr6_alpha.main', 'to': 'pkg.ckr6_alpha.TrustedCoderHost.start_task',
                  'type': 'uses'}]
        graph = Path(self.temp.name) / 'pyan.json'
        graph.write_text(json.dumps({'head_sha': self.head, 'status': 'ok', 'nodes': nodes, 'edges': edges,
                                     'nodes_truncated': False, 'edges_truncated': False,
                                     'node_count': len(nodes), 'edge_count': len(edges)}), encoding='utf-8')
        self.model = arch.build(self.root, graph, workflows=(self.workflow,))
        self.bundle = Path(self.temp.name) / 'bundle'
        arch.write(self.model, self.bundle)

    def seal(self, **kw):
        kw.setdefault('likec4_version', '1.61.1')
        return snap.finalize(self.bundle, source_ref='refs/heads/main', channel='main', **kw)

    def read(self, rel):
        return json.loads((self.bundle / rel).read_text(encoding='utf-8'))

    # -- projections -----------------------------------------------------------------

    def test_scoped_reachability_is_published_without_claiming_dead_code(self):
        index = self.read('query/index.json')
        self.assertEqual(index['reachability'], 'query/reachability.json')
        report = self.read(index['reachability'])
        self.assertEqual(report['commit'], self.head)
        self.assertEqual(report['scope'], self.model['scope'])
        self.assertEqual(report['status'], 'advisory-only-no-deletion-authority')
        self.assertGreater(report['counts']['no_incoming_reference_candidates'], 0)
        self.assertTrue(all(not c['safe_to_delete'] and not c['production_dead_code_verified']
                            for c in report['candidates']))
        likec4 = (self.bundle / 'architecture.c4').read_text(encoding='utf-8')
        self.assertIn('view unreferenced_candidates', likec4)
        self.assertIn('NO SCOPED INCOMING REFERENCE', likec4)
        self.seal()
        self.assertIn('query/reachability.json', self.read('manifest.json')['files'])
        self.assertEqual(snap.verify(self.bundle)['source_commit'], self.head)

    def test_every_projected_relationship_is_sourced_and_permalinked_at_exact_head(self):
        shard = self.read(snap.shard_name(self.source))
        self.assertEqual(shard['commit'], self.head)
        lines = SOURCE.splitlines()
        rows = [r for s in shard['symbols'] for r in s['incoming'] + s['outgoing']]
        self.assertTrue(rows)
        for row in rows:
            for key in ('source', 'target', 'type', 'evidence_class', 'evidence', 'commit', 'url'):
                self.assertIn(key, row)
            self.assertEqual(row['commit'], self.head)
            self.assertEqual(row['evidence_class'], arch.SOURCE_DEFINED)
            self.assertTrue(row['url'].startswith(f'https://github.com/{arch.REPO}/blob/{self.head}/'))
        call = next(r for r in rows if r['type'] == 'static-use'
                    and r['target'] == 'pkg.ckr6_alpha.observe_task_start')
        # The permalink points at the line in the caller that names the callee.
        self.assertTrue(call['url'].endswith(f'#L{call["line"]}'))
        self.assertIn('observe_task_start', lines[call['line'] - 1])

    def test_component_and_dependency_lookup(self):
        symbols = self.read('query/symbols.json')['symbols']
        ident, shard_file, kind = symbols['start_task'][0]
        self.assertEqual(ident, 'pkg.ckr6_alpha.TrustedCoderHost.start_task')
        self.assertEqual(shard_file, snap.shard_name(self.source))
        row = next(s for s in self.read(shard_file)['symbols'] if s['id'] == ident)
        self.assertEqual({(r['source'], r['type']) for r in row['incoming']}, {
            ('pkg.ckr6_alpha.main', 'static-use'),
            ('pkg.ckr6_alpha.TrustedCoderHost', 'declares-symbol'),
        })
        self.assertEqual({r['target'] for r in row['outgoing']}, {'pkg.ckr6_alpha.observe_task_start'})
        self.assertIn('request_id', row['parameters'])

    def test_workflow_triggers_guards_and_entrypoints(self):
        flow = self.read('query/workflows.json')['workflows'][0]
        self.assertEqual(flow['triggers'][0]['label'], 'issue_comment (created)')
        jobs = {j['key']: j for j in flow['jobs']}
        guard = jobs['prewrite-admission']['guard']
        self.assertIn('vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED', guard['expression'])
        self.assertIn(f'/blob/{self.head}/{self.workflow}#L', guard['url'])
        self.assertEqual(jobs['prewrite-admission']['step_guards'][0]['expression'], '${{ success() }}')
        self.assertEqual(jobs['prewrite-admission']['entrypoints'][0]['target'], 'pkg.ckr6_alpha.main')
        self.assertEqual(jobs['claim-bound-coding']['needs'][0]['source'], f'job::{self.workflow}::prewrite-admission')

    def test_traced_path_finds_real_edges_and_never_manufactures_missing_ones(self):
        spec = {'question': 'q', 'stages': [
            ('comment', [f'trigger::{self.workflow}::issue_comment']),
            ('entry', ['pkg.ckr6_alpha.main']),
            ('host', ['pkg.ckr6_alpha.TrustedCoderHost.start_task']),
            ('island', ['pkg.ckr6_alpha.TrustedCoderHost.__init__']),
            ('absent', ['pkg.never.defined'])]}
        traced = snap.trace_path(self.model, 'test', spec)
        hops = {h['to_stage']: h for h in traced['hops']}
        self.assertEqual(hops['entry']['status'], 'source-path-found')
        self.assertEqual([r['type'] for r in hops['entry']['relationships']],
                         ['triggers', 'defines-job', 'declares-entrypoint'])
        self.assertEqual(hops['host']['status'], 'source-path-found')
        self.assertEqual(hops['island']['status'], 'unknown')
        self.assertEqual(hops['island']['relationships'], [])
        self.assertEqual(hops['absent']['status'], 'unknown')
        absent = next(s for s in traced['stages'] if s['stage'] == 'absent')
        self.assertEqual(absent['status'], 'not-in-graph')
        self.assertEqual(absent['missing_from_graph'], ['pkg.never.defined'])
        self.assertEqual(traced['runtime_evidence']['status'], 'not-connected')
        self.assertFalse(any(r['target'] == 'pkg.never.defined' for h in traced['hops'] for r in h['relationships']))

    # -- seal, verify, freshness ----------------------------------------------------

    def test_sealed_snapshot_verifies_and_names_exact_commit(self):
        manifest = self.seal()
        self.assertEqual(manifest['source_commit'], self.head)
        self.assertEqual(snap.verify(self.bundle, expected_commit=self.head, require_likec4=True)['schema'],
                         snap.SNAPSHOT_SCHEMA)
        self.assertIn('query/index.json', manifest['files'])
        self.assertIn(self.head, (self.bundle / 'README.md').read_text(encoding='utf-8'))

    def test_rejects_corrupted_truncated_mismatched_unvalidated_or_old_snapshots(self):
        self.seal()
        cases = []
        shard = self.bundle / snap.shard_name(self.source)
        original = shard.read_bytes()
        shard.write_bytes(original[: len(original) // 2])
        cases.append(('snapshot-file-corrupted', {}))
        for code, kw in cases:
            with self.subTest(code=code), self.assertRaises(snap.SnapshotInvalid) as ctx:
                snap.verify(self.bundle, **kw)
            self.assertEqual(str(ctx.exception), code)
        shard.write_bytes(original)
        (self.bundle / 'query/workflows.json').unlink()
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'snapshot-files-incomplete'):
            snap.verify(self.bundle)
        self.setUp()
        self.seal(likec4_version=None)
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'likec4-not-validated'):
            snap.verify(self.bundle, require_likec4=True)
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'snapshot-commit-mismatch'):
            snap.verify(self.bundle, expected_commit=MAIN)
        old = datetime.now(timezone.utc) + timedelta(hours=40)
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'snapshot-stale-age'):
            snap.verify(self.bundle, now=old, max_age_hours=snap.MAX_AGE_HOURS)
        (self.bundle / 'query/extra.json').write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'snapshot-files-incomplete'):
            snap.verify(self.bundle)
        (self.bundle / 'query/extra.json').unlink()
        manifest = self.read('manifest.json')
        manifest['complete'] = False
        (self.bundle / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'manifest-invalid'):
            snap.verify(self.bundle)

    def test_secret_pattern_blocks_publication_even_when_digests_match(self):
        index = self.read('query/index.json')
        index['limitations'].append('token ghp_' + 'A' * 36)
        (self.bundle / 'query/index.json').write_text(json.dumps(index), encoding='utf-8')
        self.seal()
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'snapshot-secret-pattern'):
            snap.verify(self.bundle)

    def test_no_variable_values_or_lesson_content_are_published(self):
        self.seal()
        text = '\n'.join(p.read_text(encoding='utf-8') for p in self.bundle.rglob('*') if p.is_file())
        self.assertEqual(snap.leak_findings(text), [])
        nodes = [n for n in self.model['nodes'] if n['kind'] == 'configuration-variable']
        self.assertTrue(nodes)
        for node in nodes:
            self.assertNotIn('value', node)

    def test_freshness_reports_current_stale_and_unknown(self):
        manifest = self.seal()
        now = datetime.now(timezone.utc)
        self.assertEqual(snap.freshness(manifest, self.head, now=now)['status'], 'current')
        self.assertEqual(snap.freshness(manifest, MAIN, now=now)['reason'], 'source-commit-is-not-main-head')
        self.assertEqual(snap.freshness(manifest, self.head, now=now + timedelta(hours=31))['reason'],
                         'snapshot-too-old')
        self.assertEqual(snap.freshness(manifest, None)['status'], 'unknown')
        failed = {'result': 'generation-failed', 'attempted_commit': MAIN}
        self.assertEqual(snap.freshness(manifest, self.head, last_attempt=failed)['status'], 'stale')

    # -- GitHub retrieval ------------------------------------------------------------

    def test_readback_through_github_api_checks_digests_and_freshness(self):
        self.seal()
        api = FakeGitHub(self.bundle, snap.MAIN_BRANCH, main=self.head)
        result = snap.readback(snap.MAIN_BRANCH, expected_commit=self.head, token=None, opener=api)
        self.assertEqual(result['source_commit'], self.head)
        self.assertEqual(result['freshness']['status'], 'current')
        self.assertIn(snap.shard_name(self.source), result['files_checked'])
        self.assertTrue(all('ref=' + api.branch_commit in u for u in api.calls if '/contents/' in u))
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'published-commit-mismatch'):
            snap.readback(snap.MAIN_BRANCH, expected_commit=MAIN, token=None, opener=api)
        (self.bundle / 'query/symbols.json').write_text('{"commit": "x"}', encoding='utf-8')
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'snapshot-file-corrupted'):
            snap.readback(snap.MAIN_BRANCH, expected_commit=self.head, token=None, opener=api)

    def test_unavailable_github_api_fails_closed(self):
        self.seal()
        api = FakeGitHub(self.bundle, snap.MAIN_BRANCH, main=self.head)
        api.down = True
        with self.assertRaises(OSError):
            snap.readback(snap.MAIN_BRANCH, expected_commit=self.head, token=None, opener=api)
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'snapshot-branch-invalid'):
            snap.PublishedSnapshot('main', opener=api)

    def test_static_and_observed_evidence_stay_separate(self):
        api = FakeGitHub(self.bundle, snap.MAIN_BRANCH, main=self.head)
        observed = snap.observe_workflows(self.model, token=None, opener=api)
        run = observed['workflows'][0]['runs'][0]
        self.assertEqual(run['evidence_class'], arch.WORKFLOW_OBSERVED)
        self.assertEqual(run['jobs'][0]['job'], f'job::{self.workflow}::prewrite-admission')
        self.assertEqual(run['jobs'][1]['conclusion'], 'skipped')
        api.down = True
        self.assertEqual(snap.observe_workflows(self.model, token=None, opener=api)['workflows'][0]['status'],
                         'unavailable')
        self.seal(observations=observed)
        snap.verify(self.bundle)
        self.assertEqual({e['evidence_class'] for e in self.read('graph.json')['edges']}, {arch.SOURCE_DEFINED})
        self.assertEqual(self.read('manifest.json')['runtime_receipts']['status'], 'not-collected')
        self.assertEqual(self.read(snap.RECEIPTS_FILE)['receipts'], [])
        self.assertNotIn('"evidence_class": "runtime-verified"',
                         '\n'.join(p.read_text(encoding='utf-8') for p in self.bundle.rglob('*.json')
                                   if p.relative_to(self.bundle).as_posix() != snap.RECEIPTS_FILE))
        for name in snap.PATHS:
            self.assertEqual(self.read(f'query/paths/{name}.json')['runtime_evidence']['status'], 'not-connected')

    # -- runtime receipts --------------------------------------------------------------

    def run_receipt(self, **kw):
        value = {'evidence_class': arch.RUNTIME_VERIFIED, 'operation': 'issue-start',
                 'thread': 4378, 'thread_kind': 'pr', 'request_comment_id': 700,
                 'request_created_at': '2026-12-17T17:00:00Z', 'result_comment_id': 900,
                 'result_created_at': '2026-12-17T17:01:00Z', 'result_sha256': 'b' * 64,
                 'producer_run_id': 400, 'producer_run_attempt': 1, 'selected_lesson_count': 1,
                 'lesson_source_read': True, 'verified_at': '2026-12-17T18:00:00Z'}
        value.update(kw)
        return value

    def test_verified_receipts_prove_only_their_named_stages(self):
        collected = {'status': 'collected', 'collected_at': '2026-12-17T18:00:00Z',
                     'refused': {'operation-not-receipted': 2, 'Bad Code': 1},
                     'receipts': [self.run_receipt(), self.run_receipt(result_comment_id=901, lesson_source_read=False,
                                                                       selected_lesson_count=0)]}
        manifest = self.seal(receipts=collected)
        snap.verify(self.bundle, expected_commit=self.head, require_likec4=True)
        self.assertEqual((manifest['runtime_receipts']['status'], manifest['runtime_receipts']['count']),
                         ('connected', 2))
        receipts = self.read(snap.RECEIPTS_FILE)
        self.assertEqual(receipts['collection']['refused'], {'operation-not-receipted': 2})
        first = receipts['receipts'][0]
        self.assertEqual(first['request_url'], f'https://github.com/{arch.REPO}/pull/4378#issuecomment-700')
        self.assertEqual(first['producer_run_url'], f'https://github.com/{arch.REPO}/actions/runs/400')
        task = self.read('query/paths/issue-to-coding-task.json')['runtime_evidence']
        self.assertEqual(task['status'], 'partial')
        self.assertEqual(task['proven_stages'], list(snap.RECEIPT_STAGES['issue-to-coding-task']))
        self.assertIn('trusted Coder host', task['not_proven_stages'])
        lessons = self.read('query/paths/ckr6-lesson-retrieval-and-delivery.json')['runtime_evidence']
        self.assertEqual(lessons['proven_stages'], ['CKR6 bridge', 'lesson catalogue'])
        self.assertIn('ModelGateway', lessons['not_proven_stages'])
        self.assertIn('delivery verification', lessons['not_proven_stages'])
        self.assertEqual(self.read('query/paths/ckr6-admission.json')['runtime_evidence']['status'], 'not-connected')
        self.assertEqual({e['evidence_class'] for e in self.read('graph.json')['edges']}, {arch.SOURCE_DEFINED})
        self.assertEqual(self.read('query/index.json')['runtime_receipts']['count'], 2)
        self.assertIn('Receipts: connected (2)', (self.bundle / 'README.md').read_text(encoding='utf-8'))

    def test_receipt_input_is_data_not_links_or_text(self):
        forged = self.run_receipt(request_url='https://evil.example/x', body='private lesson text',
                                  proves={'ckr6-admission': ['protected host']})
        collected = {'status': 'collected', 'receipts': [
            forged, self.run_receipt(result_comment_id=902, operation='failed-repair'),
            self.run_receipt(result_comment_id=903, evidence_class='workflow-observed'),
            self.run_receipt(result_comment_id=904, selected_lesson_count=101),
            self.run_receipt(result_comment_id=905, result_created_at='2026-12-17T16:00:00Z'),
            self.run_receipt(result_comment_id=906, thread='4378'), 'not a receipt']}
        self.seal(receipts=collected)
        receipts = self.read(snap.RECEIPTS_FILE)
        self.assertEqual([r['result_comment_id'] for r in receipts['receipts']], [900])
        self.assertEqual(receipts['collection']['malformed_dropped'], 6)
        text = (self.bundle / snap.RECEIPTS_FILE).read_text(encoding='utf-8')
        for leaked in ('evil.example', 'private lesson text'):
            self.assertNotIn(leaked, text)
        self.assertEqual(self.read('query/paths/ckr6-admission.json')['runtime_evidence']['status'], 'not-connected')

    def test_unavailable_collection_and_tampered_receipts(self):
        self.seal(receipts={'status': 'unavailable', 'reason': 'runs-unavailable', 'receipts': []})
        receipts = self.read(snap.RECEIPTS_FILE)
        self.assertEqual((receipts['status'], receipts['collection']['reason']), ('unavailable', 'runs-unavailable'))
        snap.verify(self.bundle)
        self.seal(receipts={'status': 'collected', 'receipts': [self.run_receipt()]})
        value = self.read(snap.RECEIPTS_FILE)
        value['receipts'][0]['result_url'] = 'https://evil.example/x'
        (self.bundle / snap.RECEIPTS_FILE).write_text(json.dumps(value), encoding='utf-8')
        manifest = self.read('manifest.json')
        data = (self.bundle / snap.RECEIPTS_FILE).read_bytes()
        manifest['files'][snap.RECEIPTS_FILE] = {'sha256': snap._digest(data), 'bytes': len(data)}
        (self.bundle / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'runtime-receipts-invalid'):
            snap.verify(self.bundle)

    # -- CKR6 admission brief ---------------------------------------------------------

    def receipt(self, **kw):
        value = {'admitted': True, 'pr_number': 4378, 'head_sha': 'a' * 40, 'request_comment_id': 99}
        value.update(kw)
        return value

    def test_admission_brief_names_existing_components_without_authority(self):
        self.seal()
        request = '/agent-os ckr6 ' + json.dumps({'target_path_hints': [self.source, '../etc/passwd'],
                                                  'capability_keywords': ['observe task']})
        api = FakeGitHub(self.bundle, snap.MAIN_BRANCH, main=self.head, comment=request,
                         files=['docs/readme.md'])
        brief = snap.admission_context(self.receipt(), expected_main=self.head, token=None, opener=api)
        self.assertEqual(brief['status'], 'available')
        self.assertEqual((brief['advisory_only'], brief['admission_changed'], brief['grants']), (True, False, 'none'))
        self.assertEqual(brief['inputs']['target_paths'], [self.source])
        ids = {c['id'] for c in brief['reuse_candidates']}
        self.assertIn('pkg.ckr6_alpha.TrustedCoderHost.start_task', ids)
        self.assertIn('pkg.ckr6_alpha.observe_task_start', ids)
        path = Path(self.temp.name) / 'context.json'
        path.write_text(json.dumps(brief), encoding='utf-8')
        self.assertEqual(snap.check_context(path)['status'], 'available')
        stale = snap.admission_context(self.receipt(), expected_main=MAIN, token=None, opener=api)
        self.assertEqual(stale['status'], 'stale')

    def test_admission_brief_is_fail_safe(self):
        self.seal()
        api = FakeGitHub(self.bundle, snap.MAIN_BRANCH, main=self.head)
        self.assertEqual(snap.admission_context({'admitted': False}, expected_main=self.head, token=None,
                                                opener=api)['status'], 'not-applicable')
        self.assertEqual(snap.admission_context(self.receipt(head_sha='bad'), expected_main=self.head, token=None,
                                                opener=api)['status'], 'unavailable')
        api.down = True
        down = snap.admission_context(self.receipt(), expected_main=self.head, token=None, opener=api)
        self.assertEqual((down['status'], down['admission_changed']), ('unavailable', False))
        path = Path(self.temp.name) / 'context.json'
        path.write_text(json.dumps(dict(down, grants='write')), encoding='utf-8')
        with self.assertRaisesRegex(snap.SnapshotInvalid, 'context-invalid'):
            snap.check_context(path)
        out = Path(self.temp.name) / 'out.json'
        missing = Path(self.temp.name) / 'missing.json'
        self.assertEqual(snap.main(['admission-context', '--receipt', str(missing), '--output', str(out)]), 0)
        self.assertEqual(json.loads(out.read_text(encoding='utf-8'))['status'], 'not-applicable')


if __name__ == '__main__':
    unittest.main()
