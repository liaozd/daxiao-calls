/**
 * 合成样本数据集生成器（unify-django-app task 1.1）。
 *
 * 固定种子 + 手工布点：自动生成的部分（行情随机游走）用 mulberry32 种子钉死，
 * 关键分支（舍入平局、非交易日宣称、超长转录、越界点位、金标标注）手工构造。
 * 输出 backend/tests/fixtures/parity/dataset/，供 TS 黄金样本（task 1.2）、
 * Astro 参考渲染（task 1.3）与 Python 侧对齐测试共同消费。
 *
 * 同一种子两次运行必须逐字节相同（task 1.1 的 verify）。
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { alignQuote, normalizeTranscript } from '../claim-validation';
import { canonicalKey } from '../claim-key';
import {
  CLAIM_SCHEMA_VERSION,
  EXTRACTION_PROMPT_VERSION,
  type Call,
  type IndexBar,
} from '../types';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const OUT_DIR = path.resolve(HERE, '../../backend/tests/fixtures/parity/dataset');

/** mulberry32：种子化 PRNG，跨平台确定性。 */
function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const SEED = 20261211;
const rand = mulberry32(SEED);

function round2(value: number): number {
  return Math.round(value * 100) / 100;
}

// ---------------------------------------------------------------- 行情

function* tradingDays(startISO: string, endISO: string): Generator<string> {
  const start = new Date(`${startISO}T00:00:00Z`);
  const end = new Date(`${endISO}T00:00:00Z`);
  for (let d = new Date(start); d <= end; d.setUTCDate(d.getUTCDate() + 1)) {
    const day = d.getUTCDay();
    if (day === 0 || day === 6) continue;
    yield d.toISOString().slice(0, 10);
  }
}

interface BarSpec {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
}

/** 2019-01-02 → 2026-12-18 的交易日随机游走（种子钉死）。 */
function buildBars(): BarSpec[] {
  const dates = [...tradingDays('2019-01-02', '2026-12-18')];
  const bars: BarSpec[] = [];
  let close = 2500;
  for (const date of dates) {
    const open = round2(close * (1 + (rand() - 0.5) * 0.004));
    const moved = round2(close * (1 + (rand() - 0.485) * 0.016));
    const high = round2(Math.max(open, moved) * (1 + rand() * 0.006));
    const low = round2(Math.min(open, moved) * (1 - rand() * 0.006));
    close = moved;
    bars.push({ date, open, high, low, close });
  }
  return bars;
}

/**
 * 手工布点：把若干交易日的收盘钉成精确值，制造 toFixed 平局。
 * 4000 → 4010（+30 交易日）：涨幅恰为 0.25%，toFixed(1) 平局 → JS 0.3（Python round 给 0.2）。
 * 4000 → 4050（+90 交易日）：涨幅恰为 1.25%，同样平局 → JS 1.3。
 */
function pinTieCases(bars: BarSpec[]): void {
  const byDate = new Map(bars.map((b) => [b.date, b]));
  const anchor = byDate.get('2024-06-03');
  if (!anchor) throw new Error('行情里没有 2024-06-03（应为交易日）');
  const anchorIdx = bars.indexOf(anchor);
  const pin = (idx: number, close: number) => {
    const bar = bars[idx];
    bar.open = close;
    bar.close = close;
    bar.high = round2(close + 1);
    bar.low = round2(close - 1);
  };
  pin(anchorIdx, 4000);
  pin(anchorIdx + 30, 4010);
  pin(anchorIdx + 90, 4050);
}

// ---------------------------------------------------------------- 转录

interface VideoSpec {
  bv: string;
  date: string; // 视频发布日 = 该视频全部观点的日期
  title: string;
  duration: string;
  url: string;
  /** 转录正文行；观点引用必须逐字出现在其中某一行。 */
  lines: string[];
}

function filler(tag: string, n: number): string[] {
  const out: string[] = [];
  for (let i = 1; i <= n; i += 1) {
    out.push(`${tag}第${i}段：市场每天都有新的信息，重要的是保持独立的判断和长期的视角。`);
  }
  return out;
}

