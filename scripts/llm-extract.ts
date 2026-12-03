/** LLM full-text extraction: one request per video chunk, provider-agnostic. */
import { normalizeTranscript, validateLlmClaims, type LlmValidationResult } from './claim-validation';
import type { VideoRecord } from './types';
import { EXTRACTION_PROMPT_VERSION } from './types';

export interface LlmConfig {
  baseUrl: string;
  apiKey: string;
  model: string;
}

export function readLlmConfig(): LlmConfig | null {
  const baseUrl = process.env.LLM_BASE_URL || '';
  const apiKey = process.env.LLM_API_KEY || '';
  const model = process.env.LLM_MODEL || '';
  if (!baseUrl || !apiKey || !model) return null;
  return { baseUrl, apiKey, model };
}

export const CHUNK_LIMIT = 8000;
export const CHUNK_OVERLAP = 200;

export interface TranscriptChunk {
  text: string;
  offset: number;
}

/** Character windows with overlap for over-long transcripts; offsets are absolute. */
export function chunkTranscript(text: string): TranscriptChunk[] {
  if (text.length <= CHUNK_LIMIT) return [{ text, offset: 0 }];
  const chunks: TranscriptChunk[] = [];
  let start = 0;
  for (;;) {
    const end = Math.min(text.length, start + CHUNK_LIMIT);
    chunks.push({ text: text.slice(start, end), offset: start });
    if (end === text.length) break;
    start = end - CHUNK_OVERLAP;
  }
  return chunks;
}

const SYSTEM_PROMPT = `你是证券市场内容分析器。输入是一条李大霄视频的口播转录（AI 字幕，
可能有同音错字、无标点），附 BV 号、发布日期和标题。通读全文，列出其中李大霄本人表达的
全部可验证市场观点、点位宣称与口号；没有则返回空数组。规则：
- quote 必须能在输入文本中原样找到（≤120 字）；字幕有明显 ASR 错字时 quote 仍抄原文，
  纠正后的文本放 corrected（无需纠正则 null）；不要输出 canonicalClaimKey（由程序生成）
- isRecap: 该条是否只是回顾历史行情或旧观点（true=回顾，false=本视频新表达）
- speaker: 李大霄/主持人/嘉宾/第三方/未知；主持人或他人转述不算本人当日观点
- claimStatus: confirmed=本人明确观点；needs_review=归属/条件/语义不确定；
  提问、纯转述、非观点内容直接不要输出
- type: 点位=针对具体上证点位的宣称/顶底=看顶看底判断/口号=做好人买好股得好报等理念/
  板块观点=对板块或港股等非大盘的观点/未分类=无法判断
- subject: 上证指数/A股大盘/港股/板块/个股/其他/未知
- direction: 该观点对 subject 的方向；预警（如"不要追高到地球顶"）=看空
- indexLevel: 观点针对的上证点位数字；未提及则 null
- side: 点位的期望触及方向，向上或向下；无点位则 null
- horizon: 短期/中期/长期/未声明；condition: 原文中的限制条件，没有则 null
- certainty: 高/中/低/未知；confidence 0~1，低于 0.6 的条目不要标 confirmed
- supersedes: 若本人明确改口此前观点，用一句话描述被改口的原观点（尽量含年份或点位线索）；
  否则 null
- reason: 用一句中文说明判断依据
- 逐条输出 JSON 数组: [{quote, corrected, type, indexLevel, side, direction, confidence,
  reason, speaker, claimStatus, subject, horizon, condition, certainty, isRecap, supersedes}]
- 只输出 JSON，不要多余文本`;

export const EXTRACTION_SYSTEM_PROMPT_VERSION = EXTRACTION_PROMPT_VERSION;

function userPrompt(video: VideoRecord, chunk: TranscriptChunk): string {
  return [
    `BV: ${video.bv}`,
    `发布日期: ${video.date}`,
    `标题: ${video.title}`,
    `转录正文${chunk.offset > 0 ? `（长文本分段，起始位置 ${chunk.offset}）` : ''}:`,
    chunk.text,
  ].join('\n');
}

/** Extract all claims of one video. Returns null when a chunk cannot be salvaged. */
export async function llmExtractVideo(
  video: VideoRecord,
  cfg: LlmConfig,
  fetchImpl: typeof fetch = fetch,
): Promise<LlmValidationResult | null> {
  const text = normalizeTranscript(video.text);
  const request = async (messages: { role: string; content: string }[]) => {
    const res = await fetchImpl(`${cfg.baseUrl}/chat/completions`, {
      method: 'POST',
      body: JSON.stringify({
        model: cfg.model,
        temperature: 0,
        messages,
      }),
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${cfg.apiKey}`,
      },
    });
    if (!res.ok) throw new Error(`LLM HTTP ${res.status}`);
    const data = (await res.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
    };
    return data.choices?.[0]?.message?.content ?? '';
  };

  const calls: LlmValidationResult['calls'] = [];
  const rejected: LlmValidationResult['rejected'] = [];
  const seen = new Set<string>();

  for (const chunk of chunkTranscript(text)) {
    const messages = [
      { role: 'system', content: SYSTEM_PROMPT },
      { role: 'user', content: userPrompt(video, chunk) },
    ];
    let arr: unknown[] | null;
    try {
      let reply = await request(messages);
      arr = parseJsonArray(reply);
      if (!arr) {
        reply = await request([
          ...messages,
          { role: 'assistant', content: reply },
          {
            role: 'user',
            content: '上次响应不是合法的 JSON 数组。请修正格式，保留相同字段，只输出 JSON 数组。',
          },
        ]);
        arr = parseJsonArray(reply);
      }
    } catch {
      return null;
    }
    if (!arr) return null;
    const result = validateLlmClaims(arr, video, text, cfg.model);
    for (const c of result.calls) {
      const key = `${c.bv}|${c.quoteStart}`;
      if (seen.has(key)) continue;
      seen.add(key);
      calls.push(c);
    }
    rejected.push(...result.rejected);
  }

  return { calls, rejected };
}

/** Pull the first JSON array out of an LLM reply (lenient parse). */
export function parseJsonArray(text: string): any[] | null {
  const m = jsonSubstr(text);
  if (!m) return null;
  try {
    const arr = JSON.parse(m);
    return Array.isArray(arr) ? arr : null;
  } catch {
    return null;
  }
}

function jsonSubstr(text: string): string | null {
  const a = text.indexOf('[');
  const b = text.lastIndexOf(']');
  return a >= 0 && b > a ? text.slice(a, b + 1) : null;
}
