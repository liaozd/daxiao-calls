/** Validate LLM full-text extraction output against the verbatim transcript. */
import { canonicalKey } from './claim-key';
import {
  CLAIM_SCHEMA_VERSION,
  EXTRACTION_PROMPT_VERSION,
  PUBLISH_CONFIDENCE_THRESHOLD,
  type Call,
  type ClaimCertainty,
  type ClaimHorizon,
  type ClaimStatus,
  type ClaimSubject,
  type Speaker,
  type VideoRecord,
} from './types';

export interface RejectedLlmCall {
  index: number | null;
  bv: string | null;
  date: string | null;
  reason: string;
  raw: unknown;
}

export interface LlmValidationResult {
  calls: Call[];
  rejected: RejectedLlmCall[];
}

const TYPES = new Set(['点位', '顶底', '口号', '板块观点', '未分类']);
const DIRECTIONS = new Set(['看多', '看空', '中性']);
const STATUSES = new Set(['confirmed', 'needs_review', 'rejected']);

export function normalizeTranscript(text: string): string {
  return text.replace(/\n+/g, '');
}

export interface QuoteAlignment {
  start: number;
  end: number;
  distance: number;
}

/** Bounded Levenshtein; returns maxDistance+1 once the band is exceeded. */
function boundedDistance(a: string, b: string, maxDistance: number): number {
  if (Math.abs(a.length - b.length) > maxDistance) return maxDistance + 1;
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i += 1) {
    const row = [i];
    let rowMin = i;
    for (let j = 1; j <= b.length; j += 1) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      const v = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + cost);
      row.push(v);
      if (v < rowMin) rowMin = v;
    }
    if (rowMin > maxDistance) return maxDistance + 1;
    prev = row;
  }
  return prev[b.length];
}

/** Locate a model quote in the transcript: verbatim first, then edit distance ≤3. */
export function alignQuote(
  text: string,
  quote: string,
  maxDistance = 3,
): QuoteAlignment | null {
  if (!quote) return null;
  // `text` arrives newline-stripped (normalizeTranscript), so the quote must be
  // stripped too — gold annotations are copied from per-segment multi-line files.
  const needle = normalizeTranscript(quote);
  if (!needle) return null;
  const idx = text.indexOf(needle);
  if (idx >= 0) return { start: idx, end: idx + needle.length, distance: 0 };
  let best: QuoteAlignment | null = null;
  const q = needle.length;
  for (let len = Math.max(1, q - 2); len <= q + 2; len += 1) {
    for (let start = 0; start + len <= text.length; start += 1) {
      const window = text.slice(start, start + len);
      const d = boundedDistance(window, needle, maxDistance);
      if (d <= maxDistance && (!best || d < best.distance)) {
        best = { start, end: start + len, distance: d };
        if (d === 1) break;
      }
    }
  }
  return best;
}

function asString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

function normalizeSpeaker(value: unknown): Speaker | null {
  const raw = asString(value);
  if (!raw) return '未知';
  if (['李大霄', '本人', '李老师', '大霄'].includes(raw)) return '李大霄';
  if (['主持人', '采访者', '提问者'].includes(raw)) return '主持人';
  if (['嘉宾', '嘉宾本人'].includes(raw)) return '嘉宾';
  if (['第三方', '他人', '转述'].includes(raw)) return '第三方';
  if (raw === '未知') return '未知';
  return null;
}

function normalizeSubject(value: unknown): ClaimSubject | null {
  const raw = asString(value);
  if (!raw) return '未知';
  if (['上证指数', '上证', '沪指', '大盘'].includes(raw)) return '上证指数';
  if (['A股大盘', 'A股', 'A 股'].includes(raw)) return 'A股大盘';
  if (raw === '港股') return '港股';
  if (raw === '板块') return '板块';
  if (raw === '个股') return '个股';
  if (raw === '其他') return '其他';
  if (raw === '未知') return '未知';
  return null;
}

function normalizeHorizon(value: unknown): ClaimHorizon | null {
  const raw = asString(value);
  if (!raw) return '未声明';
  if (['短期', '短线', '几天', '数日'].includes(raw)) return '短期';
  if (['中期', '中线', '数月'].includes(raw)) return '中期';
  if (['长期', '长线', '数年'].includes(raw)) return '长期';
  if (['未声明', '未知', '无'].includes(raw)) return '未声明';
  return null;
}

function normalizeCertainty(value: unknown): ClaimCertainty | null {
  const raw = asString(value);
  if (!raw) return '未知';
  if (['高', '明确', '坚定'].includes(raw)) return '高';
  if (['中', '中等', '较明确'].includes(raw)) return '中';
  if (['低', '不确定', '模糊'].includes(raw)) return '低';
  if (['未知', '未声明'].includes(raw)) return '未知';
  return null;
}

