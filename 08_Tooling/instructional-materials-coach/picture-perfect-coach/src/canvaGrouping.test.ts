import { inspectCanvaRecording } from './canvaRecorderInspection';
import { groupChoice, suggestCanvaActionGroups, summarizeGroupedReview } from './canvaGrouping';

function inspect(steps: Record<string, unknown>[]) {
  const result = inspectCanvaRecording(JSON.stringify({ title: 'Synthetic Canva review', steps }));
  if (result.kind !== 'accepted') throw new Error('Expected accepted synthetic Canva recording.');
  return result.inspection;
}

describe('source-bound Canva teaching-step suggestions', () => {
  const recording = [
    { type: 'setViewport', width: 1256, height: 554 },
    { type: 'navigate', url: 'https://www.canva.com/' },
    { type: 'click', target: 'main' },
    { type: 'click', target: 'main', selectors: [['aria/Your projects']] },
    { type: 'click', target: 'main', selectors: [['text/New folder']] },
    { type: 'change', target: 'main', value: 'private title', selectors: [['aria/Name']] },
    { type: 'keyDown', target: 'main', key: 'Enter' },
    { type: 'keyUp', target: 'main', key: 'Enter' },
    { type: 'click', target: 'main', selectors: [['aria/Open']] },
  ];

  it('covers each original action exactly once and preserves order and fingerprint', () => {
    const inspection = inspect(recording);
    const groups = suggestCanvaActionGroups(inspection);
    expect(groups.length).toBeLessThan(inspection.actionsFound);
    const originals = groups.flatMap((group) => group.sourceActions);
    expect(originals).toEqual(inspection.recordedSteps);
    expect(groups.flatMap((group) => group.sourceIndexes)).toEqual(inspection.recordedSteps.map((action) => action.sourceIndex));
    for (const group of groups) expect(group.id).toContain(inspection.recordingSha256);
  });

  it('suggests exclusion for viewport only and keeps control names as unverified cues', () => {
    const groups = suggestCanvaActionGroups(inspect(recording));
    expect(groups[0]?.recommendation).toBe('exclude');
    expect(groups.some((group) => group.title.includes('Your projects'))).toBe(true);
    expect(groups.some((group) => group.title.includes('New folder'))).toBe(true);
    expect(JSON.stringify(groups)).not.toContain('private title');
  });

  it('does not treat unlabelled clicks as teacher-approved actions', () => {
    const groups = suggestCanvaActionGroups(inspect([
      { type: 'navigate', url: 'https://www.canva.com/' },
      ...Array.from({ length: 16 }, () => ({ type: 'click', target: 'main' })),
    ]));
    expect(groups.some((group) => group.recommendation === 'needs-review')).toBe(true);
    expect(summarizeGroupedReview(groups, {}).canFinish).toBe(false);
  });

  it('requires a teacher decision for uncertain groups before completing the local review', () => {
    const groups = suggestCanvaActionGroups(inspect([
      { type: 'navigate', url: 'https://www.canva.com/' },
      ...Array.from({ length: 16 }, () => ({ type: 'click', target: 'main' })),
    ]));
    const pending = groups.find((group) => group.recommendation === 'needs-review');
    if (!pending) throw new Error('Expected an uncertain group');
    expect(groupChoice(pending)).toBe(null);
    const decisions = Object.fromEntries(groups.filter((group) => group.recommendation === 'needs-review').map((group) => [group.id, 'exclude' as const]));
    expect(summarizeGroupedReview(groups, decisions).canFinish).toBe(true);
  });

  it('cannot combine a group before any retained teaching group', () => {
    const groups = suggestCanvaActionGroups(inspect(recording));
    const first = groups[0];
    if (!first) throw new Error('Missing group');
    expect(summarizeGroupedReview(groups, { [first.id]: 'combine' }).canFinish).toBe(false);
  });

  it('does not leak typed fields into group labels or source-event details', () => {
    const inspection = inspect(recording);
    const renderedModel = JSON.stringify(suggestCanvaActionGroups(inspection));
    expect(renderedModel).not.toContain('private title');
    expect(renderedModel).toContain('Name');
    expect(renderedModel).not.toContain('"execution_authorized":true');
  });
});
