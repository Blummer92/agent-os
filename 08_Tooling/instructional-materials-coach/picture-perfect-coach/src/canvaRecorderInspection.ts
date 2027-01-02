/**
 * Local, read-only Canva Recorder inspection (not Teacher Modeling evidence).
 *
 * This parser deliberately does not produce UploadEvidenceProjection. A Recorder
 * action is not an approved instructional step, and no screenshot/capture proof
 * can be inferred from selector strings. The normal Adobe fixture gate remains
 * unchanged. Never send raw recording content to a server from this module.
 */
import { fingerprintAction, sha256Hex } from './uiEvidence';

const CANVA_ORIGIN = 'https://www.canva.com';
const MAX_RECORDING_BYTES = 1024 * 1024;
const MAX_STEPS = 512;
const ALLOWED_TYPES = new Set([
  'setViewport', 'navigate', 'click', 'doubleClick', 'change', 'hover',
  'scroll', 'keyDown', 'keyUp', 'waitForElement',
]);

export type CanvaAction = Readonly<{
  sourceIndex: number;
  type: string;
  label: string;
  fingerprint: string;
}>;

export type CanvaRecorderInspection = Readonly<{
  recordingSha256: string;
  recordedSteps: readonly CanvaAction[];
  actionsFound: number;
  sourceApplication: 'Canva';
  modelingEvidenceStatus: 'unavailable';
  captureEvidenceStatus: 'unavailable';
  rj3Status: 'not-run';
  rj4Status: 'not-run';
}>;

export type CanvaInspectionResult =
  | { kind: 'not-canva' }
  | { kind: 'blocked'; reason: string }
  | { kind: 'accepted'; inspection: CanvaRecorderInspection };

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function originOf(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.origin : null;
  } catch {
    return null;
  }
}

function sourceHint(step: Record<string, unknown>): string {
  if (step.type === 'keyDown' && step.key === 'Enter') return 'Confirm key (Enter)';
  if (step.type === 'keyDown' || step.type === 'keyUp') return 'Key action (value hidden)';
  if (step.type === 'navigate') return 'Navigate within Canva';
  if (step.type === 'setViewport') return 'Set viewport';
  if (Array.isArray(step.selectors)) {
    for (const group of step.selectors) {
      if (!Array.isArray(group)) continue;
      for (const selector of group) {
        if (typeof selector !== 'string' || !(selector.startsWith('aria/') || selector.startsWith('text/'))) continue;
        // Accessible-name/text selectors are unverified Recorder hints, never screenshot proof.
        const raw = selector.slice(selector.indexOf('/') + 1).replace(/\[role="[^"]+"\]/g, '').trim();
        // Avoid displaying raw image locator tokens, which can carry user file names.
        if (raw && !/^local_image_/i.test(raw)) {
          if (step.type === 'change') return `Text entry (recorded field: ${raw.slice(0, 64)})`;
          return `${String(step.type)} (recorded label: ${raw.slice(0, 64)})`;
        }
      }
    }
  }
  if (step.type === 'change') return 'Text entry (value hidden)';
  return `${String(step.type)} (target unverified)`;
}

/** Inspect without network, replay, execution, or generating modeling claims. */
export function inspectCanvaRecording(raw: string): CanvaInspectionResult {
  // The standard validator owns general/Adobe errors. Only handle Canva-shaped
  // documents, so its legacy rejection behavior stays unchanged.
  let parsed: unknown;
  try { parsed = JSON.parse(raw); } catch { return { kind: 'not-canva' }; }
  if (!record(parsed) || !Array.isArray(parsed.steps)) return { kind: 'not-canva' };
  const steps: unknown[] = parsed.steps;
  const hasCanvaNavigation = steps.some((step) => record(step) && step.type === 'navigate' &&
    typeof step.url === 'string' && originOf(step.url) === CANVA_ORIGIN);
  if (!hasCanvaNavigation) return { kind: 'not-canva' };

  if (new TextEncoder().encode(raw).length > MAX_RECORDING_BYTES) {
    return { kind: 'blocked', reason: 'Canva recording exceeds the 1 MiB local-inspection limit.' };
  }
  if (steps.length === 0 || steps.length > MAX_STEPS) {
    return { kind: 'blocked', reason: 'Canva recording step count is outside the bounded inspection limit.' };
  }
  for (const [index, step] of steps.entries()) {
    if (!record(step) || typeof step.type !== 'string' || !ALLOWED_TYPES.has(step.type)) {
      return { kind: 'blocked', reason: `Canva recording step ${index + 1} has an unsupported action type.` };
    }
    if (step.type === 'navigate' && (typeof step.url !== 'string' || originOf(step.url) !== CANVA_ORIGIN)) {
      return { kind: 'blocked', reason: `Canva recording step ${index + 1} navigates outside the approved Canva origin.` };
    }
    // Targets may be the literal Recorder alias "main" or a page URL.
    if (step.target !== undefined &&
      (typeof step.target !== 'string' ||
        (step.target !== 'main' && originOf(step.target) !== CANVA_ORIGIN))) {
      return { kind: 'blocked', reason: `Canva recording step ${index + 1} targets an unsupported page.` };
    }
  }

  const recordedSteps = steps.map((step, sourceIndex) => ({
    sourceIndex,
    type: (step as Record<string, unknown>).type as string,
    label: sourceHint(step as Record<string, unknown>),
    fingerprint: fingerprintAction(step),
  }));
  return {
    kind: 'accepted',
    inspection: {
      recordingSha256: sha256Hex(new TextEncoder().encode(raw)),
      recordedSteps,
      actionsFound: recordedSteps.length,
      sourceApplication: 'Canva',
      modelingEvidenceStatus: 'unavailable',
      captureEvidenceStatus: 'unavailable',
      rj3Status: 'not-run',
      rj4Status: 'not-run',
    },
  };
}
