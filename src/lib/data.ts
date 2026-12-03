/** Build-time data loading and enrichment for the site. */
import fs from 'node:fs';
import path from 'node:path';
import type { Call, CallsFile, IndexBar, MetaFile } from '../../scripts/types';
import type { InsightsFile } from '../../scripts/insights';
import {
  callPublicId,
  isPublicSemanticCall,
  verifyCall,
  type Verification,
} from '../../scripts/verification';
import { POINT_LEVEL_MAX, POINT_LEVEL_MIN, verifyPointLevel } from '../../scripts/point-claims';
import { displayDirection, heuristicAttitude } from '../../scripts/heuristic';
import { aggregateFamousTerms, type FamousTermStat } from '../../scripts/famous-terms';

export type { Verification } from '../../scripts/verification';

export interface EnrichedCall extends Call {
  id: string;
  ver: Verification;
}

const DATA_DIR = process.env.SITE_DATA_DIR
  ? path.resolve(process.env.SITE_DATA_DIR)
  : path.resolve('data');

function readJson<T>(file: string, fallback: T): T {
  const p = path.resolve(DATA_DIR, file);
  if (fs.existsSync(p)) {
    return JSON.parse(fs.readFileSync(p, 'utf8'));
  }
  return fallback;
}

const CALLS_DATA = readJson<CallsFile>('calls.json', {
  generatedAt: '',
  videoCount: 0,
  calls: [],
});
const RAW_CALLS = CALLS_DATA.calls;
const INDEX: IndexBar[] = readJson<IndexBar[]>('index.json', []);
const META = readJson<MetaFile>('meta.json', {
  generatedAt: '',
  coverage: '',
  llmUsed: false,
  indexUpdatedAt: null,
});
const INSIGHTS = readJson<InsightsFile>('insights.json', {
  schemaVersion: 2,
  generatedAt: '',
  methodology: '',
  years: [],
});
const CHART_START_DATE = '2019-01-01';

export const CALLS: EnrichedCall[] = [];
export const CALLS_FILE = CALLS_DATA;
export const INDEX_BARS: IndexBar[] = INDEX;
export const META_DATA: MetaFile = META;
export const INSIGHTS_DATA = INSIGHTS;

/** Enrich every call with index verification fields. */
function enrich(): EnrichedCall[] {
  const out: EnrichedCall[] = [];
  for (const c of RAW_CALLS) {
    out.push({
      ...c,
      id: callPublicId(c),
      ver: verifyCall(c, INDEX),
    });
  }
  return out;
}

CALLS.push(...enrich());

/** 已确认预测图层准入：结构化点位/顶底类型。 */
export function markerEligible(c: EnrichedCall): boolean {
  return c.type === '点位' || c.type === '顶底';
}

/** Chart payload handed to the ECharts island (build-time computed). */
export function chartPayload() {
  const seen = new Set<string>();
  const markers: Array<{
    id: string;
    date: string;
    close: number;
    direction: string;
    bv: string;
    videoTitle: string;
    quote: string;
    closeAtCall: number | null;
    d30: number | null;
    d90: number | null;
    directionCorrect30: boolean | null;
    directionCorrect90: boolean | null;
  }> = [];
  for (const c of CALLS) {
    if (c.date < CHART_START_DATE || !isPublicSemanticCall(c)) continue;
    if (!markerEligible(c) || seen.has(c.date) || c.ver.closeAtCall == null) continue;
    const y = c.ver.closeAtCall;
    seen.add(c.date);
    markers.push({
      id: c.id,
      date: c.date,
      close: y,
      direction: c.direction,
      bv: c.bv,
      videoTitle: c.videoTitle || '未命名视频',
      quote: c.quote,
      closeAtCall: c.ver.closeAtCall,
      d30: c.ver.d30,
      d90: c.ver.d90,
      directionCorrect30: c.ver.directionCorrect30,
      directionCorrect90: c.ver.directionCorrect90,
    });
  }
  return {
    bars: INDEX_BARS.filter((bar) => bar.date >= CHART_START_DATE),
    markers,
  };
}

export function chartSummary() {
  const bars = INDEX_BARS.filter((bar) => bar.date >= CHART_START_DATE);
  const first = bars.at(0);
  const last = bars.at(-1);
  const { markers } = chartPayload();
  return {
    firstDate: first?.date ?? '',
    lastDate: last?.date ?? '',
    latestClose: last?.close ?? null,
    changePct: first && last ? Number((((last.close - first.close) / first.close) * 100).toFixed(1)) : null,
    bullish: markers.filter((marker) => marker.direction === '看多').length,
    bearish: markers.filter((marker) => marker.direction === '看空').length,
  };
}

export interface PointMarker {
  id: string;
  date: string;
  level: number;
  quote: string;
  corrected: string | null;
  claimStatus: string;
  bv: string;
  videoTitle: string;
  side: 'up' | 'down' | null;
  closeAtCall: number | null;
  touched30: boolean | null;
  touched90: boolean | null;
  touched365: boolean | null;
  touchDate: string | null;
  touchTradingDays: number | null;
  hd: string;
  hs: 'confirmed' | 'heuristic';
}

