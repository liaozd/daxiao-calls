import assert from 'node:assert/strict';
import test from 'node:test';
import { alignQuote, normalizeTranscript, validateLlmClaims } from './claim-validation';
import { isPublicSemanticCall, verifyCall } from './verification';
import type { IndexBar, VideoRecord } from './types';

const video: VideoRecord = {
  bv: 'BVtest',
  date: '2024-09-18',
  title: '测试视频',
  duration: '03:00',
  subtitle: 'ai-zh',
  sourceFile: '2024-09.md',
  text: '主持人问您当年是否提出过地球顶李大霄说如果跌破4000点就不要追高',
};
const text = normalizeTranscript(video.text);

function raw(overrides: Record<string, unknown> = {}) {
  return {
    quote: '如果跌破4000点就不要追高',
    corrected: null,
    type: '点位',
    indexLevel: 4000,
    side: '向下',
    direction: '看空',
    confidence: 0.9,
    reason: '条件性风险提醒',
    speaker: '李大霄',
    claimStatus: 'confirmed',
    subject: '上证指数',
    horizon: '短期',
    condition: '跌破4000点',
    certainty: '高',
    isRecap: false,
    supersedes: null,
    ...overrides,
  };
}

const validate = (items: unknown[], v = video) =>
  validateLlmClaims(items, v, normalizeTranscript(v.text), 'test-model', '2026-12-01T00:00:00Z');

test('alignQuote finds verbatim, fuzzy and missing quotes', () => {
  assert.deepEqual(alignQuote('李大霄说钻石低来了', '钻石低来了'), {
    start: 4,
    end: 9,
    distance: 0,
  });
  const fuzzy = alignQuote('李大霄说钻石低来了', '钻石底来了');
  assert.equal(fuzzy?.distance, 1);
  assert.equal(fuzzy?.start, 4);
  assert.equal(alignQuote('李大霄说钻石低来了', '完全无关的一句长话内容'), null);
  assert.equal(alignQuote('abc', ''), null);
});

test('keeps a verbatim, attributed, high-confidence call', () => {
  const result = validate([raw()]);
  assert.equal(result.calls.length, 1);
  assert.equal(result.rejected.length, 0);
  const call = result.calls[0];
  assert.equal(call.claimStatus, 'confirmed');
  assert.equal(call.speaker, '李大霄');
  assert.equal(call.condition, '跌破4000点');
  assert.equal(call.side, 'down');
  assert.equal(call.corrected, null);
  assert.equal(call.canonicalClaimKey, '上证指数|4000|看空');
  assert.equal(text.slice(call.quoteStart!, call.quoteStart! + call.quote.length), call.quote);
});

test('fuzzy-aligns an ASR-corrected quote keeping verbatim and corrected', () => {
  const asrVideo: VideoRecord = { ...video, text: '李大霄说钻石低就在这个位置' };
  const result = validate(
    [raw({ quote: '钻石底就在这个位置', type: '顶底', indexLevel: null, condition: null })],
    asrVideo,
  );
  assert.equal(result.calls.length, 1);
  assert.equal(result.calls[0].quote, '钻石低就在这个位置');
  assert.equal(result.calls[0].corrected, '钻石底就在这个位置');
});

test('rejects hallucinated quotes beyond tolerance', () => {
  const result = validate([raw({ quote: '这句话在原文里完全不存在的内容' })]);
  assert.equal(result.calls.length, 0);
  assert.match(result.rejected[0].reason, /无法对齐/);
});

test('rejects missing isRecap and illegal enums', () => {
  const missing = { ...raw() } as Record<string, unknown>;
  delete missing.isRecap;
  const result = validate([missing, raw({ direction: '买入' }), raw({ side: '横盘' })]);
  assert.equal(result.calls.length, 0);
  assert.match(result.rejected[0].reason, /isRecap/);
  assert.match(result.rejected[1].reason, /direction/);
  assert.match(result.rejected[2].reason, /字段非法/);
});

test('demotes low-confidence calls to review', () => {
  const result = validate([raw({ confidence: 0.4 })]);
  assert.equal(result.calls[0].claimStatus, 'needs_review');
  assert.match(result.calls[0].extraction?.rejectionReason ?? '', /置信度/);
});

test('does not confirm a host-attributed call', () => {
  const result = validate([raw({ speaker: '主持人' })]);
  assert.equal(result.calls[0].claimStatus, 'needs_review');
  assert.match(result.calls[0].extraction?.rejectionReason ?? '', /李大霄本人/);
});

test('audits a mixed 20-item batch: 12 public, 6 review, 2 rejected', () => {
  const sentences = Array.from({ length: 20 }, (_, i) => `李大霄说第${i}条好股票观点`);
  const batchVideo: VideoRecord = { ...video, text: sentences.join('') };
  const items = sentences.map((sentence, i) => {
    const base = raw({
      quote: sentence.slice(4),
      type: '顶底',
      indexLevel: 3000,
      direction: i < 12 ? '看多' : '看空',
      subject: '上证指数',
      horizon: '中期',
      condition: null,
    });
    if (i >= 12 && i < 15) return { ...base, confidence: 0.4 };
    if (i >= 15 && i < 18) return { ...base, speaker: '主持人' };
    if (i >= 18) return { ...base, quote: `不存在这句话编号${i}的内容啊` };
    return base;
  });
  const result = validate(items, batchVideo);
  const publicCalls = result.calls.filter(isPublicSemanticCall);
  const reviewCalls = result.calls.filter((item) => item.claimStatus === 'needs_review');

  assert.equal(result.calls.length, 18);
  assert.equal(result.rejected.length, 2);
  assert.equal(publicCalls.length, 12, '公开通过率应为 12/20，其余样本必须隔离');
  assert.equal(reviewCalls.length, 6);
  assert.equal(result.rejected.filter((item) => /无法对齐/.test(item.reason)).length, 2);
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
