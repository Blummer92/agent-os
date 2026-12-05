import assert from 'node:assert/strict';
import { test } from 'vitest';
import { RabinKarp } from './src/rabin-karp.ts';
import { TokensMap } from '../tokenizer/src/token-map.ts';

const options = { minTokens: 2 };
const token = (value, line, position, end = {}) => ({
  type: 'test', value, range: [position, position + 1],
  loc: { start: { line, column: 1, position }, end: { line, column: 2, position, ...end } },
});
const map = (parts) => new TokensMap(
  'current', '', parts.map((part, i) => token(part, i + 1, i)), 'python', options,
);
const earlier = (frame, i) => ({
  ...frame, sourceId: 'earlier', frameIndex: i + 4,
  start: token('first', 12 + i, i), end: token('last', 13 + i, i + 1),
});

async function run(a = (x) => x, b = (x) => x, { readError, writeError } = {}) {
  const frames = [...map(['a', 'b', 'c', 'd'])];
  assert.equal(frames.length, 3);
  const observed = frames.map(a);
  const known = new Map(frames.map((x, i) => [x.id, b(earlier(x, i), i)]));
  const cursor = observed[Symbol.iterator]();
  return new RabinKarp(options, { emit() {} }, []).run(
    { getFormat: () => 'python', next: () => cursor.next() },
    {
      async get(key) {
        if (readError) throw readError;
        const found = known.get(key);
        if (!found) throw new Error('not found');
        return found;
      },
      async set(_, value) {
        if (writeError) throw writeError;
        return value;
      },
    },
  );
}

test('first and last windows cover exactly two tokens in input order', () => {
  const frames = [...map(['a', 'b', 'c'])];
  assert.deepEqual(frames.map(x => [x.frameIndex, x.start.value, x.end.value]),
    [[0, 'a', 'b'], [1, 'b', 'c']]);
  assert.equal([...map(['a', 'b'])].length, 1);
  assert.deepEqual([...map([])], []);
  assert.deepEqual([...map(['a'])], []);
});

test('the final flush preserves the whole contiguous clone', async () => {
  const [row] = await run();
  assert.equal(row.duplicationA.start.line, 1);
  assert.equal(row.duplicationA.end.line, 4);
  assert.equal(row.duplicationB.start.line, 12);
  assert.equal(row.duplicationB.end.line, 15);
});

for (const side of ['current', 'stored']) {
  for (const [label, value] of [
    ['different file', (x) => ({ ...x, sourceId: 'other' })],
    ['gap', (x) => ({ ...x, frameIndex: x.frameIndex + 3 })],
    ['missing index', (x) => ({ ...x, frameIndex: undefined })],
    ['fractional index', (x) => ({ ...x, frameIndex: x.frameIndex + 0.5 })],
  ]) {
    test(`${side} ${label} flushes instead of enlarging`, async () => {
      const change = (x, i) => i === 1 ? value(x) : x;
      const identity = (x) => x;
      assert.equal((await run(side === 'current' ? change : identity,
        side === 'stored' ? change : identity)).length, 3);
    });
  }
}

test('a true store miss splits two hits; an unexpected read is not a miss', async () => {
  assert.equal((await run(undefined, (x, i) => i === 1 ? null : x)).length, 2);
  await assert.rejects(run(undefined, undefined, { readError: new Error('unavailable'),
    writeError: new Error('unexpected write') }), /jscpd store read failed/);
  await assert.rejects(run(undefined, () => null, { writeError: new Error('unavailable') }),
    /jscpd store write failed/);
});

for (const [label, value, line, column, expected] of [
  ['LF', '\n', 5, 1, 4], ['CRLF', '\r\n', 5, 1, 4],
  ['two newlines', '\n\n', 5, 1, 4], ['no newline', 'x', 5, 1, 5],
  ['other column', '\n', 5, 2, 5], ['line zero', '\n', 0, 1, 0],
  ['line one', '\n', 1, 1, 1],
]) {
  test(`inclusive endpoint: ${label}`, async () => {
    const [row] = await run((x, i) => i === 2 ? { ...x, end: token(value, 4, 8, { line, column }) } : x);
    assert.equal(row.duplicationA.end.line, expected);
    assert.equal(row.duplicationA.range[1], 9);
  });
}

test('missing end location fails closed rather than inventing coordinates', async () => {
  await assert.rejects(run((x, i) => i === 2 ? { ...x, end: { ...x.end, loc: undefined } } : x),
    /Clone end token has no source location/);
});
