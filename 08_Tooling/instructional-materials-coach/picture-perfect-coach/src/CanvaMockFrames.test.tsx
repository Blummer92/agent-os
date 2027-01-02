import { render, screen } from '@testing-library/react';
import { CanvaMockFrame } from './CanvaMockFrames';
import type { CanvaActionGroup } from './canvaGrouping';

const group: CanvaActionGroup = {
  id: 'demo-group', title: 'Recorded controls: New folder', sourceIndexes: [4, 5],
  sourceActions: [
    { sourceIndex: 4, type: 'click', label: 'click (recorded label: New folder)', fingerprint: 'a'.repeat(64) },
    { sourceIndex: 5, type: 'change', label: 'Text entry (recorded field: Name)', fingerprint: 'b'.repeat(64) },
  ],
  recommendation: 'keep', rationale: 'Recorded cue only', unverifiedActionCount: 0,
};

describe('Canva mock storyboard frames', () => {
  it('labels BEFORE and AFTER as simulated, never real captured screenshots', () => {
    const { container } = render(<div><CanvaMockFrame group={group} phase="before"/><CanvaMockFrame group={group} phase="after"/></div>);
    expect(screen.getByRole('img', { name: /Simulated before preview, not a real Canva screenshot/ })).toBeTruthy();
    expect(screen.getByRole('img', { name: /Simulated after preview, not a real Canva screenshot/ })).toBeTruthy();
    expect(container.textContent).toContain('SIMULATED FRAME');
    expect(container.textContent).toContain('NOT CAPTURE EVIDENCE');
  });
  it('places a schematic highlight only in the after illustration, not in a source screenshot', () => {
    const { container } = render(<div><CanvaMockFrame group={group} phase="before"/><CanvaMockFrame group={group} phase="after"/></div>);
    const before = container.querySelector('[data-testid="mock-before"]');
    const after = container.querySelector('[data-testid="mock-after"]');
    expect(before?.textContent).not.toContain('Illustrative callout');
    expect(after?.textContent).toContain('Illustrative callout');
  });
});
