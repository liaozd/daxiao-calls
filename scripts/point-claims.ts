import type { IndexBar } from './types';

/** 合理上证点位区间；LLM 输出的 indexLevel 超出区间时不进入点位层。 */
export const POINT_LEVEL_MIN = 500;
export const POINT_LEVEL_MAX = 7000;

export interface PointVerification {
  level: number;
  closeAtCall: number | null;
  /** 从宣称日收盘看，触及该点位需要的方向。 */
  side: 'up' | 'down' | null;
  touched30: boolean | null;
  touched90: boolean | null;
  touched365: boolean | null;
  touchDate: string | null;
  touchTradingDays: number | null;
}

const EMPTY = (level: number): PointVerification => ({
  level,
  closeAtCall: null,
  side: null,
  touched30: null,
  touched90: null,
  touched365: null,
  touchDate: null,
  touchTradingDays: null,
});

/**
 * 宣称后 N 个交易日内收盘是否首次触及点位。side 优先取 LLM 语义方向
 * （向上=触及、向下=告破），缺省时按宣称日收盘与点位的相对位置推导；窗口不足为 null（尚未到期）。
 */
export function verifyPointLevel(
  date: string,
  level: number,
  index: IndexBar[],
  sideHint?: 'up' | 'down' | null,
): PointVerification {
  const start = index.findIndex((bar) => bar.date >= date);
  if (start < 0) return EMPTY(level);
  const closeAtCall = index[start].close;
  const side: 'up' | 'down' =
    sideHint ?? (level >= closeAtCall ? 'up' : 'down');
  let touchIdx: number | null = null;
  for (let i = start + 1; i < index.length; i += 1) {
    const hit = side === 'up' ? index[i].close >= level : index[i].close <= level;
    if (hit) {
      touchIdx = i;
      break;
    }
  }
  const touchedWithin = (n: number): boolean | null => {
    if (touchIdx != null) return touchIdx - start <= n;
    return index.length - 1 - start >= n ? false : null;
  };
  return {
    level,
    closeAtCall,
    side,
    touched30: touchedWithin(30),
    touched90: touchedWithin(90),
    touched365: touchedWithin(365),
    touchDate: touchIdx != null ? index[touchIdx].date : null,
    touchTradingDays: touchIdx != null ? touchIdx - start : null,
  };
}
