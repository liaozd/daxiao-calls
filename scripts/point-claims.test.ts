import test from 'node:test';
import assert from 'node:assert/strict';
import { verifyPointLevel } from './point-claims';
import type { IndexBar } from './types';

function bars(closes: number[]): IndexBar[] {
  return closes.map((close, i) => ({
    date: `2024-0${Math.floor(i / 20) + 1}-${String((i % 20) + 1).padStart(2, '0')}`,
    open: close,
    high: close,
    low: close,
    close,
  }));
}

test('derives side from close comparison when no LLM hint', () => {
  const index = bars([3000, 3020, 3100, 3200]);
  const ver = verifyPointLevel('2024-01-01', 3100, index);
  assert.equal(ver.side, 'up');
  assert.equal(ver.closeAtCall, 3000);
  assert.equal(ver.touchTradingDays, 2);
  assert.equal(ver.touched30, true);
  assert.equal(ver.touched90, true);
  assert.equal(ver.touched365, true); // 第 2 个交易日触及，同样落在 365 窗口内
  assert.equal(ver.touchDate, '2024-01-03');
});

test('LLM side hint overrides the derived direction', () => {
  // 3100 高于收盘 3000，但语义是"跌破 3100"→ 向下验证。
  const ver = verifyPointLevel('2024-01-01', 3100, bars([3000, 3020, 3100, 3200]), 'down');
  assert.equal(ver.side, 'down');
  assert.equal(ver.touchTradingDays, 1);
  assert.equal(ver.touchDate, '2024-01-02');
});

test('verifies downward break and untouched mature window', () => {
  const index = bars([3000, 2980, 2900, 2950]);
  const ver = verifyPointLevel('2024-01-01', 2900, index);
  assert.equal(ver.side, 'down');
  assert.equal(ver.touchTradingDays, 2);
  const untouched = verifyPointLevel('2024-01-01', 4000, bars(Array(35).fill(3000)));
  assert.equal(untouched.touched30, false);
  assert.equal(untouched.touchDate, null);
  const immature = verifyPointLevel('2024-01-01', 4000, bars([3000, 3010, 3020, 3030]));
  assert.equal(immature.touched30, null); // 窗口不足 → 尚未到期
});
