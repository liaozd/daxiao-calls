import test from 'node:test';
import assert from 'node:assert/strict';
import { aggregateFamousTerms, termHits } from './famous-terms';
import type { Call } from './types';

function call(bv: string, date: string, quote: string, videoTitle = ''): Call {
  return { bv, date, quote, context: '', type: '未分类', indexLevel: null, direction: '中性', confidence: 0, reason: '', videoTitle };
}

test('tags quotes and titles with famous terms', () => {
  assert.deepEqual(termHits(call('BV1', '2024-01-01', '走势证明这个钻石底仅仅只是暂时的底部')), ['钻石底']);
  assert.deepEqual(termHits(call('BV2', '2024-01-02', '大盘点评', '婴儿底还在')), ['婴儿底']);
  assert.deepEqual(termHits(call('BV3', '2024-01-03', '普通复盘')), []);
});

test('aggregates counts, span and examples; drops zero-hit terms', () => {
  const stats = aggregateFamousTerms([
    call('BV1', '2024-01-01', '钻石底成立'),
    call('BV2', '2024-02-01', '钻石底告破'),
    call('BV3', '2024-03-01', '无梗复盘'),
  ]);
  assert.equal(stats.length, 1);
  assert.equal(stats[0].term, '钻石底');
  assert.equal(stats[0].count, 2);
  assert.equal(stats[0].firstDate, '2024-01-01');
  assert.equal(stats[0].lastDate, '2024-02-01');
  assert.equal(stats[0].examples.length, 2);
});
