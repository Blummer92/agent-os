import { createHash } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { canvaPageBlocker } from '../canva_page_readiness.mjs';
import { probeHostAuthentication } from '../live_capture_host.mjs';
import { captureCanvaLocally, captureFlow } from '../replay_capture.mjs';
import { fingerprintAction } from '../safe_recording.mjs';

const ORIGIN = 'https://www.canva.com';
const app = { controls: ['Account menu'] };
const login = { controls: ['Account menu'], dialog: 'Log in or sign up to Canva' };
const challenge = { heading: 'We’ll have you designing again soon' };
const pngFixture = Buffer.from('fixture bytes; not an authentic screenshot');
const steps = [
  { type: 'setViewport', width: 800, height: 600, deviceScaleFactor: 1, isMobile: false, hasTouch: false, isLandscape: true },
  { type: 'navigate', url: ORIGIN + '/fixture' },
  { type: 'click', selectors: [['#fixture']] },
  { type: 'click', selectors: [['#fixture-again']] },
];

function pageFixture(initial = app, config = {}) {
  let url = 'about:blank';
  let state = initial;
  const responses = [];
  const element = (label, shown = true) => ({
    innerText: label,
    getClientRects: () => shown ? [1] : [],
    getAttribute: () => label,
  });
  const page = {
    url: () => url,
    on: (event, listener) => { assert.equal(event, 'response'); responses.push(listener); },
    mainFrame: () => page,
    async goto(destination) { url = config.redirect ?? destination; return { status: () => config.probeStatus ?? 200 }; },
    navigate(destination, next, status = 200) {
      url = destination;
      state = next;
      for (const listener of responses) listener({
        url: () => url,
        status: () => status,
        request: () => ({ isNavigationRequest: () => true, frame: () => page }),
      });
    },
    async evaluate(fn) {
      // Execute the production detector against a sanitized DOM projection;
      // don't inject predetermined verdicts into the browser seam.
      const nodes = {
        'h1,h2,[role=heading]': state.heading ? [element(state.heading)] : [],
        '[role=dialog],dialog,[aria-modal=true]': state.dialog ? [element(state.dialog, !state.hidden)] : [],
        'button,[role=button]': (state.controls ?? []).map((label) => element(label)),
        '[role=toolbar]': state.toolbar ? [element('toolbar')] : [],
      };
      globalThis.document = { title: state.title ?? '', querySelectorAll: (selector) => nodes[selector] ?? [] };
      globalThis.location = new URL(url);
      globalThis.getComputedStyle = () => ({ visibility: 'visible' });
      try { return fn(); } finally {
        for (const key of ['document', 'location', 'getComputedStyle']) delete globalThis[key];
      }
    },
    async screenshot() { if (config.screenshotError) throw new Error('private screenshot detail'); return pngFixture; },
    async $(selector) {
      if (!config.noTarget) return { boundingBox: async () => ({ x: 0, y: 0, width: 10, height: 10 }) };
      return null;
    },
  };
  return page;
}

