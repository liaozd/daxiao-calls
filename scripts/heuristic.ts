import { isPublicSemanticCall } from './verification';
import type { Call } from './types';

export type HeuristicDirection = '看多' | '看空' | '中性';

const BULL_KEYWORDS = [
  '底部', '买入', '抄底', '上涨', '反弹', '看好', '机会', '牛市', '突破', '加仓',
  '回升', '修复', '上涨空间', '低估', '成立底', '红盘',
];
const BEAR_KEYWORDS = [
  '顶部', '卖出', '下跌', '风险', '回避', '熊市', '减仓', '告破', '破位', '调整',
  '压力', '套牢', '下跌空间', '高估', '见顶', '绿盘',
];

export interface HeuristicAttitude {
  direction: HeuristicDirection;
  score: number;
  hits: string[];
}

/** 关键词计分的启发式态度；仅供展示参考，不进入正式统计。 */
export function heuristicAttitude(quote: string): HeuristicAttitude {
  let score = 0;
  const hits: string[] = [];
  for (const keyword of BULL_KEYWORDS) {
    if (quote.includes(keyword)) {
      score += 1;
      hits.push(keyword);
    }
  }
  for (const keyword of BEAR_KEYWORDS) {
    if (quote.includes(keyword)) {
      score -= 1;
      hits.push(keyword);
    }
  }
  const direction: HeuristicDirection = score > 0 ? '看多' : score < 0 ? '看空' : '中性';
  return { direction, score, hits };
}

export interface DisplayDirection {
  direction: HeuristicDirection;
  source: 'confirmed' | 'heuristic';
}

/** 已确认语义方向优先；否则回退启发式。 */
export function displayDirection(call: Call, heuristic: HeuristicDirection): DisplayDirection {
  if (isPublicSemanticCall(call) && call.direction !== '中性') {
    return { direction: call.direction, source: 'confirmed' };
  }
  return { direction: heuristic, source: 'heuristic' };
}
