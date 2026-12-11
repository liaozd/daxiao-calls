import { CLAIM_SCHEMA_VERSION, type Call, type IndexBar } from './types';
import {
  callPublicId,
  isPublicSemanticCall,
  isVerifiableCall,
  verifyCall,
  type Verification,
} from './verification';

export interface WindowInsight {
  matured: number;
  correct: number;
  incorrect: number;
  accuracy: number | null;
  averageReturn: number | null;
}

export interface InsightCase {
  id: string;
  date: string;
  bv: string;
  quote: string;
  type: Call['type'];
  subject: Call['subject'];
  direction: Call['direction'];
  indexLevel: number | null;
  horizon: Call['horizon'];
  condition: string | null;
  confidence: number;
  verifiable: boolean;
  d30: number | null;
  d90: number | null;
  directionCorrect30: boolean | null;
  directionCorrect90: boolean | null;
}

export interface ThemeInsight {
  name: string;
  count: number;
}

export interface YearInsight {
  year: string;
  candidateCount: number;
  semanticCount: number;
  verifiableCount: number;
  directions: Record<Call['direction'], number>;
  windows: {
    d30: WindowInsight;
    d90: WindowInsight;
  };
  themes: ThemeInsight[];
  cases: InsightCase[];
  summary: string;
}

export interface InsightsFile {
  schemaVersion: number;
  generatedAt: string;
  methodology: string;
  years: YearInsight[];
}

const METHODOLOGY =
  '仅统计李大霄本人、已通过校验且置信度≥0.6的语义观点；方向正确性只对无额外条件、可映射到上证指数的看多/看空观点计算。30/90日按交易日计，未成熟样本不计入命中率。';

function emptyWindow(): WindowInsight {
  return { matured: 0, correct: 0, incorrect: 0, accuracy: null, averageReturn: null };
}

function windowStats(rows: Array<{ call: Call; ver: Verification }>, key: 'd30' | 'd90'): WindowInsight {
  const out = emptyWindow();
  const returns: number[] = [];
  for (const { call, ver } of rows) {
    const value = ver[key];
    if (value == null) continue;
    out.matured++;
    returns.push(value);
    const correct = key === 'd30' ? ver.directionCorrect30 : ver.directionCorrect90;
    if (correct === true) out.correct++;
    if (correct === false) out.incorrect++;
  }
  if (out.matured > 0) {
    out.accuracy = Number(((out.correct / out.matured) * 100).toFixed(1));
    out.averageReturn = Number(
      (returns.reduce((sum, value) => sum + value, 0) / returns.length).toFixed(2),
    );
  }
  return out;
}

function caseFrom(call: Call, ver: Verification): InsightCase {
  return {
    id: callPublicId(call),
    date: call.date,
    bv: call.bv,
    quote: call.quote,
    type: call.type,
    subject: call.subject ?? '未知',
    direction: call.direction,
    indexLevel: call.indexLevel,
    horizon: call.horizon ?? '未声明',
    condition: call.condition ?? null,
    confidence: call.confidence,
    verifiable: isVerifiableCall(call),
    d30: isVerifiableCall(call) ? ver.d30 : null,
    d90: isVerifiableCall(call) ? ver.d90 : null,
    directionCorrect30: ver.directionCorrect30,
    directionCorrect90: ver.directionCorrect90,
  };
}

function caseScore(call: Call, ver: Verification): number {
  const specificity = call.indexLevel != null ? 30 : call.type === '顶底' ? 20 : 10;
  const verifiable = isVerifiableCall(call);
  const maturity = verifiable ? (ver.d90 != null ? 6 : ver.d30 != null ? 3 : 0) : 0;
  const magnitude = verifiable ? Math.max(Math.abs(ver.d30 ?? 0), Math.abs(ver.d90 ?? 0)) : 0;
  return specificity + call.confidence * 10 + maturity + Math.min(magnitude, 30);
}

