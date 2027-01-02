/**
 * Source-bound, deterministic grouping suggestions for local Canva Recorder review.
 * A suggested group is NOT Teacher Modeling, validated UI proof, or a ready prompt.
 * Source actions remain intact and in order; the teacher can alter every suggestion.
 */
import type { CanvaAction, CanvaRecorderInspection } from './canvaRecorderInspection';

export type GroupChoice = 'keep' | 'combine' | 'exclude';
export type GroupRecommendation = GroupChoice | 'needs-review';

export type CanvaActionGroup = Readonly<{
  id: string;
  title: string;
  sourceIndexes: readonly number[];
  sourceActions: readonly CanvaAction[];
  recommendation: GroupRecommendation;
  rationale: string;
  unverifiedActionCount: number;
}>;

const MAX_GROUP_ACTIONS = 7;

function labelCue(action: CanvaAction): string | null {
  const match = action.label.match(/recorded (?:label|field):\s*([^)]*)\)/i);
  if (!match) return null;
  const text = (match[1] ?? '').trim();
  // An image/file locator is not a meaningful screen label or student instruction.
  if (!text || /^local_image_/i.test(text) || text.length > 70) return null;
  return text;
}

function isLowLevel(action: CanvaAction): boolean {
  return action.type === 'setViewport' || action.type === 'keyUp' ||
    (action.type === 'keyDown' && action.label !== 'Confirm key (Enter)');
}

function groupTitle(actions: readonly CanvaAction[]): string {
  if (actions.every(isLowLevel)) return 'Recorder setup or key events';
  const labels = [...new Set(actions.map(labelCue).filter((cue): cue is string => cue !== null))];
  if (labels.length > 0) return `Recorded controls: ${labels.slice(0, 2).join(' → ')}`;
  if (actions.some((action) => action.type === 'navigate')) return 'Navigate within Canva';
  if (actions.some((action) => action.type === 'change')) return 'Text entry (recorded value hidden)';
  return 'Recorded interactions (controls unverified)';
}

function asGroup(inspection: CanvaRecorderInspection, actions: readonly CanvaAction[]): CanvaActionGroup {
  const hasNamedCue = actions.some((action) => labelCue(action) !== null);
  const hasNavigation = actions.some((action) => action.type === 'navigate');
  const hasInput = actions.some((action) => action.type === 'change');
  const lowLevelOnly = actions.every(isLowLevel);
  const namedCues = actions.map(labelCue).filter((cue): cue is string => cue !== null);
  const unverifiedActionCount = actions.filter((action) =>
    (action.type === 'click' || action.type === 'doubleClick') && labelCue(action) === null,
  ).length;
  const hasDismissCue = namedCues.some((cue) => /^(close|collapse|cancel|dismiss)\b/i.test(cue));
  const mostlyUnverified = !hasNavigation && namedCues.length <= 1 && unverifiedActionCount >= 3;
  const recommendation: GroupRecommendation = lowLevelOnly
    ? 'exclude'
    : hasDismissCue || mostlyUnverified
      ? 'needs-review'
      : hasNamedCue || hasNavigation || hasInput
        ? 'keep'
        : 'needs-review';
  return {
    id: `${inspection.recordingSha256}:${actions[0]!.sourceIndex}:${actions.at(-1)!.sourceIndex}`,
    title: groupTitle(actions),
    sourceIndexes: actions.map((action) => action.sourceIndex),
    sourceActions: [...actions],
    recommendation,
    rationale: recommendation === 'exclude'
      ? 'Only low-level setup/key events were recorded in this group.'
      : recommendation === 'needs-review'
        ? 'No named control or navigation cue was recorded. Decide whether this interaction belongs in the tutorial.'
        : 'Suggested from recorded action order and control labels, not verified screenshot or instructional intent.',
    unverifiedActionCount,
  };
}

/**
 * Groups adjacent actions using bounded spans and recorded cues only.
 * This does not rewrite actions, invent a lesson objective, infer screen states,
 * or silently discard any Recorder action. Every action is represented exactly once.
 */
export function suggestCanvaActionGroups(inspection: CanvaRecorderInspection): readonly CanvaActionGroup[] {
  const result: CanvaActionGroup[] = [];
  let current: CanvaAction[] = [];
  const flush = () => {
    if (current.length) result.push(asGroup(inspection, current));
    current = [];
  };
  for (const action of inspection.recordedSteps) {
    const first = current[0];
    const explicitBoundary = action.type === 'navigate' || action.type === 'setViewport';
    const namedAction = action.type === 'click' && labelCue(action) !== null;
    const startNew = current.length > 0 && (
      explicitBoundary ||
      current.length >= MAX_GROUP_ACTIONS ||
      (namedAction && current.length >= 5) ||
      // Don't combine a pure viewport/setup group with meaningful actions.
      (first?.type === 'setViewport' && action.type !== 'setViewport')
    );
    if (startNew) flush();
    current.push(action);
  }
  flush();
  return result;
}

export function groupChoice(group: CanvaActionGroup, override?: GroupChoice): GroupChoice | null {
  return override ?? (group.recommendation === 'needs-review' ? null : group.recommendation);
}

export function summarizeGroupedReview(groups: readonly CanvaActionGroup[], overrides: Readonly<Record<string, GroupChoice>>) {
  let teaching = 0; let combined = 0; let excluded = 0; let pending = 0; let coveredActions = 0;
  let hasPreviousRetained = false;
  for (const group of groups) {
    coveredActions += group.sourceIndexes.length;
    const choice = groupChoice(group, overrides[group.id]);
    if (choice === 'keep') { teaching++; hasPreviousRetained = true; }
    else if (choice === 'combine') {
      if (hasPreviousRetained) combined++;
      else pending++;
    }
    else if (choice === 'exclude') excluded++;
    else pending++;
  }
  return { teaching, combined, excluded, pending, coveredActions, canFinish: pending === 0 && teaching > 0 };
}
