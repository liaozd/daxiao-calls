/** Gold-set sampler: stratified selection of videos for manual annotation. */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseMonthFile } from './parse-md';
import type { VideoRecord } from './types';

export interface GoldVideo {
  bv: string;
  date: string;
  title: string;
  month: string;
  textLength: number;
  strata: string[];
}

export interface GoldIndex {
  generatedAt: string;
  target: number;
  videos: GoldVideo[];
}

const INTERVIEW_RE = /采访|对话|访谈|直播|连麦|问答/;

export function transcriptsDir(): string {
  const d = process.env.TRANSCRIPTS_DIR || path.resolve('data/transcripts');
  if (!fs.existsSync(d)) throw new Error(`transcripts dir not found: ${d}`);
  return d;
}

export function loadAllVideos(dir: string): VideoRecord[] {
  const out: VideoRecord[] = [];
  for (const f of fs.readdirSync(dir).filter((n) => /^\d{4}-\d{2}\.md$/.test(n)).sort()) {
    out.push(...parseMonthFile(path.join(dir, f)));
  }
  return out;
}

/** Evenly spaced pick of up to n items from a date-sorted list. */
function spaced<T>(list: T[], n: number): T[] {
  if (list.length <= n) return [...list];
  const out: T[] = [];
  const step = list.length / n;
  for (let i = 0; i < n; i += 1) out.push(list[Math.floor(i * step)]);
  return out;
}

export function selectGoldVideos(videos: VideoRecord[], target = 40): GoldVideo[] {
  const byMonth = new Map<string, VideoRecord[]>();
  for (const v of videos) {
    const month = v.date.slice(0, 7);
    byMonth.set(month, [...(byMonth.get(month) ?? []), v]);
  }
  const months = [...byMonth.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
  const picked = new Map<string, GoldVideo>();
  const add = (v: VideoRecord, stratum: string) => {
    const existing = picked.get(v.bv);
    if (existing) {
      if (!existing.strata.includes(stratum)) existing.strata.push(stratum);
      return;
    }
    picked.set(v.bv, {
      bv: v.bv,
      date: v.date,
      title: v.title,
      month: v.date.slice(0, 7),
      textLength: v.text.length,
      strata: [stratum],
    });
  };

  const half = Math.floor(months.length / 2);
  const highN = Math.min(3, Math.max(1, half));
  const lowN = Math.min(3, months.length - highN);
  const highMonths = months.slice(0, highN);
  const lowMonths = months.slice(months.length - lowN);
  for (const [month, list] of highMonths) {
    for (const v of spaced(list, 8)) add(v, `高频月 ${month}`);
  }
  for (const [month, list] of lowMonths) {
    if (highMonths.some(([m]) => m === month)) continue;
    for (const v of spaced(list, 4)) add(v, `低频月 ${month}`);
  }
  for (const v of [...videos].sort((a, b) => b.text.length - a.text.length).slice(0, 10)) {
    add(v, '长转录');
  }
  const interviews = videos.filter((v) => INTERVIEW_RE.test(v.title));
  for (const v of spaced(interviews, 8)) add(v, '访谈型');
  let round = 0;
  while (picked.size < target) {
    let grew = false;
    for (const [, list] of months) {
      const v = list[round % list.length];
      if (v && !picked.has(v.bv)) {
        add(v, '轮询补齐');
        grew = true;
        if (picked.size >= target) break;
      }
    }
    round += 1;
    if (!grew && round > 200) break;
  }
  return [...picked.values()].sort((a, b) => a.date.localeCompare(b.date));
}

export function writeGoldSet(goldDir: string, videos: GoldVideo[], sourceVideos: VideoRecord[]): void {
  fs.mkdirSync(path.join(goldDir, 'templates'), { recursive: true });
  fs.mkdirSync(path.join(goldDir, 'transcripts'), { recursive: true });
  const index: GoldIndex = { generatedAt: new Date().toISOString(), target: 40, videos };
  fs.writeFileSync(path.join(goldDir, 'index.json'), JSON.stringify(index, null, 2));
  const byBv = new Map(sourceVideos.map((v) => [v.bv, v]));
  for (const g of videos) {
    const templatePath = path.join(goldDir, 'templates', `${g.bv}.json`);
    if (!fs.existsSync(templatePath)) {
      fs.writeFileSync(
        templatePath,
        JSON.stringify(
          {
            bv: g.bv,
            date: g.date,
            title: g.title,
            annotated: false,
            claims: [],
          },
          null,
          2,
        ),
      );
    }
    const source = byBv.get(g.bv);
    if (source) {
      fs.writeFileSync(path.join(goldDir, 'transcripts', `${g.bv}.txt`), source.text);
    }
  }
}

export function hasAnnotatedGold(goldDir: string): boolean {
  const dir = path.join(goldDir, 'templates');
  if (!fs.existsSync(dir)) return false;
  return fs
    .readdirSync(dir)
    .filter((f) => f.endsWith('.json'))
    .some((f) => {
      try {
        return JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')).annotated === true;
      } catch {
        return false;
      }
    });
}

// CLI entry: `tsx scripts/gold-sample.ts [--target 40]`
if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const argv = process.argv.slice(2);
  const targetIdx = argv.indexOf('--target');
  const target = targetIdx >= 0 ? Number(argv[targetIdx + 1]) : 40;
  const dir = transcriptsDir();
  const videos = loadAllVideos(dir);
  const selected = selectGoldVideos(videos, target);
  const goldDir = path.resolve(process.env.GOLD_DIR || path.join('data', 'gold'));
  writeGoldSet(goldDir, selected, videos);
  console.log(`[gold] 选出 ${selected.length} / ${videos.length} 个视频 → ${goldDir}`);
}
