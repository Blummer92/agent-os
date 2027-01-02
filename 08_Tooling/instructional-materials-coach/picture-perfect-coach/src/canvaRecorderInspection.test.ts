import { inspectCanvaRecording } from './canvaRecorderInspection';

const canva = {
  title: 'Synthetic Canva inspection',
  steps: [
    { type: 'setViewport', width: 1000, height: 700 },
    { type: 'navigate', url: 'https://www.canva.com/' },
    { type: 'click', target: 'main', selectors: [['aria/Your projects']] },
    { type: 'change', target: 'main', value: 'private classroom title', selectors: [['aria/Name']] },
  ],
};

describe('Canva read-only Recorder inspection', () => {
  it('admits supported Canva recording for inspection but never issues modeling/capture authority', () => {
    const result = inspectCanvaRecording(JSON.stringify(canva));
    expect(result.kind).toBe('accepted');
    if (result.kind !== 'accepted') return;
    expect(result.inspection.actionsFound).toBe(4);
    expect(result.inspection.recordingSha256).toMatch(/^[0-9a-f]{64}$/);
    expect(result.inspection.modelingEvidenceStatus).toBe('unavailable');
    expect(result.inspection.captureEvidenceStatus).toBe('unavailable');
    expect(result.inspection.rj3Status).toBe('not-run');
    expect(result.inspection.recordedSteps[2]?.label).toContain('Your projects');
    expect(JSON.stringify(result.inspection)).not.toContain('private classroom title');
  });

  it('returns not-canva for Adobe or invalid JSON, leaving the existing validator unchanged', () => {
    expect(inspectCanvaRecording('{')).toEqual({ kind: 'not-canva' });
    expect(inspectCanvaRecording(JSON.stringify({ ...canva, steps: [{ type: 'navigate', url: 'https://new.express.adobe.com/' }] }))).toEqual({ kind: 'not-canva' });
  });

  it('blocks cross-origin navigation after a valid Canva navigation', () => {
    const result = inspectCanvaRecording(JSON.stringify({ ...canva, steps: [...canva.steps, { type: 'navigate', url: 'https://example.org/' }] }));
    expect(result.kind).toBe('blocked');
  });

  it('blocks cross-origin targets and non-HTTPS targets', () => {
    for (const target of ['https://example.org/', 'http://www.canva.com/', 'javascript:alert(1)']) {
      const result = inspectCanvaRecording(JSON.stringify({ ...canva, steps: [...canva.steps, { type: 'click', target }] }));
      expect(result.kind).toBe('blocked');
    }
  });

  it('blocks unsupported Recorder action types rather than treating them as executable', () => {
    for (const type of ['waitForExpression', 'customStep', 'close', 'emulateNetworkConditions']) {
      expect(inspectCanvaRecording(JSON.stringify({ ...canva, steps: [...canva.steps, { type }] })).kind).toBe('blocked');
    }
  });

  it('binds fingerprints to exact source actions and digests to raw bytes', () => {
    const original = inspectCanvaRecording(JSON.stringify(canva));
    const changed = inspectCanvaRecording(JSON.stringify({ ...canva, steps: [...canva.steps.slice(0, 3), { ...canva.steps[3], value: 'changed' }] }));
    expect(original.kind).toBe('accepted');
    expect(changed.kind).toBe('accepted');
    if (original.kind !== 'accepted' || changed.kind !== 'accepted') return;
    expect(original.inspection.recordingSha256).not.toBe(changed.inspection.recordingSha256);
    expect(original.inspection.recordedSteps[3]?.fingerprint).not.toBe(changed.inspection.recordedSteps[3]?.fingerprint);
  });
});
