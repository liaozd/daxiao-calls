/** Canonical claim key generation and cross-video relation backfill (code-side, never the model). */
import type { Call } from './types';

export function canonicalKey(
  call: Pick<Call, 'subject' | 'indexLevel' | 'direction'>,
): string | null {
  if (!call.subject || call.subject === '未知' || call.subject === '其他') return null;
  if (!call.direction || call.direction === '中性') return null;
  const level = call.indexLevel != null ? String(call.indexLevel) : '-';
  return `${call.subject}|${level}|${call.direction}`;
}

const YEAR_RE = /(19|20)\d{2}/;
const LEVEL_RE = /(\d{3,5})\s*点/;

/** 把模型的改口描述（含年份/点位线索）解析为历史上最接近一条观点的 key；解析失败返回 null。 */
export function resolveSupersedes(hint: string, all: Call[], current: Call): string | null {
  const year = YEAR_RE.exec(hint)?.[0];
  const level = LEVEL_RE.exec(hint)?.[1];
  if (!year) return null;
  let best: Call | null = null;
  for (const c of all) {
    if (c === current || !c.canonicalClaimKey) continue;
    if (c.date >= current.date || !c.date.startsWith(year)) continue;
    if (level != null && c.indexLevel == null) continue;
    if (level != null && c.indexLevel !== Number(level)) continue;
    if (!best || c.date > best.date) best = c;
  }
  return best?.canonicalClaimKey ?? null;
}

/** 按日期排序回填 repetitionOf（同 key 最早日期）与 supersedes（解析后的 key）。就地修改。 */
export function backfillClaimRelations(calls: Call[]): void {
  const sorted = [...calls].sort((a, b) => a.date.localeCompare(b.date));
  const firstDate = new Map<string, string>();
  for (const c of sorted) {
    if (c.canonicalClaimKey && !firstDate.has(c.canonicalClaimKey)) {
      firstDate.set(c.canonicalClaimKey, c.date);
    }
  }
  for (const c of sorted) {
    const key = c.canonicalClaimKey ?? null;
    const first = key ? firstDate.get(key) ?? null : null;
    c.repetitionOf = first && first !== c.date ? first : null;
    c.supersedes = c.supersedesHint
      ? resolveSupersedes(c.supersedesHint, sorted, c)
      : null;
  }
}
