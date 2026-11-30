import type { CallDraft } from './regex-recall';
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
} from './types';

export interface RejectedLlmCall {
  id: number | null;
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

/** Validate model output against the exact recalled candidate text. */
export function validateLlmCalls(
  rawCalls: unknown[],
  drafts: CallDraft[],
  model: string,
  now = new Date().toISOString(),
): LlmValidationResult {
  const calls: Call[] = [];
  const rejected: RejectedLlmCall[] = [];

  for (const raw of rawCalls) {
    const item = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
    const id = typeof item.id === 'number' && Number.isInteger(item.id) ? item.id : null;
    const draft = id == null ? undefined : drafts[id];
    const reject = (reason: string) => {
      rejected.push({
        id,
        bv: draft?.bv ?? null,
        date: draft?.date ?? null,
        reason,
        raw,
      });
    };

    if (!draft) {
      reject('候选 id 缺失或越界');
      continue;
    }

    const quote = asString(item.quote);
    if (!quote) {
      reject('quote 缺失');
      continue;
    }
    if (quote.length > 120) {
      reject('quote 超过 120 字');
      continue;
    }
    if (!draft.quote.includes(quote)) {
      reject('quote 不是候选原文的逐字子串');
      continue;
    }

    const type = asString(item.type);
    const direction = asString(item.direction);
    const confidence = Number(item.confidence);
    const indexLevel = item.indexLevel == null || item.indexLevel === '' ? null : Number(item.indexLevel);
    const speaker = normalizeSpeaker(item.speaker);
    const subject = normalizeSubject(item.subject);
    const horizon = normalizeHorizon(item.horizon);
    const certainty = normalizeCertainty(item.certainty);
    const condition = normalizeCondition(item.condition);
    const requestedStatus = asString(item.claimStatus) ?? 'needs_review';

    if (!type || !TYPES.has(type)) {
      reject('type 非法');
      continue;
    }
    if (!direction || !DIRECTIONS.has(direction)) {
      reject('direction 非法');
      continue;
    }
    if (!Number.isFinite(confidence) || confidence < 0 || confidence > 1) {
      reject('confidence 非法');
      continue;
    }
    if (indexLevel != null && (!Number.isFinite(indexLevel) || indexLevel <= 0 || indexLevel > 100000)) {
      reject('indexLevel 非法');
      continue;
    }
    if (!speaker || !subject || !horizon || !certainty || condition === undefined) {
      reject('说话人、标的、时间窗口、确定性或条件字段非法');
      continue;
    }
    if (!STATUSES.has(requestedStatus)) {
      reject('claimStatus 非法');
      continue;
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

    const canonicalClaimKey = asString(item.canonicalClaimKey);
    if (canonicalClaimKey && canonicalClaimKey.length > 80) {
      reject('canonicalClaimKey 超过 80 字');
      continue;
    }

    calls.push({
      bv: draft.bv,
      date: draft.date,
      quote,
      context: draft.quote,
      type: type as Call['type'],
      indexLevel,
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
      canonicalClaimKey: canonicalClaimKey ?? null,
      extraction: {
        mode: 'llm',
        model,
        promptVersion: EXTRACTION_PROMPT_VERSION,
        schemaVersion: CLAIM_SCHEMA_VERSION,
        validatedAt: now,
        ...(rejectionReason ? { rejectionReason } : {}),
      },
    });
  }

  return { calls, rejected };
}