const VIDEOS: VideoSpec[] = [
  {
    bv: 'BV1par000001',
    date: '2019-03-04',
    title: '2019年春季策略展望',
    duration: '05:12',
    url: 'https://www.bilibili.com/video/BV1par000001',
    lines: [
      '大家好，今天聊一聊春季的策略。',
      '2440点就是历史大底，我认为机会很大。',
      '做好人买好股得好报，这是我一贯的理念。',
      '港股的机会比A股更大，估值也更低。',
      ...filler('春季', 6),
    ],
  },
  {
    bv: 'BV1par000002',
    date: '2020-03-23',
    title: '全球暴跌中的机会',
    duration: '08:40',
    url: 'https://www.bilibili.com/video/BV1par000002',
    lines: [
      '全球市场都在暴跌，恐慌情绪蔓延。',
      '2646点附近我看好黄金坑的机会。',
      '如果跌破2600点就要小心风险，不要盲目抄底。',
      ...filler('暴跌', 8),
    ],
  },
  {
    bv: 'BV1par000003',
    date: '2021-02-18',
    title: '抱团股见顶了吗',
    duration: '06:25',
    url: 'https://www.bilibili.com/video/BV1par000003',
    lines: [
      '春节之后抱团股大幅调整，很多朋友被套牢。',
      '3731点我判断就是阶段顶，注意风险。',
      '很多朋友问我怎么看后市，我说不清楚，大家自己判断。',
      ...filler('抱团', 7),
    ],
  },
  {
    bv: 'BV1huge00008',
    date: '2024-03-15',
    title: '超长直播实录',
    duration: '96:00',
    url: 'https://www.bilibili.com/video/BV1huge00008',
    lines: [
      '这是一场三个小时的直播，内容比较长。',
      '3100点这个位置我看好，调整就是上车机会。',
      '机会与风险并存，有人抄底有人割肉，我说说我的看法。',
      ...filler('直播', 240), // 超过 8000 字，触发切块
    ],
  },
  {
    bv: 'BV1par000004',
    date: '2024-06-03',
    title: '四千点时代开启',
    duration: '04:58',
    url: 'https://www.bilibili.com/video/BV1par000004',
    lines: [
      '上证站上四千点，这是一个标志性的位置。',
      '4000点是A股的新起点，我充满信心。',
      '我认为下半年震荡上行，结构性行情延续。',
      '券商板块率先启动，我看多A股大盘的整体表现。',
      ...filler('四千点', 6),
    ],
  },
  {
    bv: 'BV1par000005',
    date: '2024-06-15', // 周六：非交易日宣称
    title: '周末杂谈',
    duration: '03:30',
    url: 'https://www.bilibili.com/video/BV1par000005',
    lines: [
      '周末不聊行情，聊聊历史。',
      '我回顾2007年的6124点，那时候全民疯狂。',
      '钻石底和婴儿底都是历史名词了，回头看各有各的语境。',
      ...filler('周末', 5),
    ],
  },
  {
    bv: 'BV1par000006',
    date: '2024-08-05',
    title: '暴跌之后的思考',
    duration: '07:15',
    url: 'https://www.bilibili.com/video/BV1par000006',
    lines: [
      '全球市场昨日大跌，A股也难以独善其身。',
      '2860点不破就是黄金坑，这里是机会不是风险。',
      '现在卖出就是割肉，千万不要追高杀跌。',
      '隔壁的日经225已经跌到45000点了，那是另一个市场的故事。',
      '我改口了，2019年说2440点是大底，现在方向完全不同。',
      ...filler('暴跌', 6),
    ],
  },
  {
    bv: 'BV1par000007',
    date: '2026-11-20', // 靠近数据末端：30/90 日窗口未成熟
    title: '年末的判断',
    duration: '05:05',
    url: 'https://www.bilibili.com/video/BV1par000007',
    lines: [
      '年底了，说说我对明年的期待。',
      '3700点关口志在必得，突破就在眼前。',
      '地球顶永远不会被突破，除非基本面发生根本变化。',
      '年末了有人问我该不该减仓，我说看各自情况。',
      ...filler('年末', 5),
    ],
  },
  {
    bv: 'BV1par000008',
    date: '2023-05-08', // 全年无确认观点：年度空摘要分支
    title: '年中问答',
    duration: '04:11',
    url: 'https://www.bilibili.com/video/BV1par000008',
    lines: [
      '年中跟大家一起做个问答。',
      '有人问我要不要清仓，我没有正面回答。',
      ...filler('问答', 5),
    ],
  },
];

function monthFileOf(date: string): string {
  return `${date.slice(0, 7)}.md`;
}

