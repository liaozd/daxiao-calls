/** Gold-set evaluation: claim-level P/R and field confusion for LLM extraction. */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { alignQuote, normalizeTranscript } from './claim-validation';
import { loadAllVideos } from './gold-sample';
import {
  EXTRACTION_PROMPT_VERSION,
  type Call,
} from './types';

export interface GoldClaim {
  quote: string;
  subject?: string;
  direction?: string;
  indexLevel?: number | null;
  isRecap?: boolean;
  condition?: string | null;
  note?: string;
}

export interface GoldAnnotation {
  bv: string;
  date: string;
  title: string;
  annotated: boolean;
  claims: GoldClaim[];
}

export interface FieldStats {
  compared: number;
  correct: number;
  accuracy: number | null;
  matrix?: Record<string, number>;
}

export interface EvalReport {
  generatedAt: string;
  promptVersion: string;
  videos: number;
  goldClaims: number;
  predictedClaims: number;
  matched: number;
  precision: number | null;
  recall: number | null;
  annotationErrors: Array<{ bv: string; quote: string; reason: string }>;
  fields: {
    direction: FieldStats;
    subject: FieldStats;
    indexLevel: FieldStats;
    isRecap: FieldStats;
  };
  misses: Array<{ bv: string; quote: string }>;
  hallucinations: Array<{ bv: string; quote: string }>;
}

/** Overlap of two spans as a fraction of the shorter span. */
export function overlapRatio(aStart: number, aEnd: number, bStart: number, bEnd: number): number {
  const inter = Math.min(aEnd, bEnd) - Math.max(aStart, bStart);
  const shorter = Math.min(aEnd - aStart, bEnd - bStart);
  if (shorter <= 0) return 0;
  return inter > 0 ? inter / shorter : 0;
}

function fieldStats(pairs: Array<{ gold: string | number | boolean | null; pred: string | number | boolean | null }>): FieldStats {
  const matrix: Record<string, number> = {};
  let correct = 0;
  for (const { gold, pred } of pairs) {
    const key = `${String(gold ?? 'null')}→${String(pred ?? 'null')}`;
    matrix[key] = (matrix[key] ?? 0) + 1;
    if (gold === pred) correct += 1;
  }
  return {
    compared: pairs.length,
    correct,
    accuracy: pairs.length ? Number(((correct / pairs.length) * 100).toFixed(1)) : null,
    matrix,
  };
}

export function evaluate(
  annotations: GoldAnnotation[],
  predictedByBv: Map<string, Call[]>,
  transcriptsByBv: Map<string, string>,
  generatedAt = new Date().toISOString(),
): EvalReport {
  let goldClaims = 0;
  let predictedClaims = 0;
  let matched = 0;
  const annotationErrors: EvalReport['annotationErrors'] = [];
  const misses: EvalReport['misses'] = [];
  const hallucinations: EvalReport['hallucinations'] = [];
  const dirPairs: Array<{ gold: string | null; pred: string | null }> = [];
  const subPairs: Array<{ gold: string | null; pred: string | null }> = [];
  const lvlPairs: Array<{ gold: number | null; pred: number | null }> = [];
  const recapPairs: Array<{ gold: boolean | null; pred: boolean | null }> = [];

  for (const ann of annotations) {
    const rawText = transcriptsByBv.get(ann.bv);
    if (rawText == null) {
      for (const c of ann.claims) {
        annotationErrors.push({ bv: ann.bv, quote: c.quote, reason: '转录缺失' });
      }
      continue;
    }
    const text = normalizeTranscript(rawText);
    const goldSpans = ann.claims
      .map((claim) => ({ claim, span: alignQuote(text, claim.quote) }))
      .filter((g) => g.span != null);
    for (const g of ann.claims) {
      if (!goldSpans.some((x) => x.claim === g)) {
        annotationErrors.push({ bv: ann.bv, quote: g.quote, reason: '金标引用无法对齐到转录' });
      }
    }
    goldClaims += ann.claims.length;
    const preds = predictedByBv.get(ann.bv) ?? [];
    predictedClaims += preds.length;
    const predSpans = preds.map((call) => ({
      call,
      start: call.quoteStart ?? text.indexOf(call.quote),
      end: (call.quoteStart ?? 0) + call.quote.length,
    }));

    const candidatePairs: Array<{ gi: number; pi: number; ratio: number }> = [];
    goldSpans.forEach((g, gi) => {
      predSpans.forEach((p, pi) => {
        const ratio = overlapRatio(g.span!.start, g.span!.end, p.start, p.end);
        if (ratio >= 0.5) candidatePairs.push({ gi, pi, ratio });
      });
    });
    candidatePairs.sort((a, b) => b.ratio - a.ratio);
    const goldTaken = new Set<number>();
    const predTaken = new Set<number>();
    for (const pair of candidatePairs) {
      if (goldTaken.has(pair.gi) || predTaken.has(pair.pi)) continue;
      goldTaken.add(pair.gi);
      predTaken.add(pair.pi);
      matched += 1;
      const gold = goldSpans[pair.gi].claim;
      const pred = predSpans[pair.pi].call;
      dirPairs.push({ gold: gold.direction ?? null, pred: pred.direction });
      subPairs.push({ gold: gold.subject ?? null, pred: pred.subject ?? null });
      lvlPairs.push({ gold: gold.indexLevel ?? null, pred: pred.indexLevel });
      recapPairs.push({ gold: gold.isRecap ?? false, pred: pred.isRecap ?? false });
    }
    goldSpans.forEach((g, gi) => {
      if (!goldTaken.has(gi)) misses.push({ bv: ann.bv, quote: g.claim.quote });
    });
    predSpans.forEach((p, pi) => {
      if (!predTaken.has(pi)) hallucinations.push({ bv: ann.bv, quote: p.call.quote });
    });
  }

  const pct = (part: number, total: number) =>
    total ? Number(((part / total) * 100).toFixed(1)) : null;

  return {
    generatedAt,
    promptVersion: EXTRACTION_PROMPT_VERSION,
    videos: annotations.length,
    goldClaims,
    predictedClaims,
    matched,
    precision: pct(matched, predictedClaims),
    recall: pct(matched, goldClaims),
    annotationErrors,
    fields: {
      direction: fieldStats(dirPairs),
      subject: fieldStats(subPairs),
      indexLevel: fieldStats(lvlPairs),
      isRecap: fieldStats(recapPairs),
    },
    misses,
    hallucinations,
  };
}

