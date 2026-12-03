import assert from 'node:assert/strict';
import test from 'node:test';
import { chunkTranscript, llmExtractVideo, CHUNK_LIMIT, CHUNK_OVERLAP } from './llm-extract';
import type { VideoRecord } from './types';

const cfg = { baseUrl: 'https://example.invalid', apiKey: 'test', model: 'test' };

function video(text: string): VideoRecord {
  return {
    bv: 'BVtest',
    date: '2024-09-18',
    title: '测试视频',
    duration: '03:00',
    subtitle: 'ai-zh',
    sourceFile: '2024-09.md',
    text,
  };
}

function response(text: string): Response {
  return new Response(JSON.stringify({ choices: [{ message: { content: text } }] }), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  });
}

function claim(quote: string) {
  return {
    quote,
    corrected: null,
    type: '顶底',
    indexLevel: null,
    side: null,
    direction: '看多',
    confidence: 0.9,
    reason: '明确看好',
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

test('repairs one malformed JSON response', async () => {
  let calls = 0;
  const fetchImpl = (async () => {
    calls++;
    return response(
      calls === 1 ? 'not json' : JSON.stringify([claim('我看好上证指数')]),
    );
  }) as typeof fetch;
  const result = await llmExtractVideo(video('李大霄说我看好上证指数'), cfg, fetchImpl);
  assert.equal(calls, 2);
  assert.equal(result?.calls.length, 1);
  assert.equal(result?.calls[0].claimStatus, 'confirmed');
});

test('empty array means no claims', async () => {
  const fetchImpl = (async () => response('[]')) as typeof fetch;
  const result = await llmExtractVideo(video('今天不聊行情'), cfg, fetchImpl);
  assert.equal(result?.calls.length, 0);
  assert.equal(result?.rejected.length, 0);
});

test('http failure yields null so the video is retried', async () => {
  const fetchImpl = (async () => new Response('boom', { status: 500 })) as typeof fetch;
  const result = await llmExtractVideo(video('李大霄说我看好上证指数'), cfg, fetchImpl);
  assert.equal(result, null);
});

test('chunkTranscript windows long text with overlap', () => {
  const text = '市'.repeat(CHUNK_LIMIT + 300);
  const chunks = chunkTranscript(text);
  assert.equal(chunks.length, 2);
  assert.equal(chunks[0].offset, 0);
  assert.equal(chunks[1].offset, CHUNK_LIMIT - CHUNK_OVERLAP);
  assert.equal(chunks.at(-1)!.text.length, text.length - chunks[1].offset);
});

test('overlapping chunk duplicates are deduped by absolute offset', async () => {
  const quote = '乙丙丁戊己庚辛壬癸';
  const text = '甲'.repeat(7850) + quote + '甲'.repeat(450);
  let requests = 0;
  const fetchImpl = (async () => {
    requests++;
    return response(JSON.stringify([claim(quote)]));
  }) as typeof fetch;
  const result = await llmExtractVideo(video(text), cfg, fetchImpl);
  assert.equal(requests, 2);
  assert.equal(result?.calls.length, 1, '重叠区同一起点的观点不得重复入库');
  assert.equal(result?.calls[0].quoteStart, 7850);
});
