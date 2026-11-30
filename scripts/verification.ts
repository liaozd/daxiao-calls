import { hashText } from './extraction-cache';
import {
  PUBLISH_CONFIDENCE_THRESHOLD,
  type Call,
  type IndexBar,
} from './types';

export interface Verification {
  closeAtCall: number | null;
  d30: number | null;
  d90: number | null;
  matured30: boolean;
  matured90: boolean;
  directionCorrect30: boolean | null;
  directionCorrect90: boolean | null;
}

export function isPublicSemanticCall(call: Call): boolean {
  return (
    (call.schemaVersion ?? 0) >= 2 &&
    call.extraction?.mode === 'llm' &&
    call.claimStatus === 'confirmed' &&
    call.speaker === '李大霄' &&
    call.confidence >= PUBLISH_CONFIDENCE_THRESHOLD
  );
}

export type CallDisplayStatus = 'confirmed' | 'candidate' | 'review';

export function callDisplayStatus(call: Call): CallDisplayStatus {
  if (isPublicSemanticCall(call)) return 'confirmed';
  if (call.extraction?.mode === 'regex') return 'candidate';
  return 'review';
}

export function isVerifiableCall(call: Call): boolean {
  return (
    isPublicSemanticCall(call) &&
    (call.subject === '上证指数' || call.subject === 'A股大盘') &&
    call.direction !== '中性' &&
    call.type !== '口号' &&
    call.type !== '未分类' &&
    !call.condition
  );
}

export function callPublicId(call: Call): string {
  return `claim-${hashText(`${call.bv}|${call.date}|${call.quote}`).slice(0, 16)}`;
}

/** SH close on/after a date, and whether N trading days have fully elapsed. */
export function closeAfterN(
  index: IndexBar[],
  date: string,
  n: number,
): { close: number; matured: boolean } | null {
  if (index.length === 0) return null;
  const first = index.findIndex((bar) => bar.date >= date);
  if (first < 0) return null;
  const target = first + n;
  if (target >= index.length) {
    return { close: index.at(-1)!.close, matured: false };
  }
  return { close: index[target].close, matured: true };
}

function pct(base: number, now: number): number {
  return Number((((now - base) / base) * 100).toFixed(1));
}

function directionCorrect(call: Call, change: number | null): boolean | null {
  if (!isVerifiableCall(call) || change == null) return null;
  if (call.direction === '看多') return change > 0;
  if (call.direction === '看空') return change < 0;
  return null;
}

export function verifyCall(call: Call, index: IndexBar[]): Verification {
  const base = closeAfterN(index, call.date, 0);
  const v30 = closeAfterN(index, call.date, 30);
  const v90 = closeAfterN(index, call.date, 90);
  const closeAtCall = base?.close ?? null;
  const d30 = base && v30?.matured ? pct(base.close, v30.close) : null;
  const d90 = base && v90?.matured ? pct(base.close, v90.close) : null;
  return {
    closeAtCall,
    d30,
    d90,
    matured30: v30?.matured ?? false,
    matured90: v90?.matured ?? false,
    directionCorrect30: directionCorrect(call, d30),
    directionCorrect90: directionCorrect(call, d90),
  };
}
