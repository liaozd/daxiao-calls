import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { hasAnnotatedGold, selectGoldVideos, writeGoldSet } from './gold-sample';
import type { VideoRecord } from './types';

function video(bv: string, date: string, title: string, len: number): VideoRecord {
  return {
    bv,
    date,
    title,
    duration: '03:00',
    subtitle: 'ai-zh',
    sourceFile: `${date.slice(0, 7)}.md`,
    text: '字'.repeat(len),
  };
}

function fixtureVideos(): VideoRecord[] {
  const out: VideoRecord[] = [];
  // 2025-01 高频（40 条）、2025-02 中频（20 条）、2024-06 低频（3 条），含访谈与长文。
  for (let i = 0; i < 40; i += 1) {
    out.push(video(`BVa${i}`, `2025-01-${String((i % 28) + 1).padStart(2, '0')}`, `每日市场点评 ${i}`, 500 + i));
  }
  for (let i = 0; i < 20; i += 1) {
    out.push(video(`BVb${i}`, `2025-02-${String((i % 28) + 1).padStart(2, '0')}`, `对话嘉宾 ${i}`, 800));
  }
  for (let i = 0; i < 3; i += 1) {
    out.push(video(`BVc${i}`, `2024-06-0${i + 1}`, '短线观察', 300));
  }
  out.push(video('BVlong', '2025-01-20', '超长复盘', 9000));
  return out;
}

test('selection is deterministic, stratified and reaches the target', () => {
  const videos = fixtureVideos();
  const a = selectGoldVideos(videos, 30);
  const b = selectGoldVideos(videos, 30);
  assert.deepEqual(a, b);
  assert.equal(a.length >= 30, true);
  const strata = a.flatMap((v) => v.strata).join('|');
  assert.match(strata, /高频月 2025-01/);
  assert.match(strata, /低频月 2024-06/);
  assert.match(strata, /长转录/);
  assert.match(strata, /访谈型/);
  assert.ok(a.some((v) => v.bv === 'BVlong'));
});

test('writeGoldSet creates templates and transcripts; gate follows annotated flag', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'daxiao-gold-'));
  const videos = fixtureVideos();
  const selected = selectGoldVideos(videos, 12);
  writeGoldSet(dir, selected, videos);
  assert.ok(fs.existsSync(path.join(dir, 'index.json')));
  assert.equal(hasAnnotatedGold(dir), false);
  const first = path.join(dir, 'templates', `${selected[0].bv}.json`);
  const template = JSON.parse(fs.readFileSync(first, 'utf8'));
  assert.equal(template.annotated, false);
  fs.writeFileSync(first, JSON.stringify({ ...template, annotated: true }));
  assert.equal(hasAnnotatedGold(dir), true);
  assert.ok(fs.readFileSync(path.join(dir, 'transcripts', `${selected[0].bv}.txt`), 'utf8').length > 0);
});
