/** LLM structured extraction over recalled candidates. Provider-agnostic. */
import { validateLlmCalls, type LlmValidationResult } from './claim-validation';
import type { CallDraft } from './regex-recall';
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

const SYSTEM_PROMPT = `你是证券市场内容分析器。输入是从李大霄视频口播转录文本中
召回的候选窗口（ASR 转录，可能有听错、无标点）。判断每条候选是否包含可验证的市场观点/喊单，
并结构化输出。规则：
- quote 必须是候选原文的逐字子串（不改写、不增删字），≤120 字，去掉无关前后缀
- speaker: 李大霄/主持人/嘉宾/第三方/未知；主持人复述历史观点不算李大霄当日喊单
- claimStatus: confirmed=本人明确观点；needs_review=归属/条件/语义不确定；rejected=提问、转述或非观点
- type: 点位=提到具体上证点位/顶底=看顶看底判断/口号=做好人买好股得好报等口号/
  板块观点=对板块或港股等非大盘的观点/未分类=无法判断
- subject: 上证指数/A股大盘/港股/板块/个股/其他/未知
- direction: 该观点对 subject 的方向；预警（如"不要追高到地球顶"）=看空
- 未提及具体点位则 indexLevel=null；horizon: 短期/中期/长期/未声明
- condition: 原文中的限制条件；没有则 null；certainty: 高/中/低/未知
- canonicalClaimKey: 用简短稳定键归类同一观点，如“上证-4000点-看多”；无法归类则 null
- confidence 范围 0~1，低于 0.6 的条目不要标 confirmed
- reason: 用一句中文说明判断依据
- 逐条输出 JSON 数组: [{id, quote, type, indexLevel, direction, confidence, reason,
  speaker, claimStatus, subject, horizon, condition, certainty, canonicalClaimKey}]
- 只输出 JSON，不要多余文本`;

export const EXTRACTION_SYSTEM_PROMPT_VERSION = EXTRACTION_PROMPT_VERSION;

const USER_TMPL = (cands: Array<{ id: number; text: string }>) =>
  `候选句列表（id 对应输入）:\n${JSON.stringify(cands)}`;

/** Extract calls from candidates. Returns null when LLM not configured/failed. */
export async function llmExtract(
  drafts: CallDraft[],
  cfg: LlmConfig,
  fetchImpl: typeof fetch = fetch,
): Promise<LlmValidationResult | null> {
  if (drafts.length === 0) return { calls: [], rejected: [] };
  const cands = drafts.map((d, i) => ({
    id: i,
    text: d.quote,
  }));
  const messages = [
    { role: 'system', content: SYSTEM_PROMPT },
    { role: 'user', content: USER_TMPL(cands) },
  ];
  const request = async (requestMessages: typeof messages) => {
    const res = await fetchImpl(`${cfg.baseUrl}/chat/completions`, {
      method: 'POST',
      body: JSON.stringify({
        model: cfg.model,
        temperature: 0,
        messages: requestMessages,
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

  let text = await request(messages);
  let arr = parseJsonArray(text);
  if (!arr) {
    text = await request([
      ...messages,
      { role: 'assistant', content: text },
      {
        role: 'user',
        content: '上次响应不是合法的 JSON 数组。请修正格式，保留相同字段和候选 id，只输出 JSON 数组。',
      },
    ]);
    arr = parseJsonArray(text);
  }
  if (!arr) return null;
  return validateLlmCalls(arr, drafts, cfg.model);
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