function selectCases(rows: Array<{ call: Call; ver: Verification }>, limit = 8): InsightCase[] {
  const sorted = [...rows].sort((a, b) => {
    const scoreDiff = caseScore(b.call, b.ver) - caseScore(a.call, a.ver);
    return scoreDiff || b.call.date.localeCompare(a.call.date) || a.call.bv.localeCompare(b.call.bv);
  });
  const picked: Array<{ call: Call; ver: Verification }> = [];
  const perVideo = new Map<string, number>();
  const perTheme = new Map<string, number>();
  for (const row of sorted) {
    const theme = row.call.canonicalClaimKey ?? `${row.call.subject ?? '未知'}-${row.call.type}`;
    const videoCount = perVideo.get(row.call.bv) ?? 0;
    const themeCount = perTheme.get(theme) ?? 0;
    if (videoCount >= 2 || themeCount >= 3) continue;
    picked.push(row);
    perVideo.set(row.call.bv, videoCount + 1);
    perTheme.set(theme, themeCount + 1);
    if (picked.length >= limit) break;
  }
  return picked.map(({ call, ver }) => caseFrom(call, ver));
}

function deterministicSummary(year: YearInsight): string {
  if (year.semanticCount === 0) {
    // 面向访客的一句话（unify-django-app 的有意差异：不放维护者操作指引）
    return `本年暂无已确认的语义观点（当前 ${year.candidateCount} 条待复核条目）；观点数据生成后，这里会呈现可验证的年度复盘。`;
  }
  const d30 = year.windows.d30;
  const d90 = year.windows.d90;
  const accuracy = (stats: WindowInsight) =>
    stats.matured > 0 ? `${stats.correct}/${stats.matured}（${stats.accuracy}%）` : '暂无成熟样本';
  return `本年确认 ${year.semanticCount} 条本人语义观点，其中 ${year.verifiableCount} 条可映射到上证指数验证。30 个交易日方向判断 ${accuracy(d30)}；90 个交易日方向判断 ${accuracy(d90)}。未成熟、条件性和其他标的观点不纳入方向命中率。`;
}

export function buildInsights(
  calls: Call[],
  index: IndexBar[],
  generatedAt = new Date().toISOString(),
): InsightsFile {
  const byYear = new Map<string, Call[]>();
  for (const call of calls) {
    const year = call.date.slice(0, 4);
    const list = byYear.get(year) ?? [];
    list.push(call);
    byYear.set(year, list);
  }

  const years = [...byYear.keys()].sort().map((year): YearInsight => {
    const yearCalls = byYear.get(year)!;
    const semantic = yearCalls.filter(isPublicSemanticCall);
    const rows = semantic
      .map((call) => ({ call, ver: verifyCall(call, index) }))
      .filter(({ call, ver }) => ver.closeAtCall != null && isVerifiableCall(call));
    const directions: Record<Call['direction'], number> = { 看多: 0, 看空: 0, 中性: 0 };
    const themes = new Map<string, number>();
    for (const call of semantic) {
      directions[call.direction]++;
      const theme = call.canonicalClaimKey ?? `${call.subject ?? '未知'}·${call.type}`;
      themes.set(theme, (themes.get(theme) ?? 0) + 1);
    }
    const insight: YearInsight = {
      year,
      candidateCount: yearCalls.length,
      semanticCount: semantic.length,
      verifiableCount: rows.length,
      directions,
      windows: { d30: windowStats(rows, 'd30'), d90: windowStats(rows, 'd90') },
      themes: [...themes.entries()]
        .map(([name, count]) => ({ name, count }))
        // 并列排序用码点而不是 localeCompare：ICU 排序随宿主区域设置变化，
        // 不是可移植的稳定口径（unify-django-app D4 的有意差异）
        .sort((a, b) => b.count - a.count || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
        .slice(0, 12),
      cases: selectCases(semantic.map((call) => ({ call, ver: verifyCall(call, index) }))),
      summary: '',
    };
    insight.summary = deterministicSummary(insight);
    return insight;
  });

  return {
    schemaVersion: CLAIM_SCHEMA_VERSION,
    generatedAt,
    methodology: METHODOLOGY,
    years,
  };
}
