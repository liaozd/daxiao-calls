import type { LlmConfig } from './llm-extract';
import type { YearInsight } from './insights';

export const SUMMARY_PROMPT = `你是中文财经内容编辑。根据给定的年度统计事实写一段 120~220 字的复盘摘要。
只能使用输入中的数字、案例和主题，不得补充事实，不得给出投资建议，不得使用“神预测”“打脸”等标签。
每个关键判断必须引用至少一个代表案例，引用格式为 [case:案例ID]。如果没有足够样本，必须明确说明数据不足。只输出摘要正文。`;

export async function summarizeYear(
  year: YearInsight,
  cfg: LlmConfig,
  fetchImpl: typeof fetch = fetch,
): Promise<string> {
  if (year.semanticCount === 0) return year.summary;
  try {
    const allowedIds = new Set(year.cases.map((item) => item.id));
    const facts = {
      year: year.year,
      candidateCount: year.candidateCount,
      semanticCount: year.semanticCount,
      verifiableCount: year.verifiableCount,
      directions: year.directions,
      windows: year.windows,
      themes: year.themes,
      cases: year.cases,
    };
    const res = await fetchImpl(`${cfg.baseUrl}/chat/completions`, {
      method: 'POST',
      body: JSON.stringify({
        model: cfg.model,
        temperature: 0,
        messages: [
          { role: 'system', content: SUMMARY_PROMPT },
          { role: 'user', content: JSON.stringify(facts) },
        ],
      }),
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${cfg.apiKey}`,
      },
    });
    if (!res.ok) return year.summary;
    const data = (await res.json()) as { choices?: Array<{ message?: { content?: string } }> };
    const text = data.choices?.[0]?.message?.content?.trim() ?? '';
    if (!text) return year.summary;
    let citationCount = 0;
    for (const match of text.matchAll(/\[case:([^\]]+)\]/g)) {
      if (!allowedIds.has(match[1])) return year.summary;
      citationCount++;
    }
    if (citationCount === 0) return year.summary;
    return text;
  } catch {
    return year.summary;
  }
}
