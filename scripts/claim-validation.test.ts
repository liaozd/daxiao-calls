import assert from 'node:assert/strict';
import test from 'node:test';
import { validateLlmCalls } from './claim-validation';
import { isPublicSemanticCall, verifyCall } from './verification';
import type { IndexBar } from './types';
import type { CallDraft } from './regex-recall';

const draft: CallDraft = {
  bv: 'BVtest',
  date: '2024-09-18',
  quote: '主持人问您当年是否提出过地球顶李大霄说如果跌破4000点就不要追高',
  context: '',
};

function raw(overrides: Record<string, unknown> = {}) {
  return {
    id: 0,
    quote: '如果跌破4000点就不要追高',
    type: '点位',
    indexLevel: 4000,
    direction: '看空',
    confidence: 0.9,
    reason: '条件性风险提醒',
    speaker: '李大霄',
    claimStatus: 'confirmed',
    subject: '上证指数',
    horizon: '短期',
    condition: '跌破4000点',
    certainty: '高',
    canonicalClaimKey: '上证-4000点-看空',
    ...overrides,
  };
}

test('keeps a verbatim, attributed, high-confidence call', () => {
  const result = validateLlmCalls([raw()], [draft], 'test-model', '2026-11-29T00:00:00Z');
  assert.equal(result.calls.length, 1);
  assert.equal(result.rejected.length, 0);
  assert.equal(result.calls[0].claimStatus, 'confirmed');
  assert.equal(result.calls[0].speaker, '李大霄');
  assert.equal(result.calls[0].condition, '跌破4000点');
});

test('rejects a rewritten quote', () => {
  const result = validateLlmCalls([raw({ quote: '如果跌破四千点就不要追高' })], [draft], 'test-model');
  assert.equal(result.calls.length, 0);
  assert.match(result.rejected[0].reason, /逐字子串/);
});

test('demotes low-confidence calls to review', () => {
  const result = validateLlmCalls([raw({ confidence: 0.4 })], [draft], 'test-model');
  assert.equal(result.calls[0].claimStatus, 'needs_review');
  assert.match(result.calls[0].extraction?.rejectionReason ?? '', /置信度/);
});

test('does not confirm a host-attributed call', () => {
  const result = validateLlmCalls([raw({ speaker: '主持人' })], [draft], 'test-model');
  assert.equal(result.calls[0].claimStatus, 'needs_review');
  assert.match(result.calls[0].extraction?.rejectionReason ?? '', /李大霄本人/);
});

test('rejects illegal enums and out-of-range ids', () => {
  const result = validateLlmCalls(
    [raw({ direction: '买入' }), raw({ id: 4 })],
    [draft],
    'test-model',
  );
  assert.equal(result.calls.length, 0);
  assert.equal(result.rejected.length, 2);
});

test('audits a mixed 20-item batch: 12 public, 6 review, 2 rejected', () => {
  const drafts = Array.from({ length: 20 }, (_, i) => ({
    bv: `BV${i}`,
    date: '2024-09-18',
    quote: `李大霄说第${i}条好股票观点`,
    context: '',
  }));
  const responses = drafts.map((_, i) => {
    const base = raw({
      id: i,
      quote: `第${i}条好股票观点`,
      type: '顶底',
      indexLevel: 3000,
      direction: i < 12 ? '看多' : '看空',
      subject: '上证指数',
      horizon: '中期',
      condition: null,
      canonicalClaimKey: null,
    });
    if (i >= 12 && i < 15) return { ...base, confidence: 0.4 };
    if (i >= 15 && i < 18) return { ...base, speaker: '主持人' };
    if (i >= 18) return { ...base, quote: `第${i}条好股观点` };
    return base;
  });
  const result = validateLlmCalls(responses, drafts, 'test-model');
  const publicCalls = result.calls.filter(isPublicSemanticCall);
  const reviewCalls = result.calls.filter((item) => item.claimStatus === 'needs_review');

  assert.equal(result.calls.length, 18);
  assert.equal(result.rejected.length, 2);
  assert.equal(publicCalls.length, 12, '公开通过率应为 12/20，其余样本必须隔离');
  assert.equal(reviewCalls.length, 6);
  assert.equal(result.rejected.filter((item) => /逐字子串/.test(item.reason)).length, 2);
  assert.equal(reviewCalls.filter((item) => /置信度/.test(item.extraction?.rejectionReason ?? '')).length, 3);
  assert.equal(reviewCalls.filter((item) => /李大霄本人/.test(item.extraction?.rejectionReason ?? '')).length, 3);

  const makeIndex = (step: number): IndexBar[] =>
    Array.from({ length: 400 }, (_, i) => {
      const date = new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10);
      const close = 3000 + i * step;
      return { date, open: close, high: close + 1, low: close - 1, close };
    });
  for (const call of publicCalls) {
    const ver = verifyCall(call, makeIndex(call.direction === '看多' ? 10 : -10));
    assert.equal(ver.directionCorrect30, true);
    assert.equal(ver.directionCorrect90, true);
  }
});
