import './canva-review.css';
import { useMemo, useState } from 'react';
import type { CanvaRecorderInspection } from './canvaRecorderInspection';
import {
  groupChoice, suggestCanvaActionGroups, summarizeGroupedReview,
  type GroupChoice,
} from './canvaGrouping';
import { CanvaMockFrame } from './CanvaMockFrames';

/** Local visual sandbox, not an authorization to replay Canva or generate prompts. */
export function CanvaRecorderReview({ inspection }: { inspection: CanvaRecorderInspection }) {
  const groups = useMemo(() => suggestCanvaActionGroups(inspection), [inspection]);
  // The first viewport/setup group is usually uninteresting to the teacher.
  const [active, setActive] = useState<number>(Math.max(0, groups.findIndex((group) => group.recommendation !== 'exclude')));
  const [overrides, setOverrides] = useState<Record<string, GroupChoice>>({});
  const [completed, setCompleted] = useState(false);
  const summary = summarizeGroupedReview(groups, overrides);
  const selected = groups[active];
  if (!selected) return <div className="panel" role="alert">No recorded Canva actions are available for this review.</div>;
  const choice = groupChoice(selected, overrides[selected.id]);
  const previousRetained = groups.slice(0, active).some((earlier) => {
    const earlierChoice = groupChoice(earlier, overrides[earlier.id]);
    return earlierChoice === 'keep' || earlierChoice === 'combine';
  });
  const changeChoice = (newChoice: GroupChoice) => {
    setOverrides((current) => ({ ...current, [selected.id]: newChoice }));
    setCompleted(false);
  };
  return <div className="panel canva-visual-review" aria-label="Canva visual group review">
    <p className="step-kicker">Stage 3 · Visual review preview</p>
    <h2>See the tutorial one step at a time.</h2>
    <p className="boundary-note" role="status">
      <strong>TEST MODE — SIMULATED SCREENS.</strong> These pictures are generic illustrations, NOT screenshots of your Canva session.
      The highlighted circle is not a verified click location. Live capture, page state and teacher modeling have not been validated.
    </p>
    <div className="canva-review-metrics" aria-label="Canva grouping summary">
      <p><strong>{inspection.actionsFound}</strong> recorded actions</p>
      <p><strong>{groups.length}</strong> suggested groups</p>
      <p><strong>{summary.pending}</strong> groups need a decision</p>
    </div>

    <div className="canva-carousel-topline">
      <p className="step-kicker">Suggested group {active + 1} of {groups.length}</p>
      <label htmlFor="canva-slide-picker">Jump to group</label>
      <select id="canva-slide-picker" value={active} onChange={(event: { target: { value: string } }) => setActive(Number(event.target.value))}>
        {groups.map((group, index) => <option key={group.id} value={index}>{index + 1}: {group.title.slice(0, 45)}</option>)}
      </select>
    </div>
    <div className="canva-carousel-track" aria-label="Review progress">
      {groups.map((group, index) => <button
        key={group.id} type="button" aria-label={`Go to group ${index + 1}`}
        aria-current={index === active ? 'step' : undefined}
        className={index === active ? 'canva-carousel-dot current' : 'canva-carousel-dot'}
        onClick={() => setActive(index)}
        title={group.title}
      />)}
    </div>

    <article className="canva-carousel-slide" data-testid="canva-carousel-slide">
      <h3>{selected.title}</h3>
      <p className="canva-group-rationale">{selected.sourceActions.length} original actions · Source indexes {selected.sourceIndexes[0]}–{selected.sourceIndexes.at(-1)}.</p>
      <div className="canva-before-after" aria-label="Illustrative before and after preview">
        <CanvaMockFrame group={selected} phase="before"/>
        <CanvaMockFrame group={selected} phase="after"/>
      </div>
      <p className="canva-mock-disclaimer">The mock panels are generated automatically from a local static illustration. They do not show actual Canva pixels, actual screenshot changes, or precisely measured click coordinates.</p>
      <p><strong>Suggested classification:</strong> {selected.recommendation === 'keep' ? 'Keep as draft teaching step' : selected.recommendation === 'exclude' ? 'Exclude setup/noise' : 'Needs teacher review'}</p>
      <p className="canva-group-rationale">{selected.rationale}</p>
      {selected.unverifiedActionCount > 0 && <p>{selected.unverifiedActionCount} interaction(s) have no verified recorded control label.</p>}
      <p><strong>Your decision:</strong> {choice === 'keep' ? 'Teaching step' : choice === 'combine' ? 'Combine with previous' : choice === 'exclude' ? 'Not instructional' : 'Decision needed'}</p>
      <div className="review-actions">
        <button className="secondary" aria-pressed={choice === 'keep'} onClick={() => changeChoice('keep')}>Keep group</button>
        <button className="secondary" disabled={!previousRetained} aria-pressed={choice === 'combine'} onClick={() => changeChoice('combine')}>Combine with previous</button>
        <button className="secondary" aria-pressed={choice === 'exclude'} onClick={() => changeChoice('exclude')}>Not instructional</button>
      </div>
      <details className="canva-action-details">
        <summary>View {selected.sourceActions.length} original Recorder actions</summary>
        <ol>{selected.sourceActions.map((action) => <li key={action.sourceIndex}>
          <span>{action.sourceIndex + 1}. {action.label}</span>
          <small>Source #{action.sourceIndex}; fingerprint {action.fingerprint.slice(0, 12)}…</small>
        </li>)}</ol>
      </details>
    </article>

    <div className="canva-carousel-controls">
      <button className="secondary" type="button" disabled={active === 0} onClick={() => setActive((index) => index - 1)}>Previous group</button>
      <span aria-live="polite">{active + 1} / {groups.length}</span>
      <button className="primary" type="button" disabled={active === groups.length - 1} onClick={() => setActive((index) => index + 1)}>Next group</button>
    </div>
    <div className="canva-review-footer">
      <p>{summary.coveredActions} of {inspection.actionsFound} original actions remain traceable by source index and fingerprint.</p>
      {!summary.canFinish && <p role="status">
        {summary.pending > 0 ? `Choose an option for ${summary.pending} uncertain group(s) to finish.` : 'Keep at least one group as a teaching step to finish.'}
      </p>}
      <button className="primary" type="button" disabled={!summary.canFinish} onClick={() => setCompleted(true)}>Finish grouped review</button>
      {completed && <div role="status" className="canva-completion">
        <h3>Grouped source-action review completed</h3>
        <p>{summary.teaching} draft teaching groups · {summary.combined} combined groups · {summary.excluded} excluded groups.</p>
        <p>No recording replay, network request, screenshot capture, or account write occurred.</p>
        <p className="boundary-note">Prompts and Ready are BLOCKED: approved Teacher Modeling/route evidence and authenticated screenshot evidence are not supplied. Mock panels must never be used as real source evidence.</p>
      </div>}
    </div>
  </div>;
}
