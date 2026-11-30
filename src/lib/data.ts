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

/** Marker set for the hero chart: point-style calls, one per day. */
export function markerEligible(c: EnrichedCall): boolean {
  return c.type === '点位' || c.type === '顶底' || /\d{3,5}点/.test(c.quote);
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