async function fixture(t, options = {}) {
  const output = await mkdtemp(join(tmpdir(), 'canva-replay-fixture-'));
  t.after(async () => rm(output, { recursive: true, force: true }));
  const page = pageFixture(options.initial, options);
  const actions = [];
  let closes = 0;
  let runnerCreated = 0;
  let launches = 0;
  const dependencies = {
    async loadDependencies() {
      return {
        parse: (flow) => flow,
        launch: async () => {
          launches += 1;
          return { pages: async () => [page], close: async () => { closes += 1; } };
        },
        PuppeteerRunnerExtension: class {
          async beforeEachStep() {}
          async afterEachStep() {}
        },
        async createRunner(flow, extension) {
          runnerCreated += 1;
          return { async run() {
            for (const step of flow.steps) {
              await extension.beforeEachStep(step, flow);
              actions.push(step.type);
              if (step.type === 'navigate') {
                page.navigate(step.url, options.afterNavigation ?? app, options.navigationStatus);
                if (options.navigationThrows) throw new Error('navigation assertion with private contents');
              }
              if (step.type === 'click' && options.selectorThrows) throw new Error('private selectors');
              await extension.afterEachStep(step, flow);
              if (options.incomplete) return false;
              if (step.type === 'navigate' && options.changeAfterNavigationCheck) {
                page.navigate(step.url, options.changeAfterNavigationCheck);
              }
            }
            return true;
          } };
        },
      };
    },
  };
  const input = {
    rawRecording: JSON.stringify({ title: 'Sanitized fixture', steps }),
    captureId: 'fixture', capturedAt: '2026-12-02T00:00:00Z',
    userDataDir: '/profile-fixture-never-opened', screenshotDir: output,
    approvedOrigins: [ORIGIN], authenticationStatus: 'AUTH_READY',
  };
  return { page, output, actions, counts: () => [launches, runnerCreated, closes],
    run: () => captureCanvaLocally(input, dependencies),
    runGoverned: (status) => captureFlow({ ...input, authenticationStatus: status }, dependencies) };
}

test('governed non-ready capability refuses before launch; local signed-out session refuses before creating the runner', async (t) => {
  const f = await fixture(t, { initial: login });
  assert.equal((await f.runGoverned('AUTH_EXPIRED')).failure.reason_code, 'authority-auth-expired');
  assert.deepEqual(f.counts(), [0, 0, 0]);
  const result = await f.run();
  assert.deepEqual(result.failure, { reason_code: 'auth-required', failed_action_index: null, phase: 'session-readiness' });
  assert.equal(result.capture, null);
  assert.deepEqual(f.counts(), [1, 0, 1]);
  assert.deepEqual(await readdir(f.output), []);
});

test('governed AUTH_READY cannot override a sign-in modal in the executing browser', async (t) => {
  const f = await fixture(t, { initial: login });
  assert.equal((await f.runGoverned('AUTH_READY')).failure.reason_code, 'auth-required');
  assert.deepEqual(f.actions, []);
  assert.deepEqual(f.counts(), [1, 0, 1]);
});

test('local fixture takes every action on the verified session and leaves the successful envelope unchanged', async (t) => {
  const f = await fixture(t, { initial: { ...app, dialog: 'Log in', hidden: true } });
  const result = await f.run();
  assert.equal(result.status, 'valid', JSON.stringify(result.failure));
  assert.deepEqual(f.actions, ['setViewport', 'navigate', 'click', 'click']);
  assert.equal(result.capture.format_version, 'software-tutorial-capture-v1');
  assert.equal(result.capture.actions.length, 4);
  assert.equal(result.partial_evidence, undefined);
  assert.equal((await stat(join(f.output, '000-before.png'))).mode & 0o777, 0o600);
});

test('navigation access challenge stops at the causative action, retains only already captured bytes', async (t) => {
  const f = await fixture(t, { afterNavigation: challenge });
  const result = await f.run();
  assert.deepEqual(result.failure, { reason_code: 'quality-canva-access-challenge', failed_action_index: 1, phase: 'after-action' });
  assert.deepEqual(f.actions, ['setViewport', 'navigate']);
  assert.equal(result.capture, null);
  assert.equal(result.partial_evidence.disposition, 'partial_evidence_not_approved');
  assert.equal(result.partial_evidence.privacy_state, 'sensitive-by-default');
  assert.equal(result.partial_evidence.recording_sha256, result.validation.recording_sha256);
  assert.deepEqual(result.partial_evidence.screenshots.map((s) => s.filename), ['000-before.png', '000-after.png', '001-before.png']);
  for (const shot of result.partial_evidence.screenshots) {
    const bytes = await readFile(join(f.output, shot.filename));
    assert.equal(shot.sha256, createHash('sha256').update(bytes).digest('hex'));
    assert.equal(shot.source_index, Number(shot.filename.slice(0, 3)));
    assert.equal(shot.phase, shot.filename.slice(4, -4));
    assert.equal(shot.source_fingerprint, fingerprintAction(steps[shot.source_index]));
  }
  assert.deepEqual(await readdir(f.output), ['000-after.png', '000-before.png', '001-before.png']);
});