function renderMonthFile(month: string): string {
  const videos = VIDEOS.filter((v) => monthFileOf(v.date) === month);
  if (videos.length === 0) return '';
  const parts: string[] = [
    '---',
    'up: 李大霄',
    'mid: "2137589551"',
    `year: ${month.slice(0, 4)}`,
    `month: ${month.slice(5, 7)}`,
    `videos: ${videos.length}`,
    'updated: 2026-12-11',
    '---',
    '',
  ];
  for (const v of videos) {
    parts.push(`## [${v.date} ${v.title}](${v.url})`, '');
    parts.push(
      `**BV**: ${v.bv} ｜ **发布**: ${v.date} ｜ **时长**: ${v.duration} ｜ **字幕**: ai-zh ｜ [原始出处](${v.url})`,
      '',
    );
    parts.push(...v.lines, '');
  }
  return parts.join('\n');
}

// ---------------------------------------------------------------- 观点

interface CallSpec {
  bv: string;
  quote: string;
  type: Call['type'];
  direction: Call['direction'];
  subject: Call['subject'];
  indexLevel?: number | null;
  side?: Call['side'];
  confidence: number;
  claimStatus: Call['claimStatus'];
  speaker?: Call['speaker'];
  horizon?: Call['horizon'];
  condition?: string | null;
  certainty?: Call['certainty'];
  isRecap?: boolean;
  supersedesHint?: string | null;
  corrected?: string | null;
  reason: string;
}

