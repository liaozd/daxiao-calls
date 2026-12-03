import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { runExtract } from './extract';

const cfg = { baseUrl: 'https://example.invalid', apiKey: 'test', model: 'test' };

const MONTH_FIXTURE = `---
up: 李大霄
mid: "2137589551"
---
## [2025-01-02 测试视频A](https://www.bilibili.com/video/BVA)
**BV**: BVA ｜ **发布**: 2025-01-02 ｜ **时长**: 03:00 ｜ **字幕**: ai-zh ｜ [原始出处](https://b23.tv/BVA)
李大霄说市场见底了
## [2025-01-03 测试视频B](https://www.bilibili.com/video/BVB)
**BV**: BVB ｜ **发布**: 2025-01-03 ｜ **时长**: 03:00 ｜ **字幕**: ai-zh ｜ [原始出处](https://b23.tv/BVB)
不要追高到地球顶
`;

function claim(quote: string, direction: string, level: number | null) {
  return {
    quote,
    corrected: null,
    type: level != null ? '点位' : '顶底',
    indexLevel: level,
    side: level != null ? '向下' : null,
    direction,
    confidence: 0.9,
    reason: '明确表达',
    speaker: '李大霄',
    claimStatus: 'confirmed',
    subject: '上证指数',
    horizon: '中期',
    condition: null,
    certainty: '高',
    isRecap: false,
    supersedes: null,
  };
}

function makeFetch(failB = false): typeof fetch {
  return (async (_url: unknown, init: unknown) => {
    const body = JSON.parse((init as { body: string }).body) as {
      messages: Array<{ content: string }>;
    };
    // messages[1] is always the original user prompt (repair adds two more).
    const user = body.messages[1].content;
    const content = user.includes('地球顶')
      ? failB
        ? 'not json'
        : JSON.stringify([claim('不要追高到地球顶', '看空', null)])
      : JSON.stringify([claim('市场见底了', '看多', null)]);
    return new Response(JSON.stringify({ choices: [{ message: { content } }] }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });
  }) as typeof fetch;
}

function fixture(): { dataDir: string; transcriptsDir: string; snapshot: () => string } {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'daxiao-extract-'));
  const transcriptsDir = path.join(root, 'transcripts');
  fs.mkdirSync(transcriptsDir);
  fs.writeFileSync(path.join(transcriptsDir, '2025-01.md'), MONTH_FIXTURE);
  fs.writeFileSync(path.join(transcriptsDir, 'manifest.jsonl'), '{"bv":"BVOld","crawler":"state"}\n');
  const dataDir = path.join(root, 'data');
  fs.mkdirSync(path.join(dataDir, 'extracted'), { recursive: true });
  const snapshot = () =>
    fs
      .readdirSync(transcriptsDir)
      .sort()
      .map((f) => `${f}:${fs.readFileSync(path.join(transcriptsDir, f), 'utf8')}`)
      .join('|');
  return { dataDir, transcriptsDir, snapshot };
}

test('LLM-only run writes calls and never touches the transcripts dir', async () => {
  const f = fixture();
  const before = f.snapshot();
  const r = await runExtract({
    dataDir: f.dataDir,
    transcriptsDir: f.transcriptsDir,
    config: cfg,
    fetchImpl: makeFetch(),
  });
  assert.equal(r.totalVideos, 2);
  assert.equal(r.processed, 2);
  assert.equal(r.failed, 0);
  assert.equal(r.llmUsed, true);
  assert.equal(f.snapshot(), before, 'data/transcripts（含爬虫 manifest）必须只读');

  const callsFile = JSON.parse(
    fs.readFileSync(path.join(f.dataDir, 'calls.json'), 'utf8'),
  ) as { schemaVersion: number; calls: Array<{ bv: string; canonicalClaimKey: string | null }> };
  assert.equal(callsFile.schemaVersion, 3);
  assert.equal(callsFile.calls.length, 2);

  const manifest = fs
    .readFileSync(path.join(f.dataDir, 'manifest.jsonl'), 'utf8')
    .trim()
    .split('\n');
  assert.equal(manifest.length, 2);
  assert.ok(manifest.every((line) => JSON.parse(line).llm === true));

  const second = await runExtract({
    dataDir: f.dataDir,
    transcriptsDir: f.transcriptsDir,
    config: cfg,
    fetchImpl: makeFetch(),
  });
  assert.equal(second.processed, 0, '版本未变时复用缓存');
});

test('missing credentials abort without writing data', async () => {
  const f = fixture();
  await assert.rejects(
    runExtract({ dataDir: f.dataDir, transcriptsDir: f.transcriptsDir, config: null }),
    /LLM 未配置/,
  );
  assert.equal(fs.existsSync(path.join(f.dataDir, 'calls.json')), false);
  assert.equal(fs.existsSync(path.join(f.dataDir, 'manifest.jsonl')), false);
});

test('failed video is not cached and is retried next run', async () => {
  const f = fixture();
  const r = await runExtract({
    dataDir: f.dataDir,
    transcriptsDir: f.transcriptsDir,
    config: cfg,
    fetchImpl: makeFetch(true),
  });
  assert.equal(r.processed, 1);
  assert.equal(r.failed, 1);
  const manifest = fs
    .readFileSync(path.join(f.dataDir, 'manifest.jsonl'), 'utf8')
    .trim()
    .split('\n');
  assert.equal(manifest.length, 1);
  assert.equal(JSON.parse(manifest[0]).bv, 'BVA');

  const retry = await runExtract({
    dataDir: f.dataDir,
    transcriptsDir: f.transcriptsDir,
    config: cfg,
    fetchImpl: makeFetch(false),
  });
  assert.equal(retry.processed, 1, '失败视频下次运行自动重抽');
});

test('limit caps freshly processed videos for piloting', async () => {
  const f = fixture();
  const r = await runExtract({
    dataDir: f.dataDir,
    transcriptsDir: f.transcriptsDir,
    config: cfg,
    fetchImpl: makeFetch(),
    limit: 1,
  });
  assert.equal(r.processed, 1);
});
