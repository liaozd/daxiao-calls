import assert from 'node:assert/strict';
import test from 'node:test';
import { backfillClaimRelations, canonicalKey, resolveSupersedes } from './claim-key';
import type { Call } from './types';

function call(overrides: Partial<Call>): Call {
  return {
    bv: 'BV1',
    date: '2025-01-01',
    quote: 'q',
    context: '',
    type: '顶底',
    indexLevel: null,
    direction: '看多',
    confidence: 0.9,
    reason: '',
    subject: '上证指数',
    canonicalClaimKey: null,
    ...overrides,
  } as Call;
}

test('canonicalKey composes subject, level and direction', () => {
  assert.equal(canonicalKey({ subject: '上证指数', indexLevel: 3000, direction: '看多' }), '上证指数|3000|看多');
  assert.equal(canonicalKey({ subject: '上证指数', indexLevel: null, direction: '看空' }), '上证指数|-|看空');
  assert.equal(canonicalKey({ subject: '上证指数', indexLevel: 3000, direction: '中性' }), null);
  assert.equal(canonicalKey({ subject: '未知', indexLevel: 3000, direction: '看多' }), null);
});

test('repetitionOf backfills the earliest date of the same key', () => {
  const first = call({ date: '2024-02-01', canonicalClaimKey: '上证指数|-|看多' });
  const second = call({ date: '2025-06-01', canonicalClaimKey: '上证指数|-|看多' });
  backfillClaimRelations([second, first]);
  assert.equal(first.repetitionOf, null);
  assert.equal(second.repetitionOf, '2024-02-01');
});

test('supersedes hint resolves to the closest earlier keyed claim', () => {
  const old = call({
    date: '2024-03-05',
    indexLevel: 3000,
    canonicalClaimKey: '上证指数|3000|看多',
  });
  const current = call({ date: '2025-08-01', supersedesHint: '改口2024年的3000点看多' });
  assert.equal(resolveSupersedes('改口2024年的3000点看多', [old, current], current), '上证指数|3000|看多');
  assert.equal(resolveSupersedes('以前说过', [old, current], current), null);
  assert.equal(resolveSupersedes('2023年的2800点', [old, current], current), null);
});

test('backfill writes supersedes from hints', () => {
  const old = call({
    date: '2024-03-05',
    indexLevel: 3000,
    canonicalClaimKey: '上证指数|3000|看多',
  });
  const current = call({
    date: '2025-08-01',
    canonicalClaimKey: '上证指数|-|看空',
    supersedesHint: '推翻2024年3000点看多',
  });
  backfillClaimRelations([current, old]);
  assert.equal(current.supersedes, '上证指数|3000|看多');
  assert.equal(old.supersedes, null);
});
