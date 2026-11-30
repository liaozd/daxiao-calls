/** Parse monthly transcript files (YYYY-MM.md) into VideoRecords. */
import fs from 'node:fs';
import path from 'node:path';
import type { VideoRecord } from './types';

const SECTION_RE =
  /^## \[(\d{4}-\d{2}-\d{2}) ([^\]]+)\]\((https?:\/\/[^\s)]+)\)/;

export function parseMonthFile(filePath: string): VideoRecord[] {
  const content = fs.readFileSync(filePath, 'utf8');
  const out: VideoRecord[] = [];
  const sourceFile = path.basename(filePath);
  let cur: VideoRecord | null = null;
  const body: string[] = [];
  const flush = () => {
    if (cur) {
      cur.text = body.join('\n').trim();
      out.push(cur);
    }
  };
  for (const line of content.split('\n')) {
    const m = line.match(SECTION_RE);
    if (m) {
      flush();
      body.length = 0;
      cur = {
        bv: '',
        date: m[1],
        title: m[2],
        duration: '',
        subtitle: '',
        sourceFile,
        text: '',
      };
    } else if (cur) {
      // Metadata line (**BV**: ... ｜ **发布**: ...) — parse fields but keep it
      // out of the transcript text so quotes never contain meta garbage.
      if (!cur.bv && line.includes('**BV**')) {
        const bv = line.match(/\*\*BV\*\*:\s*(BV[0-9A-Za-z]+)/);
        if (bv) cur.bv = bv[1];
        const dur = line.match(/\*\*时长\*\*:\s*([\d:]+)\b/);
        if (dur) cur.duration = dur[1];
        const sub = line.match(/\*\*字幕\*\*:\s*(\S+)/);
        if (sub) cur.subtitle = sub[1];
        continue;
      }
      body.push(line);
    }
  }
  flush();
  return out.filter((v) => v.bv && v.text);
}
