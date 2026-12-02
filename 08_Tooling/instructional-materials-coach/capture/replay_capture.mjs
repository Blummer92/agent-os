import { createHash } from 'node:crypto';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { CANVA_ORIGIN, canvaPageBlocker, probeCanvaPage } from './canva_page_readiness.mjs';
import { validateMaterializedFileInputBindings } from './file_input_bindings.mjs';
import {
  authenticationBlocker,
  buildCaptureEnvelope,
  buildTargetStyleEvidence,
  CAPTURE_FORMAT_VERSION_V2,
  fingerprintAction,
  TARGET_STYLE_PROPERTY_ALLOWLIST,
  validateRecording,
} from './safe_recording.mjs';

const SELECTOR_STEP_TYPES = new Set(['click', 'doubleClick', 'change', 'hover', 'scroll', 'waitForElement']);

function sanitizeCaptureId(value) {
  if (typeof value !== 'string' || !/^[a-z0-9][a-z0-9._-]{0,79}$/i.test(value)) {
    throw new TypeError('captureId must be a bounded filename-safe identifier');
  }
  return value;
}

function selectorAsPuppeteer(selector) {
  if (typeof selector === 'string') return selector;
  if (Array.isArray(selector) && selector.length === 1 && typeof selector[0] === 'string') return selector[0];
  return null;
}

function targetUrlFor(step) {
  return typeof step?.target === 'string' && step.target !== 'main' ? step.target : null;
}

function childFrameAt(frame, index) {
  const children = typeof frame?.childFrames === 'function' ? frame.childFrames() : [];
  return children[index] ?? null;
}

export async function resolveStepContext(browser, defaultPage, step) {
  let page = defaultPage;
  const targetUrl = targetUrlFor(step);
  if (targetUrl) {
    const pages = await browser.pages();
    const matches = pages.filter((candidate) => typeof candidate?.url === 'function' && candidate.url() === targetUrl);
    if (matches.length === 0) {
      return Object.freeze({ status: 'unresolved', reason_code: 'quality-target-unresolved', page: null, query_context: null });
    }
    if (matches.length > 1) {
      return Object.freeze({ status: 'ambiguous', reason_code: 'quality-target-ambiguous', page: null, query_context: null });
    }
    [page] = matches;
  }

  let queryContext = typeof page?.mainFrame === 'function' ? page.mainFrame() : page;
  for (const frameIndex of Array.isArray(step?.frame) ? step.frame : []) {
    queryContext = childFrameAt(queryContext, frameIndex);
    if (!queryContext) {
      return Object.freeze({ status: 'unresolved', reason_code: 'quality-target-unresolved', page: null, query_context: null });
    }
  }

  return Object.freeze({ status: 'resolved', reason_code: null, page, query_context: queryContext });
}

/**
 * Capture optional bounded target-style evidence (#1485) from the
 * already-resolved handle only. Style evidence is optional/non-authoritative:
 * any resolution failure leaves it null rather than blocking or fabricating,
 * since replay stays authoritative for execution regardless.
 */
async function resolveTargetStyleEvidence(page, handle, geometry) {
  try {
    const viewport = page.viewport();
    if (!viewport || viewport.width <= 0 || viewport.height <= 0) return null;
    const raw = await handle.evaluate((element, properties) => {
      const computed = window.getComputedStyle(element);
      const result = {};
      for (const property of properties) result[property] = computed[property] ?? null;
      return result;
    }, TARGET_STYLE_PROPERTY_ALLOWLIST);
    const rectNormalized = [
      geometry.target_x / viewport.width,
      geometry.target_y / viewport.height,
      geometry.target_width / viewport.width,
      geometry.target_height / viewport.height,
    ];
    return buildTargetStyleEvidence(rectNormalized, raw);
  } catch {
    return null;
  }
}

