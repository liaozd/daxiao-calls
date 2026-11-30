/** Regex recall: find candidate call sentences in transcript text. */
import type { VideoRecord } from './types';

export interface CallDraft {
  bv: string;
  date: string;
  quote: string; // candidate window text (verbatim)
  context: string;
}

// Signature keywords + numeric index points ("4000点").
const KEYWORD_RE =
  /地球顶|婴儿底|钻石底|政策底|历史底|大顶|大底|牛市|熊市|做空|做好人|好股票|得好报|黄金坑/g;

const POINT_RE = /\d{3,5}点/g;

const WINDOW = 160; // chars of context on each side
const MERGE_DISTANCE = 240;

/** Recall candidates from one video. Adjacent matches are merged. */
export function recallCandidates(video: VideoRecord): CallDraft[] {
  const text = video.text.replace(/\n+/g, '');
  const hits: Array<{ start: number; end: number }> = [];
  for (const re of [KEYWORD_RE, POINT_RE]) {
    re.lastIndex = 0;
    let m: RegExpExecArray | null;
    while ((m = re.exec(text))) {
      hits.push({ start: m.index, end: m.index + m[0].length });
    }
  }
  hits.sort((a, b) => a.start - b.start);
  const drafts: CallDraft[] = [];
  let lastEnd = -1;
  for (const h of hits) {
    if (lastEnd >= 0 && h.start - lastEnd < MERGE_DISTANCE) continue; // merge nearby hits into one window
    lastEnd = h.end;
    const s = Math.max(0, h.start - WINDOW);
    const e = Math.min(text.length, h.end + WINDOW);
    const quote = text.slice(s, e);
    drafts.push({
      bv: video.bv,
      date: video.date,
      quote,
      context: '',
    });
  }
  return drafts;
}
