import type { Call } from './types';

export const FAMOUS_TERMS = [
  '钻石底', '婴儿底', '地球顶', '政策底', '市场底', '估值底', '黄金坑', '循环牛',
  '儿童底', '少年底', '青年底', '壮年底', 'W底', '尖底', '双重底',
];

export interface FamousTermExample {
  date: string;
  quote: string;
  bv: string;
  videoTitle: string;
}

export interface FamousTermStat {
  term: string;
  count: number;
  firstDate: string;
  lastDate: string;
  examples: FamousTermExample[];
}

export function termHits(call: Call): string[] {
  const haystack = `${call.quote}${call.videoTitle ?? ''}`;
  return FAMOUS_TERMS.filter((term) => haystack.includes(term));
}

/** 按词条聚合原文 tagging 结果；零命中词条不返回。 */
export function aggregateFamousTerms(calls: Call[], maxExamples = 2): FamousTermStat[] {
  const stats = new Map<string, FamousTermStat>();
  const sorted = [...calls].sort((a, b) => a.date.localeCompare(b.date));
  for (const call of sorted) {
    for (const term of termHits(call)) {
      let stat = stats.get(term);
      if (!stat) {
        stat = { term, count: 0, firstDate: call.date, lastDate: call.date, examples: [] };
        stats.set(term, stat);
      }
      stat.count += 1;
      stat.lastDate = call.date;
      if (stat.examples.length < maxExamples) {
        stat.examples.push({
          date: call.date,
          quote: call.quote,
          bv: call.bv,
          videoTitle: call.videoTitle || '未命名视频',
        });
      }
    }
  }
  return [...stats.values()].sort((a, b) => b.count - a.count || a.term.localeCompare(b.term));
}