const CALL_SPECS: CallSpec[] = [
  // BV1par000001（2019-03-04）
  { bv: 'BV1par000001', quote: '2440点就是历史大底，我认为机会很大。', type: '点位', direction: '看多', subject: '上证指数', indexLevel: 2440, side: 'up', confidence: 0.92, claimStatus: 'confirmed', horizon: '长期', certainty: '高', reason: '明确点位与方向' },
  { bv: 'BV1par000001', quote: '做好人买好股得好报，这是我一贯的理念。', type: '口号', direction: '中性', subject: '未知', confidence: 0.95, claimStatus: 'confirmed', certainty: '高', reason: '理念口号，无可验证方向' },
  { bv: 'BV1par000001', quote: '港股的机会比A股更大，估值也更低。', type: '板块观点', direction: '看多', subject: '港股', confidence: 0.85, claimStatus: 'confirmed', certainty: '中', reason: '对港股的看法，无法用上证验证' },
  // BV1par000002（2020-03-23）
  { bv: 'BV1par000002', quote: '2646点附近我看好黄金坑的机会。', type: '点位', direction: '看多', subject: '上证指数', indexLevel: 2646, side: 'up', confidence: 0.9, claimStatus: 'confirmed', horizon: '短期', certainty: '高', reason: '点位加方向' },
  { bv: 'BV1par000002', quote: '如果跌破2600点就要小心风险，不要盲目抄底。', type: '点位', direction: '看空', subject: '上证指数', indexLevel: 2600, side: 'down', confidence: 0.8, claimStatus: 'confirmed', condition: '跌破2600点', horizon: '短期', certainty: '中', reason: '条件性预警' },
  // BV1huge00008（2024-03-15，超长转录）
  { bv: 'BV1huge00008', quote: '3100点这个位置我看好，调整就是上车机会。', type: '点位', direction: '看多', subject: '上证指数', indexLevel: 3100, side: 'up', confidence: 0.88, claimStatus: 'confirmed', horizon: '中期', certainty: '高', reason: '直播中明确点位' },
  { bv: 'BV1huge00008', quote: '机会与风险并存，有人抄底有人割肉，我说说我的看法。', type: '板块观点', direction: '中性', subject: 'A股大盘', confidence: 0.7, claimStatus: 'confirmed', certainty: '中', reason: '多空并列，方向中性' },
  // BV1par000003（2021-02-18）
  { bv: 'BV1par000003', quote: '3731点我判断就是阶段顶，注意风险。', type: '顶底', direction: '看空', subject: '上证指数', indexLevel: 3731, side: 'down', confidence: 0.87, claimStatus: 'confirmed', horizon: '短期', certainty: '高', reason: '明确的顶判断' },
  { bv: 'BV1par000003', quote: '很多朋友问我怎么看后市，我说不清楚，大家自己判断。', type: '未分类', direction: '中性', subject: '未知', confidence: 0.55, claimStatus: 'needs_review', speaker: '未知', certainty: '低', reason: '归属与语义都不确定' },
  // BV1par000004（2024-06-03，舍入平局锚点）
  { bv: 'BV1par000004', quote: '4000点是A股的新起点，我充满信心。', type: '点位', direction: '看多', subject: '上证指数', indexLevel: 4000, side: 'up', confidence: 0.93, claimStatus: 'confirmed', horizon: '长期', certainty: '高', reason: '标志性点位表态' },
  { bv: 'BV1par000004', quote: '我认为下半年震荡上行，结构性行情延续。', type: '板块观点', direction: '看多', subject: 'A股大盘', confidence: 0.82, claimStatus: 'confirmed', horizon: '中期', certainty: '中', reason: '方向明确无可验证点位' },
  { bv: 'BV1par000004', quote: '券商板块率先启动，我看多A股大盘的整体表现。', type: '板块观点', direction: '看多', subject: 'A股大盘', confidence: 0.8, claimStatus: 'confirmed', horizon: '中期', certainty: '中', reason: '大盘整体看多，与上一条构成同一 canonical key' },
  // BV1par000005（2024-06-15 周六，非交易日）
  { bv: 'BV1par000005', quote: '我回顾2007年的6124点，那时候全民疯狂。', type: '点位', direction: '中性', subject: '上证指数', indexLevel: 6124, side: null, confidence: 0.9, claimStatus: 'confirmed', isRecap: true, certainty: '高', reason: '回顾历史行情' },
  { bv: 'BV1par000005', quote: '钻石底和婴儿底都是历史名词了，回头看各有各的语境。', type: '未分类', direction: '中性', subject: '未知', confidence: 0.75, claimStatus: 'confirmed', certainty: '中', reason: '名词回顾，无可验证方向' },
  // BV1par000006（2024-08-05）
  { bv: 'BV1par000006', quote: '2860点不破就是黄金坑，这里是机会不是风险。', type: '点位', direction: '看多', subject: '上证指数', indexLevel: 2860, side: 'up', confidence: 0.91, claimStatus: 'confirmed', horizon: '中期', certainty: '高', reason: '点位支撑判断' },
  { bv: 'BV1par000006', quote: '现在卖出就是割肉，千万不要追高杀跌。', type: '板块观点', direction: '看空', subject: 'A股大盘', confidence: 0.78, claimStatus: 'confirmed', certainty: '中', reason: '风险提示' },
  { bv: 'BV1par000006', quote: '隔壁的日经225已经跌到45000点了，那是另一个市场的故事。', type: '点位', direction: '看空', subject: '其他', indexLevel: 45000, side: 'down', confidence: 0.8, claimStatus: 'confirmed', certainty: '中', reason: '境外标的，点位越界' },
  { bv: 'BV1par000006', quote: '我改口了，2019年说2440点是大底，现在方向完全不同。', type: '顶底', direction: '看空', subject: '上证指数', confidence: 0.83, claimStatus: 'confirmed', supersedesHint: '2019年说2440点是大底', certainty: '中', reason: '明确改口旧观点' },
  // BV1par000007（2026-11-20，窗口未成熟）
  { bv: 'BV1par000007', quote: '3700点关口志在必得，突破就在眼前。', type: '点位', direction: '看多', subject: '上证指数', indexLevel: 3700, side: 'up', confidence: 0.86, claimStatus: 'confirmed', horizon: '短期', certainty: '高', reason: '年末表态' },
  { bv: 'BV1par000007', quote: '地球顶永远不会被突破，除非基本面发生根本变化。', type: '顶底', direction: '中性', subject: '未知', confidence: 0.72, claimStatus: 'confirmed', certainty: '低', reason: '条件性口号化表述' },
  // 补充分支：待复核（启发式展示来源）、低置信度降级
  { bv: 'BV1par000007', quote: '年末了有人问我该不该减仓，我说看各自情况。', type: '未分类', direction: '中性', subject: '未知', confidence: 0.5, claimStatus: 'needs_review', certainty: '低', reason: '转述提问，不该减仓是转述' },
  { bv: 'BV1par000008', quote: '有人问我要不要清仓，我没有正面回答。', type: '未分类', direction: '中性', subject: '未知', confidence: 0.4, claimStatus: 'needs_review', certainty: '低', reason: '提问转述，无本人观点' },
];

const FIXED_NOW = '2026-12-11T00:00:00.000Z';
const PARITY_MODEL = 'parity-model';

function transcriptOf(bv: string): string {
  const video = VIDEOS.find((v) => v.bv === bv);
  if (!video) throw new Error(`unknown video ${bv}`);
  return normalizeTranscript(video.lines.join('\n'));
}