export async function resolveTargetEvidence(queryContext, page, step, { captureTargetStyle = false } = {}) {
  if (!SELECTOR_STEP_TYPES.has(step.type) || !Array.isArray(step.selectors)) {
    return Object.freeze({ selector_resolved: null, selector_classification: null, target_type: 'UNKNOWN', geometry: null, derived_click: null, reason_code: null, target_style: null });
  }

  const matches = [];
  for (const selector of step.selectors) {
    const candidate = selectorAsPuppeteer(selector);
    if (!candidate) continue;
    try {
      const handle = await queryContext.$(candidate);
      if (handle) matches.push({ selector, handle, box: await handle.boundingBox() });
    } catch {
      // Replay remains authoritative for execution. Unsupported inspection selectors
      // are retained as evidence and simply cannot be pre-resolved here.
    }
  }

  if (matches.length === 0) {
    return Object.freeze({ selector_resolved: null, selector_classification: null, target_type: 'UNKNOWN', geometry: null, derived_click: null, reason_code: 'quality-target-unresolved', target_style: null });
  }

  const first = matches[0];
  const geometry = first.box ? Object.freeze({ target_x: first.box.x, target_y: first.box.y, target_width: first.box.width, target_height: first.box.height }) : null;
  const derivedClick = geometry && typeof step.offsetX === 'number' && typeof step.offsetY === 'number'
    ? Object.freeze({ derived_click_x: geometry.target_x + step.offsetX, derived_click_y: geometry.target_y + step.offsetY })
    : null;
  const targetStyle = captureTargetStyle && geometry
    ? await resolveTargetStyleEvidence(page, first.handle, geometry)
    : null;

  return Object.freeze({ selector_resolved: structuredClone(first.selector), selector_classification: 'ACCEPTABLE', target_type: 'DOM', geometry, derived_click: derivedClick, reason_code: null, target_style: targetStyle });
}

const STOP_CODES = new Set([
  'auth-required', 'quality-canva-access-challenge', 'quality-canva-unexpected-origin',
  'quality-canva-readiness-unverified', 'quality-screenshot-failed',
]);

class ReplayStop extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

function evidenceCaptureExtension(PuppeteerRunnerExtension) {
  return class EvidenceCaptureExtension extends PuppeteerRunnerExtension {
    constructor(browser, page, { screenshotDir, timeout, captureTargetStyle = false, fileInputBindings = [], checkCanva = false }) {
      super(browser, page, { timeout });
      this.browser = browser;
      this.defaultPage = page;
      this.screenshotDir = screenshotDir;
      this.captureTargetStyle = captureTargetStyle;
      this.fileInputBindings = new Map(fileInputBindings.map((binding) => [binding.source_index, binding]));
      this.actionEvidence = [];
      this.currentIndex = -1;
      this.failurePhase = 'startup';
      this.checkCanva = checkCanva;
      this.partialScreenshots = [];
      this.blocker = null;
      this.navigationResponses = new WeakMap();
      this.observedPages = new WeakSet();
    }

    async checkPage(page) {
      if (!this.checkCanva) return;
      if (!this.observedPages.has(page)) {
        this.observedPages.add(page);
        page.on('response', (response) => {
          const request = response.request();
          if (request.isNavigationRequest() && request.frame() === page.mainFrame()) {
            this.navigationResponses.set(page, { url: response.url(), status: response.status() });
          }
        });
      }
      const response = this.navigationResponses.get(page);
      const reason = await canvaPageBlocker(page, response?.url === page.url() ? response.status : undefined);
      if (reason) {
        this.blocker ??= new ReplayStop(reason);
        throw this.blocker;
      }
    }

    async saveScreenshot(page, phase, sourceFingerprint) {
      const filename = `${String(this.currentIndex).padStart(3, '0')}-${phase}.png`;
      try {
        const bytes = await page.screenshot({ fullPage: false, type: 'png' });
        // Never overwrite an older receipt's bytes or point a new receipt at them.
        await writeFile(resolve(this.screenshotDir, filename), bytes, { flag: 'wx', mode: 0o600 });
        this.partialScreenshots.push(Object.freeze({
          filename,
          source_index: this.currentIndex,
          phase,
          source_fingerprint: sourceFingerprint,
          sha256: createHash('sha256').update(bytes).digest('hex'),
        }));
      } catch {
        this.blocker ??= new ReplayStop('quality-screenshot-failed');
        throw this.blocker;
      }
      return filename;
    }

    async runStepInFrame(step, mainPage, targetPageOrFrame, localFrame, timeout) {
      const binding = this.fileInputBindings.get(this.currentIndex);
      if (!binding) return super.runStepInFrame(step, mainPage, targetPageOrFrame, localFrame, timeout);
      if (step.type !== 'change' || binding.source_fingerprint !== fingerprintAction(step)) {
        throw new Error('file-input-binding-mismatch');
      }
      if (Array.isArray(step.assertedEvents) && step.assertedEvents.length > 0) {
        throw new Error('file-input-asserted-events-unsupported');
      }

      let handle = null;
      for (const selector of step.selectors ?? []) {
        const candidate = selectorAsPuppeteer(selector);
        if (!candidate) continue;
        try {
          handle = await localFrame.$(candidate);
        } catch {
          handle = null;
        }
        if (handle) break;
      }
      if (!handle) throw new Error('file-input-target-unresolved');
      const isFileInput = await handle.evaluate((element) => (
        element instanceof HTMLInputElement && element.type === 'file'
      ));
      if (!isFileInput) throw new Error('file-input-target-mismatch');
      await handle.uploadFile(binding.path);
    }

    async beforeEachStep(step, flow) {
      if (this.blocker) throw this.blocker;
      this.currentIndex += 1;
      this.failurePhase = 'before-action';
      this.currentContext = null;
      const context = await resolveStepContext(this.browser, this.defaultPage, step);
      if (context.status !== 'resolved') {
        const error = new Error(context.reason_code);
        error.name = context.reason_code === 'quality-target-ambiguous' ? 'TargetContextAmbiguousError' : 'TargetContextUnresolvedError';
        throw error;
      }
      this.currentContext = context;
      await this.checkPage(context.page);
      const sourceFingerprint = fingerprintAction(step);
      const beforeName = await this.saveScreenshot(context.page, 'before', sourceFingerprint);
      const target = await resolveTargetEvidence(context.query_context, context.page, step, { captureTargetStyle: this.captureTargetStyle });
      this.actionEvidence[this.currentIndex] = {
        source_index: this.currentIndex,
        source_fingerprint: sourceFingerprint,
        action_type: step.type,
        selector_alternatives: Array.isArray(step.selectors) ? structuredClone(step.selectors) : [],
        selector_resolved: target.selector_resolved,
        selector_classification: target.selector_classification,
        target_type: target.target_type,
        target_geometry: target.geometry,
        target_style: target.target_style,
        recorded_offset_x: typeof step.offsetX === 'number' ? step.offsetX : null,
        recorded_offset_y: typeof step.offsetY === 'number' ? step.offsetY : null,
        derived_click_x: target.derived_click?.derived_click_x ?? null,
        derived_click_y: target.derived_click?.derived_click_y ?? null,
        screenshot_before: beforeName,
        screenshot_after: null,
        execution_result: 'pending',
        reason_code: target.reason_code,
      };
      await super.beforeEachStep(step, flow);
      // Recheck after the evidence work, just before handing control to Replay.
      await this.checkPage(context.page);
      this.failurePhase = 'action';
    }

    async afterEachStep(step, flow) {
      this.failurePhase = 'after-action';
      await super.afterEachStep(step, flow);
      const context = this.currentContext ?? await resolveStepContext(this.browser, this.defaultPage, step);
      if (context.status !== 'resolved') {
        const error = new Error(context.reason_code);
        error.name = context.reason_code === 'quality-target-ambiguous' ? 'TargetContextAmbiguousError' : 'TargetContextUnresolvedError';
        throw error;
      }
      await this.checkPage(context.page);
      const afterName = await this.saveScreenshot(context.page, 'after', this.actionEvidence[this.currentIndex].source_fingerprint);
      this.actionEvidence[this.currentIndex] = { ...this.actionEvidence[this.currentIndex], screenshot_after: afterName, execution_result: 'passed' };
    }
  };
}