test('main-document response denial still wins when Replay throws during navigation', async (t) => {
  const f = await fixture(t, { navigationStatus: 403, navigationThrows: true });
  assert.deepEqual((await f.run()).failure,
    { reason_code: 'quality-canva-access-challenge', failed_action_index: 1, phase: 'action' });
  assert.deepEqual(f.actions, ['setViewport', 'navigate']);
});

test('unknown or externally redirected sessions fail closed rather than relying on URL alone', async (t) => {
  const unknown = await fixture(t, { initial: { heading: 'Projects' } });
  assert.equal((await unknown.run()).failure.reason_code, 'quality-canva-readiness-unverified');
  const redirect = await fixture(t, { redirect: 'https://accounts.google.com/fixture' });
  assert.equal((await redirect.run()).failure.reason_code, 'auth-required');
  const other = await fixture(t, { redirect: 'https://example.invalid/' });
  assert.equal((await other.run()).failure.reason_code, 'quality-canva-unexpected-origin');
  assert.deepEqual(unknown.actions, []);
  assert.deepEqual(redirect.actions, []);
  assert.deepEqual(other.actions, []);
});

test('a genuine missing selector and screenshot failure retain different bounded reason codes', async (t) => {
  const selector = await fixture(t, { noTarget: true, selectorThrows: true });
  assert.deepEqual((await selector.run()).failure,
    { reason_code: 'quality-target-unresolved', failed_action_index: 2, phase: 'action' });
  const screenshot = await fixture(t, { screenshotError: true });
  assert.deepEqual((await screenshot.run()).failure,
    { reason_code: 'quality-screenshot-failed', failed_action_index: 0, phase: 'before-action' });
  assert.deepEqual(screenshot.actions, []);
});

test('the capture is not approved when Replay stops early without throwing', async (t) => {
  const f = await fixture(t, { incomplete: true });
  const result = await f.run();
  assert.equal(result.status, 'blocked');
  assert.equal(result.capture, null);
  assert.deepEqual(f.actions, ['setViewport']);
});

test('governed host probe retains auth states and can return the bounded access-challenge diagnosis', async () => {
  for (const [state, expected] of [[app, 'AUTH_READY'], [login, 'AUTH_REQUIRED'], [challenge, 'AUTH_BLOCKED']]) {
    const puppeteerImpl = { launch: async () => ({ pages: async () => [pageFixture(state)], close: async () => {} }) };
    const config = { profile: '/fixture', expectedOrigin: ORIGIN };
    assert.equal(await probeHostAuthentication(config, { puppeteerImpl }), expected);
    if (state === challenge) assert.deepEqual(await probeHostAuthentication(config, { puppeteerImpl, includeReason: true }),
      { status: 'AUTH_BLOCKED', reason: 'quality-canva-access-challenge' });
  }
});

test('an authenticated-looking marker cannot carry readiness across an unapproved origin', async () => {
  const page = pageFixture(app);
  page.navigate('https://canva.com.example.invalid/projects/', app);
  assert.equal(await canvaPageBlocker(page), 'quality-canva-unexpected-origin');
});

test('a login modal appearing between steps stops the next click before screenshots or dispatch', async (t) => {
  const f = await fixture(t, { changeAfterNavigationCheck: login });
  const result = await f.run();
  assert.deepEqual(result.failure, { reason_code: 'auth-required', failed_action_index: 2, phase: 'before-action' });
  assert.deepEqual(f.actions, ['setViewport', 'navigate']);
  assert.equal(result.partial_evidence.screenshots.length, 4);
  assert.ok(!result.partial_evidence.screenshots.some((item) => item.source_index === 2));
});
