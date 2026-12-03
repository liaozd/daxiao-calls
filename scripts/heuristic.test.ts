import test from 'node:test';
import assert from 'node:assert/strict';
import { displayDirection, heuristicAttitude } from './heuristic';
import type { Call } from './types';

function call(over: Partial<Call> = {}): Call {
  return {
    bv: 'BV1', date: '2024-01-01', quote: '', context: '', type: '未分类',
    indexLevel: null, direction: '中性', confidence: 0, reason: '', ...over,
  };
}

test('scores bull, bear and neutral quotes', () => {
  assert.equal(heuristicAttitude('底部已经成立，现在是买入机会').direction, '看多');
  assert.equal(heuristicAttitude('顶部风险很大，建议卖出减仓').direction, '看空');
  assert.equal(heuristicAttitude('今天回顾一下盘面走势').direction, '中性');
});

test('confirmed semantic direction overrides heuristic', () => {
  const confirmed = call({
    direction: '看空',
    schemaVersion: 2,
    speaker: '李大霄',
    claimStatus: 'confirmed',
    confidence: 0.9,
    extraction: { mode: 'llm', model: 'm', promptVersion: 'p', schemaVersion: 2, validatedAt: '2024-01-01' },
  });
  assert.equal(displayDirection(confirmed, '看多').direction, '看空');
  assert.equal(displayDirection(confirmed, '看多').source, 'confirmed');
  assert.equal(displayDirection(call(), '看多').source, 'heuristic');
});
