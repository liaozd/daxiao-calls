/**
 * TS 黄金样本生成器（unify-django-app task 1.2）。
 *
 * 用现有 TS 纯函数在合成数据集（dataset/）上产出参考输出，落盘
 * backend/tests/fixtures/parity/expected/。Python 移植必须与之逐项相等。
 * 删除 scripts/ 后本文件随之删除，样本不可再生成（见 parity/README.md）。
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chunkTranscript } from '../llm-extract';
import { extractionFingerprint, isCacheUsable } from '../extraction-cache';
import { alignQuote, normalizeTranscript, validateLlmClaims } from '../claim-validation';
import { backfillClaimRelations } from '../claim-key';
import { isPublicSemanticCall, verifyCall, type IndexBar } from '../verification';
import { verifyPointLevel } from '../point-claims';
import { displayDirection, heuristicAttitude } from '../heuristic';
import { aggregateFamousTerms } from '../famous-terms';
import { buildInsights } from '../insights';
import { loadAllVideos, selectGoldVideos, writeGoldSet } from '../gold-sample';
import { evaluate, loadGoldAnnotations, type GoldAnnotation } from '../eval-gold';
import {
  CLAIM_SCHEMA_VERSION,
  EXTRACTION_PROMPT_VERSION,
  type Call,
  type CallsFile,
} from '../types';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PARITY = path.resolve(HERE, '../../backend/tests/fixtures/parity');
const DATASET = path.join(PARITY, 'dataset');
const EXPECTED = path.join(PARITY, 'expected');

const FIXED_NOW = '2026-12-11T00:00:00.000Z';
const PARITY_MODEL = 'parity-model';

function write(name: string, data: unknown): void {
  fs.writeFileSync(path.join(EXPECTED, name), JSON.stringify(data, null, 1));
}

function readCalls(): CallsFile {
  return JSON.parse(fs.readFileSync(path.join(DATASET, 'calls.json'), 'utf8')) as CallsFile;
}

// data.ts 在模块加载时读取 SITE_DATA_DIR，必须在 import 之前设置
process.env.SITE_DATA_DIR = DATASET;

async function main(): Promise<void> {
  fs.mkdirSync(EXPECTED, { recursive: true });
  const callsFile = readCalls();
  const calls = callsFile.calls;
  const index = JSON.parse(fs.readFileSync(path.join(DATASET, 'index.json'), 'utf8')) as IndexBar[];
  const transcriptsDir = path.join(DATASET, 'transcripts');

  // ---------- 1. 切块与指纹
  const hugeVideo = loadAllVideos(transcriptsDir).find((v) => v.bv === 'BV1huge00008')!;
  const hugeText = normalizeTranscript(hugeVideo.text);
  if (hugeText.length <= 8000) throw new Error('超长转录没有超过切块阈值，数据集需修正');
  const chunks = chunkTranscript(hugeText);
  if (chunks.length < 2) throw new Error('超长转录未被切成多块');
  write('chunking.json', {
    limit: 8000,
    overlap: 200,
    textLength: hugeText.length,
    huge: chunks.map((c) => ({ offset: c.offset, length: c.text.length, head: c.text.slice(0, 12), tail: c.text.slice(-12) })),
    short: chunkTranscript('短文本不需要切块'),
  });

  const fingerprint = extractionFingerprint(hugeText, PARITY_MODEL);
  write('fingerprint.json', {
    huge: fingerprint,
    cacheUsable: {
      sameFingerprintLlm: isCacheUsable({ fingerprint: fingerprint.fingerprint, llm: true }, fingerprint),
      sameFingerprintNoLlm: isCacheUsable({ fingerprint: fingerprint.fingerprint, llm: false }, fingerprint),
      staleFingerprint: isCacheUsable({ fingerprint: 'stale', llm: true }, fingerprint),
      missingEntry: isCacheUsable(undefined, fingerprint),
      promptChanged: {
        current: extractionFingerprint(hugeText, PARITY_MODEL).fingerprint,
        afterPromptChange: null, // 版本常量是模块级：Prompt 变化的指纹差异由 Python 用例以常量对拼出
      },
      constants: {
        schemaVersion: CLAIM_SCHEMA_VERSION,
        promptVersion: EXTRACTION_PROMPT_VERSION,
      },
    },
  });

  // ---------- 2. 引用对齐（输入一并落盘，Python 侧重放同一输入）
  const alignmentBase = normalizeTranscript('他一直讲加投才是长期主义，架投这个词我讲过很多次。底部到了。');
  const alignmentCases: Record<string, { text: string; quote: string }> = {
    exact: { text: '阿尔法贝塔伽马，德尔塔 эпсилон。', quote: '德尔塔' },
    asrTypo: { text: alignmentBase, quote: '他一直讲价投才是长期主义' },
    crossSentence: { text: alignmentBase, quote: '底部到了' },
    beyondDistance: { text: ' totally unrelated text ', quote: '完全无关的引用内容' },
    empty: { text: 'some text', quote: '' },
    notFound: { text: alignmentBase, quote: '不存在的句子内容啊' },
    unicodeOffsets: { text: '表情😀之后是点位3000点。', quote: '点位3000点' },
  };
  write(
    'alignment.json',
    Object.fromEntries(
      Object.entries(alignmentCases).map(([name, c]) => [name, { ...c, result: alignQuote(c.text, c.quote) }]),
    ),
  );

  // ---------- 3. 模型输出校验（覆盖全部拒绝与降级分支）
  const v3video = loadAllVideos(transcriptsDir).find((v) => v.bv === 'BV1par000003')!;
  const v3text = normalizeTranscript(v3video.text);
  const v1video = loadAllVideos(transcriptsDir).find((v) => v.bv === 'BV1par000001')!;
  const v1text = normalizeTranscript(v1video.text);
  const rawCases: Array<{ name: string; text: string; items: unknown[] }> = [
    {
      name: 'validConfirmed',
      text: v1text,
      items: [
        {
          quote: '2440点就是历史大底，我认为机会很大。', corrected: null, type: '点位', indexLevel: 2440, side: '向上',
          direction: '看多', confidence: 0.92, reason: '明确点位与方向', speaker: '李大霄', claimStatus: 'confirmed',
          subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null,
        },
      ],
    },
    {
      name: 'asrTypoCorrected',
      text: v1text,
      items: [
        {
          quote: '244O点就是历史大底，我认为机会很大。', corrected: '2440点就是历史大底，我认为机会很大。', type: '点位',
          indexLevel: 2440, side: 'up', direction: '看多', confidence: 0.9, reason: 'O 误写为字母', speaker: '李大霄',
          claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null,
        },
      ],
    },
    {
      name: 'unknownSpeakerDemoted',
      text: v3text,
      items: [
        {
          quote: '很多朋友问我怎么看后市，我说不清楚，大家自己判断。', corrected: null, type: '未分类', indexLevel: null, side: null,
          direction: '中性', confidence: 0.95, reason: '归属不明', speaker: '主持人', claimStatus: 'confirmed',
          subject: '未知', horizon: '未声明', condition: null, certainty: '低', isRecap: false, supersedes: null,
        },
      ],
    },
    {
      name: 'lowConfidenceDemoted',
      text: v1text,
      items: [
        {
          quote: '2440点就是历史大底，我认为机会很大。', corrected: null, type: '点位', indexLevel: 2440, side: 'up',
          direction: '看多', confidence: 0.4, reason: '含糊', speaker: '李大霄', claimStatus: 'confirmed',
          subject: '上证指数', horizon: '长期', condition: null, certainty: '低', isRecap: false, supersedes: null,
        },
      ],
    },
    {
      name: 'rejectMissingQuote',
      text: v1text,
      items: [{ corrected: null, type: '点位', direction: '看多', confidence: 0.9, speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null }],
    },
    {
      name: 'rejectLongQuote',
      text: v1text,
      items: [
        {
          quote: '超'.repeat(121), corrected: null, type: '点位', indexLevel: null, side: null, direction: '看多', confidence: 0.9,
          reason: '', speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null,
          certainty: '高', isRecap: false, supersedes: null,
        },
      ],
    },
    {
      name: 'rejectUnalignable',
      text: v1text,
      items: [
        {
          quote: '这句话在转录里完全不存在 therefore 无从对齐', corrected: null, type: '点位', indexLevel: null, side: null,
          direction: '看多', confidence: 0.9, reason: '', speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数',
          horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null,
        },
      ],
    },
    {
      name: 'rejectInvalidEnums',
      text: v1text,
      items: [
        { quote: '2440点就是历史大底，我认为机会很大。', type: '玄学', direction: '看多', confidence: 0.9, speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null },
        { quote: '2440点就是历史大底，我认为机会很大。', type: '点位', direction: '暴涨', confidence: 0.9, speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null },
        { quote: '2440点就是历史大底，我认为机会很大。', type: '点位', direction: '看多', confidence: 1.5, speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null },
        { quote: '2440点就是历史大底，我认为机会很大。', type: '点位', direction: '看多', confidence: 0.9, speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: '超'.repeat(81) },
        { quote: '2440点就是历史大底，我认为机会很大。', type: '点位', direction: '看多', confidence: 0.9, speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', supersedes: null },
      ],
    },
    {
      name: 'indexLevelBounds',
      text: v1text,
      items: [
        { quote: '2440点就是历史大底，我认为机会很大。', corrected: null, type: '点位', indexLevel: 0, side: null, direction: '看多', confidence: 0.9, reason: '', speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null },
        { quote: '2440点就是历史大底，我认为机会很大。', corrected: null, type: '点位', indexLevel: 100001, side: null, direction: '看多', confidence: 0.9, reason: '', speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数', horizon: '长期', condition: null, certainty: '高', isRecap: false, supersedes: null },
      ],
    },
    {
      name: 'recapFlagged',
      text: v1text,
      items: [
        {
          quote: '2440点就是历史大底，我认为机会很大。', corrected: null, type: '点位', indexLevel: 2440, side: 'up',
          direction: '看多', confidence: 0.9, reason: '', speaker: '李大霄', claimStatus: 'confirmed', subject: '上证指数',
          horizon: '长期', condition: null, certainty: '高', isRecap: true, supersedes: null,
        },
      ],
    },
  ];
  write('validation.json', {
    fixedNow: FIXED_NOW,
    model: PARITY_MODEL,
    promptVersion: EXTRACTION_PROMPT_VERSION,
    schemaVersion: CLAIM_SCHEMA_VERSION,
    cases: rawCases.map(({ name, text, items }) => ({
      name,
      result: validateLlmClaims(items, { bv: 'BV1parity', date: '2024-06-03', title: 't', duration: '', subtitle: '', sourceFile: 'x.md', text: 'unused' }, text, PARITY_MODEL, FIXED_NOW),
    })),
  });
  // 原始输入一并落盘：Python 侧用同一输入重放（video 与 text 原样保存）
  write(
    'validation_inputs.json',
    rawCases.map(({ name, text, items }) => ({
      name,
      video: { bv: 'BV1parity', date: '2024-06-03', title: 't', duration: '', subtitle: '', sourceFile: 'x.md' },
      text,
      items,
    })),
  );

  // ---------- 4. 关系回填
  const withRelations = JSON.parse(JSON.stringify(calls)) as Call[];
  backfillClaimRelations(withRelations);
  write('claim_relations.json', {
    before: calls.map((c) => ({ bv: c.bv, quoteStart: c.quoteStart, repetitionOf: c.repetitionOf, supersedes: c.supersedes, supersedesHint: c.supersedesHint })),
    after: withRelations.map((c) => ({ bv: c.bv, quoteStart: c.quoteStart, repetitionOf: c.repetitionOf, supersedes: c.supersedes })),
  });

  // ---------- 5. 行情验证（含平局锚点）
  const verification = calls.map((call) => ({
    bv: call.bv,
    quoteStart: call.quoteStart,
    date: call.date,
    ver: verifyCall(call, index),
    public: isPublicSemanticCall(call),
  }));
  const anchor = verification.find((row) => row.bv === 'BV1par000004' && row.date === '2024-06-03');
  if (!anchor || anchor.ver.d30 !== 0.3 || anchor.ver.d90 !== 1.3) {
    throw new Error(`舍入平局锚点未产生 toFixed 平局值：${JSON.stringify(anchor?.ver)}`);
  }
  write('verification.json', verification);

  // ---------- 6. 点位触及
  const touchCases: Array<{ name: string; date: string; level: number; side: 'up' | 'down' | null }> = [
    { name: 'anchorTie', date: '2024-06-03', level: 4000, side: 'up' },
    { name: 'nonTradingDay', date: '2024-06-15', level: 2800, side: 'up' },
    { name: 'levelEqualsCloseNoSide', date: '2024-06-03', level: 4000, side: null },
    { name: 'immature365', date: '2026-11-20', level: 3700, side: 'up' },
    { name: 'downBreak', date: '2024-06-03', level: 3800, side: 'down' },
    { name: 'beforeData', date: '2018-01-01', level: 2500, side: 'up' },
    { name: 'neverTouched', date: '2024-06-03', level: 990, side: 'down' },
  ];
  write('touch.json', touchCases.map((c) => ({ ...c, result: verifyPointLevel(c.date, c.level, index, c.side) })));

  // ---------- 7. 点位层（data.ts 的 pointLayer：回顾/越界不入层）
  const data = await import('../../src/lib/data');
  write('point_layer.json', data.pointLayer());

  // ---------- 8. 启发式与展示方向
  write('heuristic.json', {
    quotes: [...new Set(calls.map((c) => c.quote))].map((quote) => ({ quote, att: heuristicAttitude(quote) })),
    display: calls.map((c) => ({ bv: c.bv, quoteStart: c.quoteStart, disp: displayDirection(c, heuristicAttitude(c.quote).direction) })),
  });

  // ---------- 9. 名场面
  write('famous_terms.json', aggregateFamousTerms(calls));

  // ---------- 10. 年度统计
  write('insights.json', buildInsights(calls, index, FIXED_NOW));

  // ---------- 11. 页面载荷（src/lib/data.ts 的派生函数）
  write('page_payload.json', {
    chartPayload: data.chartPayload(),
    chartSummary: data.chartSummary(),
    sentimentMonthly: data.sentimentMonthly(),
    cadenceMonthly: data.cadenceMonthly(),
    scatterPayload: data.scatterPayload(),
    famousTermStats: data.famousTermStats(),
    markerEligiblePublic: calls.map((c) => data.markerEligible({ ...c, id: '', ver: verifyCall(c, index) })),
    heuristicYearStats: Object.fromEntries(
      [...new Set(calls.map((c) => c.date.slice(0, 4)))]
        .sort()
        .map((year) => [year, data.heuristicYearStats(year)]),
    ),
  });

  // ---------- 12. 金标抽样与评测
  const videos = loadAllVideos(transcriptsDir);
  const selected = selectGoldVideos(videos, 6);
  const goldDir = path.join(DATASET, 'gold');
  writeGoldSet(goldDir, selected, videos);
  write('gold_selection.json', { target: 6, selected, hasAnnotatedBefore: false });

  // 写入两份「人工标注完成」的模板（内容固定，代表标注者的产出）
  const annotations: GoldAnnotation[] = [
    {
      bv: 'BV1par000001', date: '2019-03-04', title: '2019年春季策略展望', annotated: true,
      claims: [
        { quote: '2440点就是历史大底，我认为机会很大。', subject: '上证指数', direction: '看多', indexLevel: 2440, isRecap: false, condition: null },
        { quote: '做好人买好股得好报，这是我一贯的理念。', subject: '未知', direction: '中性', indexLevel: null, isRecap: false, condition: null, note: '口号' },
      ],
    },
    {
      bv: 'BV1par000006', date: '2024-08-05', title: '暴跌之后的思考', annotated: true,
      claims: [
        { quote: '2860点不破就是黄金坑，这里是机会不是风险。', subject: '上证指数', direction: '看多', indexLevel: 2860, isRecap: false, condition: null },
        { quote: '现在卖出就是割肉，千万不要追高杀跌。', subject: 'A股大盘', direction: '看空', indexLevel: null, isRecap: false, condition: null },
      ],
    },
  ];
  for (const ann of annotations) {
    fs.writeFileSync(path.join(goldDir, 'templates', `${ann.bv}.json`), JSON.stringify(ann, null, 2));
    const video = videos.find((v) => v.bv === ann.bv)!;
    fs.writeFileSync(path.join(goldDir, 'transcripts', `${ann.bv}.txt`), video.text);
  }
  write('gold_annotations.json', annotations);

  const predictedByBv = new Map<string, Call[]>();
  for (const call of calls) {
    predictedByBv.set(call.bv, [...(predictedByBv.get(call.bv) ?? []), call]);
  }
  const transcriptsByBv = new Map(videos.map((v) => [v.bv, v.text]));
  write('eval_report.json', evaluate(loadGoldAnnotations(goldDir), predictedByBv, transcriptsByBv, FIXED_NOW));

  // ---------- 13. Prompt 正文（Python 侧必须逐字相同）
  write('prompts.json', {
    extractionSystem: (await import('../llm-extract')).SYSTEM_PROMPT,
    summarySystem: (await import('../insight-summary')).SUMMARY_PROMPT,
    userPromptSample: (await import('../llm-extract')).userPrompt(
      { bv: 'BV1par000001', date: '2019-03-04', title: '2019年春季策略展望', duration: '05:12', subtitle: 'ai-zh', sourceFile: '2019-03.md', text: '正文' },
      { text: '这是正文内容', offset: 8200 },
    ),
  });

  console.log(`[make-golden] expected files → ${EXPECTED}`);
}

main().catch((e) => {
  console.error('[make-golden] failed:', e);
  process.exit(1);
});
