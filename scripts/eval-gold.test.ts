import assert from 'node:assert/strict';
import test from 'node:test';
import { evaluate, overlapRatio } from './eval-gold';
import type { GoldAnnotation } from './eval-gold';
import type { Call } from './types';

const TRANSCRIPT = '李大霄说市场见底了不要追高到地球顶';
const transcriptsByBv = new Map([['BV1', TRANSCRIPT]]);

function pred(overrides: Partial<Call>): Call {
  return {
    bv: 'BV1',
    date: '2025-01-01',
    quote: '市场见底了',
    context: '',
    type: '顶底',
    indexLevel: null,
    direction: '看多',
    confidence: 0.9,
    reason: '',
    quoteStart: 4,
    isRecap: false,
    subject: '上证指数',
    ...overrides,
  } as Call;
}

const gold: GoldAnnotation = {
  bv: 'BV1',
  date: '2025-01-01',
  title: '测试',
  annotated: true,
  claims: [
    { quote: '市场见底了', direction: '看多', subject: '上证指数', indexLevel: null, isRecap: false },
    { quote: '不要追高到地球顶', direction: '看空', subject: '上证指数', indexLevel: null, isRecap: false },
  ],
};

test('overlapRatio is relative to the shorter span', () => {
  assert.equal(overlapRatio(0, 10, 0, 10), 1);
  assert.equal(overlapRatio(0, 10, 9, 20), 0.1);
  assert.equal(overlapRatio(0, 5, 5, 10), 0);
});

test('matched pairs score fields; unmatched gold is a miss', () => {
  const report = evaluate([gold], new Map([['BV1', [pred({})]]]), transcriptsByBv);
  assert.equal(report.goldClaims, 2);
  assert.equal(report.predictedClaims, 1);
  assert.equal(report.matched, 1);
  assert.equal(report.precision, 100);
  assert.equal(report.recall, 50);
  assert.equal(report.misses[0].quote, '不要追高到地球顶');
  assert.equal(report.fields.direction.accuracy, 100);
  assert.equal(report.fields.subject.accuracy, 100);
  assert.equal(report.annotationErrors.length, 0);
});

test('unmatched predictions are reported as hallucinations', () => {
  const report = evaluate(
    [gold],
    new Map([['BV1', [pred({}), pred({ quote: '今天天气不错', quoteStart: 0 })]]]),
    transcriptsByBv,
  );
  assert.equal(report.hallucinations.length, 1);
  assert.equal(report.precision, 50);
});

test('empty extraction yields recall 0 without crashing', () => {
  const report = evaluate([gold], new Map(), transcriptsByBv);
  assert.equal(report.recall, 0);
  assert.equal(report.precision, null);
  assert.equal(report.matched, 0);
});

test('gold quotes that cannot align are annotation errors, not misses', () => {
  const bad: GoldAnnotation = {
    ...gold,
    claims: [{ quote: '这段内容不在转录里', direction: '看多' }],
  };
  const report = evaluate([bad], new Map([['BV1', [pred({})]]]), transcriptsByBv);
  assert.equal(report.annotationErrors.length, 1);
  assert.equal(report.misses.length, 0);
  assert.equal(report.precision, 0);
});
