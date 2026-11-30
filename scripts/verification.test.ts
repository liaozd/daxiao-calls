import assert from 'node:assert/strict';
import test from 'node:test';
import { CLAIM_SCHEMA_VERSION, type Call, type IndexBar } from './types';
import { callDisplayStatus, isPublicSemanticCall, isVerifiableCall, verifyCall } from './verification';

function makeIndex(length: number, start = 3000, step = 10): IndexBar[] {
  return Array.from({ length }, (_, i) => {
    const date = new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10);
    const close = start + i * step;
    return { date, open: close, high: close + 1, low: close - 1, close };
  });
}

function makeCall(overrides: Partial<Call> = {}): Call {
  return {
    bv: 'BVtest',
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
    canonicalClaimKey: null,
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

test('bullish call is correct after a rise', () => {
  const call = makeCall();
  const ver = verifyCall(call, makeIndex(100));
  assert.equal(ver.d30, 10);
  assert.equal(ver.directionCorrect30, true);
  assert.equal(ver.directionCorrect90, true);
  assert.equal(isVerifiableCall(call), true);
});

test('bearish call is correct after a fall', () => {
  const call = makeCall({ direction: '看空' });
  const ver = verifyCall(call, makeIndex(100, 3000, -10));
  assert.equal(ver.d30, -10);
  assert.equal(ver.directionCorrect30, true);
});

test('conditional call is not scored', () => {
  const call = makeCall({ condition: '如果跌破3000点' });
  assert.equal(isVerifiableCall(call), false);
  assert.equal(verifyCall(call, makeIndex(100)).directionCorrect30, null);
});

test('immature window stays unknown', () => {
  const call = makeCall({ date: '2024-01-20' });
  const ver = verifyCall(call, makeIndex(40));
  assert.equal(ver.matured30, false);
  assert.equal(ver.d30, null);
  assert.equal(ver.directionCorrect30, null);
});

test('display status separates confirmed, candidate and review calls', () => {
  assert.equal(callDisplayStatus(makeCall()), 'confirmed');
  assert.equal(callDisplayStatus(makeCall({
    extraction: { mode: 'regex', model: null, promptVersion: null, schemaVersion: CLAIM_SCHEMA_VERSION, validatedAt: null },
  })), 'candidate');
  assert.equal(callDisplayStatus(makeCall({ claimStatus: 'needs_review' })), 'review');
});

test('fallback data is not a public semantic call', () => {
  const call = makeCall({
    schemaVersion: undefined,
    speaker: undefined,
    claimStatus: undefined,
    confidence: 0.3,
    extraction: {
      mode: 'regex',
      model: null,
      promptVersion: null,
      schemaVersion: CLAIM_SCHEMA_VERSION,
      validatedAt: null,
    },
  });
  assert.equal(isPublicSemanticCall(call), false);
});