function normalizeCondition(value: unknown): string | null | undefined {
  if (value == null) return null;
  const raw = asString(value);
  if (!raw || ['无', '无条件', '不适用'].includes(raw)) return null;
  if (raw.length > 120) return undefined;
  return raw;
}

function normalizeSide(value: unknown): 'up' | 'down' | null | undefined {
  if (value == null || value === '') return null;
  const raw = asString(value);
  if (raw === '向上' || raw === 'up') return 'up';
  if (raw === '向下' || raw === 'down') return 'down';
  return undefined;
}

/** Validate one chunk's claims against the full normalized transcript. */
export function validateLlmClaims(
  rawCalls: unknown[],
  video: VideoRecord,
  text: string,
  model: string,
  now = new Date().toISOString(),
): LlmValidationResult {
  const calls: Call[] = [];
  const rejected: RejectedLlmCall[] = [];

  rawCalls.forEach((raw, position) => {
    const item = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
    const reject = (reason: string) => {
      rejected.push({ index: position, bv: video.bv, date: video.date, reason, raw });
    };

    const quote = asString(item.quote);
    if (!quote) {
      reject('quote 缺失');
      return;
    }
    if (quote.length > 120) {
      reject('quote 超过 120 字');
      return;
    }
    const alignment = alignQuote(text, quote);
    if (!alignment) {
      reject('quote 无法对齐到原文（编辑距离超过 3）');
      return;
    }
    const verbatim = text.slice(alignment.start, alignment.end);

    if (typeof item.isRecap !== 'boolean') {
      reject('isRecap 缺失或非法');
      return;
    }
    const type = asString(item.type);
    const direction = asString(item.direction);
    const confidence = Number(item.confidence);
    const indexLevel =
      item.indexLevel == null || item.indexLevel === '' ? null : Number(item.indexLevel);
    const speaker = normalizeSpeaker(item.speaker);
    const subject = normalizeSubject(item.subject);
    const horizon = normalizeHorizon(item.horizon);
    const certainty = normalizeCertainty(item.certainty);
    const condition = normalizeCondition(item.condition);
    const side = normalizeSide(item.side);
    const supersedesHint = asString(item.supersedes);
    const requestedStatus = asString(item.claimStatus) ?? 'needs_review';

    if (!type || !TYPES.has(type)) {
      reject('type 非法');
      return;
    }
    if (!direction || !DIRECTIONS.has(direction)) {
      reject('direction 非法');
      return;
    }
    if (!Number.isFinite(confidence) || confidence < 0 || confidence > 1) {
      reject('confidence 非法');
      return;
    }
    if (indexLevel != null && (!Number.isFinite(indexLevel) || indexLevel <= 0 || indexLevel > 100000)) {
      reject('indexLevel 非法');
      return;
    }
    if (!speaker || !subject || !horizon || !certainty || condition === undefined || side === undefined) {
      reject('说话人、标的、时间窗口、确定性、条件或点位方向字段非法');
      return;
    }
    if (!STATUSES.has(requestedStatus)) {
      reject('claimStatus 非法');
      return;
    }
    if (supersedesHint && supersedesHint.length > 80) {
      reject('supersedes 描述超过 80 字');
      return;
    }

    let claimStatus: ClaimStatus = requestedStatus as ClaimStatus;
    let rejectionReason: string | undefined;
    if (requestedStatus === 'confirmed' && speaker !== '李大霄') {
      claimStatus = 'needs_review';
      rejectionReason = '确认观点必须归属于李大霄本人';
    }
    if (claimStatus === 'confirmed' && confidence < PUBLISH_CONFIDENCE_THRESHOLD) {
      claimStatus = 'needs_review';
      rejectionReason = '置信度低于发布阈值';
    }

    calls.push({
      bv: video.bv,
      date: video.date,
      quote: verbatim,
      corrected: alignment.distance > 0 ? quote : null,
      context: text.slice(Math.max(0, alignment.start - 80), alignment.end + 80),
      type: type as Call['type'],
      indexLevel,
      side,
      direction: direction as Call['direction'],
      confidence,
      reason: asString(item.reason)?.slice(0, 300) ?? '',
      schemaVersion: CLAIM_SCHEMA_VERSION,
      speaker,
      claimStatus,
      subject,
      horizon,
      condition,
      certainty,
      isRecap: item.isRecap,
      quoteStart: alignment.start,
      canonicalClaimKey: canonicalKey({ subject, indexLevel, direction: direction as Call['direction'] }),
      repetitionOf: null,
      supersedesHint,
      supersedes: null,
      extraction: {
        mode: 'llm',
        model,
        promptVersion: EXTRACTION_PROMPT_VERSION,
        schemaVersion: CLAIM_SCHEMA_VERSION,
        validatedAt: now,
        ...(rejectionReason ? { rejectionReason } : {}),
      },
    });
  });

  return { calls, rejected };
}