export function loadGoldAnnotations(goldDir: string): GoldAnnotation[] {
  const dir = path.join(goldDir, 'templates');
  if (!fs.existsSync(dir)) return [];
  return fs
    .readdirSync(dir)
    .filter((f) => f.endsWith('.json'))
    .map((f) => JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')) as GoldAnnotation)
    .filter((a) => a.annotated === true);
}

// CLI entry: `tsx scripts/eval-gold.ts`
if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const goldDir = path.resolve(process.env.GOLD_DIR || path.join('data', 'gold'));
  const dataDir = path.resolve('data');
  const annotations = loadGoldAnnotations(goldDir);
  if (annotations.length === 0) {
    console.error(
      `[eval] 阻断：金标标注未完成（data/gold/templates 中没有 annotated:true 的文件）。\n` +
        '       先运行 npm run gold 生成清单，人工标注后再评测；全量重抽以金标评测为门槛。',
    );
    process.exit(1);
  }
  const callsFile = JSON.parse(fs.readFileSync(path.join(dataDir, 'calls.json'), 'utf8')) as {
    calls: Call[];
  };
  const predictedByBv = new Map<string, Call[]>();
  for (const call of callsFile.calls) {
    predictedByBv.set(call.bv, [...(predictedByBv.get(call.bv) ?? []), call]);
  }
  const transcriptsByBv = new Map(
    loadAllVideos(path.resolve(process.env.TRANSCRIPTS_DIR || path.join('data', 'transcripts'))).map(
      (v) => [v.bv, v.text],
    ),
  );
  const report = evaluate(annotations, predictedByBv, transcriptsByBv);
  fs.writeFileSync(path.join(dataDir, 'eval-report.json'), JSON.stringify(report, null, 2));
  console.log(
    `[eval] videos=${report.videos} gold=${report.goldClaims} pred=${report.predictedClaims} matched=${report.matched} precision=${report.precision ?? 0}% recall=${report.recall ?? 0}%`,
  );
  for (const [name, stats] of Object.entries(report.fields)) {
    console.log(`[eval] ${name}: ${stats.correct}/${stats.compared}${stats.accuracy != null ? ` (${stats.accuracy}%)` : ''}`);
  }
  if (report.annotationErrors.length) {
    console.warn(`[eval] 金标对齐失败 ${report.annotationErrors.length} 条，请检查标注引用是否逐字来自转录。`);
  }
  console.log(`[eval] 报告已写入 data/eval-report.json（漏抽 ${report.misses.length}，疑似幻觉 ${report.hallucinations.length}）`);
}
