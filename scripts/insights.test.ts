import assert from 'node:assert/strict';
import test from 'node:test';
import { buildInsights } from './insights';
import { CLAIM_SCHEMA_VERSION, type Call, type IndexBar } from './types';

const index: IndexBar[] = Array.from({ length: 120 }, (_, i) => {
  const date = new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10);
  const close = 3000 + i * 10;
  return { date, open: close, high: close, low: close, close };
});

function call(overrides: Partial<Call> = {}): Call {
  return {
    bv: 'BV1',
    date: '2024-01-01',
    quote: '我看好上证指数',
    context: '',
    type: '顶底',
    indexLevel: null,
    direction: '看多',
    confidence: 0.9,
    reason: 'test',
    schemaVersion: CLAIM_SCHEMA_VERSION,
    speaker: '李大霄',
    claimStatus: 'confirmed',
    subject: '上证指数',
    horizon: '中期',
    condition: null,
    certainty: '高',
    canonicalClaimKey: '上证-看多',
    extraction: {
      mode: 'llm',
      model: 'test',
      promptVersion: 'test',
      schemaVersion: CLAIM_SCHEMA_VERSION,
      validatedAt: '2026-11-29T00:00:00Z',
    },
    ...overrides,
  };
}

test('builds transparent annual stats from semantic calls only', () => {
  const insights = buildInsights(
    [call(), call({ bv: 'BV2', direction: '看空' }), call({ bv: 'BV3', claimStatus: 'needs_review' })],
    index,
    '2026-11-29T00:00:00Z',
  );
  const year = insights.years[0];
  assert.equal(year.candidateCount, 3);
  assert.equal(year.semanticCount, 2);
  assert.equal(year.verifiableCount, 2);
  assert.equal(year.windows.d30.matured, 2);
  assert.equal(year.windows.d30.correct, 1);
  assert.equal(year.windows.d30.accuracy, 50);
  assert.equal(year.cases.length, 2);
});

test('empty direction sample is null rather than zero percent', () => {
  const insights = buildInsights([call({ date: '2025-01-01' })], index);
  const year = insights.years.find((item) => item.year === '2025')!;
  assert.equal(year.verifiableCount, 0);
  assert.equal(year.windows.d30.matured, 0);
  assert.equal(year.windows.d30.accuracy, null);
});

test('limits representative cases per video and theme', () => {
  const calls = Array.from({ length: 10 }, (_, i) =>
    call({ bv: 'BV1', quote: `观点${i}`, canonicalClaimKey: 'same-theme' }),
  );
  const year = buildInsights(calls, index).years[0];
  assert.equal(year.cases.length, 2);
});