async function captureDependencies() {
  const [replay, { default: puppeteer }] = await Promise.all([
    import('@puppeteer/replay'),
    import('puppeteer'),
  ]);
  return { ...replay, launch: (options) => puppeteer.launch(options) };
}

// The governed entry point still requires the caller's canonical status.
export function captureFlow(options, { loadDependencies = captureDependencies } = {}) {
  return runCapture(options, { loadDependencies, localCanva: false });
}

// Local, operator-controlled workflow only, not an option in the host request.
// Obtain readiness in the browser that will actually execute the recording.
export function captureCanvaLocally(options, { loadDependencies = captureDependencies } = {}) {
  return runCapture({ ...options, approvedOrigins: [CANVA_ORIGIN] }, { loadDependencies, localCanva: true });
}

async function runCapture({
  rawRecording,
  approvedOrigins,
  captureId,
  capturedAt,
  userDataDir,
  screenshotDir,
  authenticationStatus,
  headless = false,
  timeout = 7000,
  launchOptions = {},
  captureTargetStyle = false,
  fileInputBindings = [],
}, { loadDependencies, localCanva }) {
  const validation = validateRecording(rawRecording, { approvedOrigins });
  if (validation.status !== 'valid') return Object.freeze({ status: validation.status, validation, capture: null });

  let validatedFileInputBindings;
  try {
    validatedFileInputBindings = validateMaterializedFileInputBindings(rawRecording, fileInputBindings);
  } catch (error) {
    return Object.freeze({
      status: 'blocked',
      validation,
      capture: null,
      failure: Object.freeze({
        reason_code: 'artifact-recording-invalid',
        error_name: error instanceof Error ? error.name : 'Error',
      }),
    });
  }

  const authReason = localCanva ? null : authenticationBlocker(authenticationStatus);
  if (authReason) {
    return Object.freeze({ status: 'blocked', validation, capture: null, authentication_status: authenticationStatus, failure: Object.freeze({ reason_code: authReason }) });
  }
  if (!userDataDir || typeof userDataDir !== 'string') throw new TypeError('userDataDir is required; use a dedicated profile outside the repository');
  if (typeof screenshotDir !== 'string' || screenshotDir.trim().length === 0) throw new TypeError('screenshotDir is required');
  sanitizeCaptureId(captureId);
  await mkdir(screenshotDir, { recursive: true, mode: 0o700 });

  const checkCanva = approvedOrigins.includes(CANVA_ORIGIN);
  let browser;
  let extension;
  let failurePhase = 'startup';
  try {
    const { parse, launch, createRunner, PuppeteerRunnerExtension } = await loadDependencies();
    const parsed = parse(structuredClone(validation.recording));
    browser = await launch({ ...launchOptions, userDataDir, headless });
    const pages = await browser.pages();
    const page = pages[0] ?? await browser.newPage();
    if (checkCanva) {
      failurePhase = 'session-readiness';
      const reason = await probeCanvaPage(page);
      if (reason) throw new ReplayStop(reason);
    }
    failurePhase = 'startup';
    const Extension = evidenceCaptureExtension(PuppeteerRunnerExtension);
    extension = new Extension(browser, page, {
      screenshotDir,
      timeout,
      captureTargetStyle,
      fileInputBindings: validatedFileInputBindings,
      checkCanva,
    });
    const runner = await createRunner(parsed, extension);
    // Replay may return false (instead of throwing) for a failed step.
    if (await runner.run() === false) throw new Error('runner-failed');
    if (extension.blocker) throw extension.blocker;
    if (extension.actionEvidence.length !== parsed.steps.length
      || extension.actionEvidence.some((action) => action.execution_result !== 'passed')) {
      throw new Error('runner-incomplete');
    }
    return Object.freeze({
      status: 'valid',
      validation,
      capture: buildCaptureEnvelope({
        captureId,
        capturedAt,
        validation,
        actionEvidence: extension.actionEvidence,
        formatVersion: captureTargetStyle ? CAPTURE_FORMAT_VERSION_V2 : undefined,
      }),
    });
  } catch (error) {
    const failedActionIndex = (extension?.currentIndex ?? -1) < 0 ? null : extension.currentIndex;
    const phase = extension?.failurePhase ?? failurePhase;
    let reasonCode = extension?.blocker?.code ?? (error instanceof ReplayStop ? error.code : null);
    // If Replay threw during navigation, inspect the resulting page before
    // classifying the error as a selector or generic action failure.
    if (!reasonCode && checkCanva && extension?.currentContext && phase === 'action') {
      try { await extension.checkPage(extension.currentContext.page); }
      catch (stop) { if (stop instanceof ReplayStop) reasonCode = stop.code; }
    }
    if (!reasonCode && error instanceof Error && ['quality-target-ambiguous', 'quality-target-unresolved'].includes(error.message)) {
      reasonCode = error.message;
    }
    if (!reasonCode && phase === 'action'
      && extension.actionEvidence[failedActionIndex]?.reason_code === 'quality-target-unresolved') {
      reasonCode = 'quality-target-unresolved';
    }
    reasonCode ??= phase === 'startup' ? 'quality-replay-startup-failed' : 'quality-replay-failed';
    const stoppedAuth = reasonCode === 'auth-required' ? 'AUTH_REQUIRED'
      : STOP_CODES.has(reasonCode) && reasonCode !== 'quality-screenshot-failed' ? 'AUTH_BLOCKED' : undefined;
    return Object.freeze({
      status: 'blocked',
      validation,
      capture: null,
      ...(stoppedAuth ? { authentication_status: stoppedAuth } : {}),
      failure: Object.freeze({ reason_code: reasonCode, failed_action_index: failedActionIndex, phase }),
      partial_evidence: Object.freeze({
        disposition: 'partial_evidence_not_approved',
        privacy_state: 'sensitive-by-default',
        capture_id: captureId,
        recording_sha256: validation.recording_sha256,
        screenshots: Object.freeze(extension?.partialScreenshots ?? []),
      }),
    });
  } finally {
    if (browser) await browser.close().catch(() => {});
  }
}