function buildCalls(): Call[] {
  const calls: Call[] = [];
  for (const spec of CALL_SPECS) {
    const video = VIDEOS.find((v) => v.bv === spec.bv)!;
    const text = transcriptOf(spec.bv);
    const alignment = alignQuote(text, spec.quote);
    if (!alignment || alignment.distance !== 0) {
      throw new Error(`引用无法逐字对齐：${spec.bv} ${spec.quote.slice(0, 20)}`);
    }
    const subject = spec.subject;
    const call: Call = {
      bv: spec.bv,
      date: video.date,
      videoTitle: video.title,
      videoDuration: video.duration,
      quote: spec.quote,
      context: text.slice(Math.max(0, alignment.start - 80), alignment.end + 80),
      type: spec.type,
      indexLevel: spec.indexLevel ?? null,
      side: spec.side ?? null,
      direction: spec.direction,
      confidence: spec.confidence,
      reason: spec.reason,
      schemaVersion: CLAIM_SCHEMA_VERSION,
      speaker: spec.speaker ?? '李大霄',
      claimStatus: spec.claimStatus,
      subject,
      horizon: spec.horizon ?? '未声明',
      condition: spec.condition ?? null,
      certainty: spec.certainty ?? '未知',
      isRecap: spec.isRecap ?? false,
      quoteStart: alignment.start,
      canonicalClaimKey: canonicalKey({ subject, indexLevel: spec.indexLevel ?? null, direction: spec.direction }),
      repetitionOf: null,
      supersedesHint: spec.supersedesHint ?? null,
      supersedes: null,
      corrected: spec.corrected ?? null,
      extraction: {
        mode: 'llm',
        model: PARITY_MODEL,
        promptVersion: EXTRACTION_PROMPT_VERSION,
        schemaVersion: CLAIM_SCHEMA_VERSION,
        validatedAt: FIXED_NOW,
      },
    };
    calls.push(call);
  }
  return calls;
}

// ---------------------------------------------------------------- 输出

function writeJson(file: string, data: unknown): void {
  fs.writeFileSync(file, JSON.stringify(data));
}

function writeMonthFiles(): void {
  const transcriptsDir = path.join(OUT_DIR, 'transcripts');
  fs.mkdirSync(transcriptsDir, { recursive: true });
  const months = [...new Set(VIDEOS.map((v) => monthFileOf(v.date)))].sort();
  for (const month of months) {
    fs.writeFileSync(path.join(transcriptsDir, month), renderMonthFile(month));
  }
}

function main(): void {
  const bars = buildBars();
  pinTieCases(bars);

  fs.rmSync(OUT_DIR, { recursive: true, force: true });
  fs.mkdirSync(OUT_DIR, { recursive: true });
  writeMonthFiles();

  writeJson(path.join(OUT_DIR, 'index.json'), bars);

  // aggregateCalls 在写 calls.json 前按日期稳定排序（scripts/extract.ts 的行为）；
  // 生成器必须复刻这一步，否则文件序与日期序不一致会让「每日期首个标注」的分叉
  const calls = [...buildCalls()].sort((a, b) => a.date.localeCompare(b.date));
  const videoCount = VIDEOS.length;
  writeJson(path.join(OUT_DIR, 'calls.json'), {
    generatedAt: FIXED_NOW,
    schemaVersion: CLAIM_SCHEMA_VERSION,
    videoCount,
    calls,
  });

  writeJson(path.join(OUT_DIR, 'meta.json'), {
    generatedAt: FIXED_NOW,
    coverage: '2019-01 → 2026-12',
    llmUsed: true,
    indexUpdatedAt: bars.at(-1)!.date,
    schemaVersion: CLAIM_SCHEMA_VERSION,
    semanticCalls: calls.filter((c) => c.claimStatus === 'confirmed' && c.speaker === '李大霄').length,
    reviewCalls: calls.filter((c) => c.claimStatus === 'needs_review').length,
    insightsUpdatedAt: FIXED_NOW,
    extraction: 'llm-only',
  });

  // 供长转录切块断言用的文本（expected 由 make-golden 生成，这里只放输入）
  const huge = transcriptOf('BV1huge00008');
  writeJson(path.join(OUT_DIR, 'probe.json'), {
    hugeTranscriptChars: huge.length,
    videoCount,
    callCount: calls.length,
    barCount: bars.length,
    tieAnchor: { date: '2024-06-03', base: 4000, d30: 4010, d90: 4050 },
  });

  console.log(
    `[make-dataset] bars=${bars.length} videos=${videoCount} calls=${calls.length} hugeChars=${huge.length} → ${OUT_DIR}`,
  );
}

main();