/** LLM 点位宣称层：结构化 level+side，回顾性提及不入层。 */
export function pointLayer(): PointMarker[] {
  const seen = new Set<string>();
  const out: PointMarker[] = [];
  for (const c of CALLS) {
    if (c.date < CHART_START_DATE) continue;
    if (c.isRecap) continue;
    const level = c.indexLevel;
    if (level == null || level < POINT_LEVEL_MIN || level > POINT_LEVEL_MAX) continue;
    const key = `${c.date}|${level}`;
    if (seen.has(key)) continue;
    const ver = verifyPointLevel(c.date, level, INDEX_BARS, c.side ?? null);
    if (ver.closeAtCall == null) continue;
    seen.add(key);
    const disp = displayDirection(c, heuristicAttitude(c.quote).direction);
    out.push({
      id: c.id,
      date: c.date,
      quote: c.quote,
      corrected: c.corrected ?? null,
      claimStatus: c.claimStatus ?? 'needs_review',
      bv: c.bv,
      videoTitle: c.videoTitle || '未命名视频',
      level: ver.level,
      side: ver.side,
      closeAtCall: ver.closeAtCall,
      touched30: ver.touched30,
      touched90: ver.touched90,
      touched365: ver.touched365,
      touchDate: ver.touchDate,
      touchTradingDays: ver.touchTradingDays,
      hd: disp.direction,
      hs: disp.source,
    });
  }
  return out;
}

export interface MonthSentiment {
  month: string;
  bull: number;
  bear: number;
  neutral: number;
  total: number;
}

/** 月度启发式态度堆叠统计（展示口径，非正式统计）。 */
export function sentimentMonthly(): MonthSentiment[] {
  const map = new Map<string, MonthSentiment>();
  for (const c of CALLS) {
    const month = c.date.slice(0, 7);
    const row = map.get(month) ?? { month, bull: 0, bear: 0, neutral: 0, total: 0 };
    const { direction } = displayDirection(c, heuristicAttitude(c.quote).direction);
    if (direction === '看多') row.bull += 1;
    else if (direction === '看空') row.bear += 1;
    else row.neutral += 1;
    row.total += 1;
    map.set(month, row);
  }
  return [...map.values()].sort((a, b) => a.month.localeCompare(b.month));
}

/** 按月去重视频数。 */
export function cadenceMonthly(): Array<{ month: string; videos: number }> {
  const seenBv = new Set<string>();
  const counts = new Map<string, number>();
  for (const c of CALLS) {
    if (seenBv.has(c.bv)) continue;
    seenBv.add(c.bv);
    const month = c.date.slice(0, 7);
    counts.set(month, (counts.get(month) ?? 0) + 1);
  }
  return [...counts.entries()]
    .map(([month, videos]) => ({ month, videos }))
    .sort((a, b) => a.month.localeCompare(b.month));
}

export interface ScatterPoint {
  date: string;
  close: number;
  ret90: number;
  direction: string;
  source: 'confirmed' | 'heuristic';
  quote: string;
  bv: string;
  videoTitle: string;
}

/** 态度与后续走势：预测日收盘 vs 其后 90 个交易日收益。 */
export function scatterPayload(): ScatterPoint[] {
  const out: ScatterPoint[] = [];
  for (const c of CALLS) {
    if (c.ver.closeAtCall == null || c.ver.d90 == null) continue;
    const disp = displayDirection(c, heuristicAttitude(c.quote).direction);
    out.push({
      date: c.date,
      close: c.ver.closeAtCall,
      ret90: c.ver.d90,
      direction: disp.direction,
      source: disp.source,
      quote: c.quote,
      bv: c.bv,
      videoTitle: c.videoTitle || '未命名视频',
    });
  }
  return out;
}

export function famousTermStats(): FamousTermStat[] {
  return aggregateFamousTerms(CALLS);
}

export interface ChangelogEntry {
  date: string;
  videos: number;
  calls: number;
  confirmed: number;
  indexUpdatedAt: string | null;
  note?: string;
}

export const CHANGELOG: ChangelogEntry[] = readJson<ChangelogEntry[]>('changelog.json', []);

export interface YearHeuristicStats {
  months: Array<{ month: string; samples: number; correct: number; rate: number | null }>;
  samples: number;
  correct: number;
  rate: number | null;
}

/** 年度启发式命中率（仅启发式样本；确认样本走正式统计）。 */
export function heuristicYearStats(year: string): YearHeuristicStats {
  const months = new Map<string, { samples: number; correct: number }>();
  let samples = 0;
  let correct = 0;
  for (const c of CALLS) {
    if (!c.date.startsWith(year)) continue;
    const disp = displayDirection(c, heuristicAttitude(c.quote).direction);
    if (disp.source !== 'heuristic' || disp.direction === '中性') continue;
    if (c.ver.d90 == null) continue;
    const ok = (disp.direction === '看多' && c.ver.d90 > 0) || (disp.direction === '看空' && c.ver.d90 < 0);
    const row = months.get(c.date.slice(0, 7)) ?? { samples: 0, correct: 0 };
    row.samples += 1;
    if (ok) row.correct += 1;
    months.set(c.date.slice(0, 7), row);
    samples += 1;
    if (ok) correct += 1;
  }
  const list = [...months.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([month, row]) => ({
      month,
      samples: row.samples,
      correct: row.correct,
      rate: row.samples ? Number(((row.correct / row.samples) * 100).toFixed(0)) : null,
    }));
  return {
    months: list,
    samples,
    correct,
    rate: samples ? Number(((correct / samples) * 100).toFixed(1)) : null,
  };
}
