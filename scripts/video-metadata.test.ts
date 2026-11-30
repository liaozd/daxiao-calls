import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { attachVideoMetadata, loadVideoMetadata } from './video-metadata';
import type { Call } from './types';

const call: Call = {
  bv: 'BV1test',
  date: '2026-11-26',
  quote: '测试引文',
  context: '',
  type: '未分类',
  indexLevel: null,
  direction: '中性',
  confidence: 0.3,
  reason: 'test',
};

test('loads video title and duration from monthly transcripts', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'video-metadata-'));
  try {
    fs.writeFileSync(
      path.join(dir, '2026-11.md'),
      '## [2026-11-26 美股反弹的原因](https://www.bilibili.com/video/BV1test)\n\n' +
        '**BV**: BV1test ｜ **发布**: 2026-11-26 ｜ **时长**: 04:21 ｜ **字幕**: ai-zh\n\n口播内容\n',
    );
    const videos = loadVideoMetadata(dir);
    assert.equal(videos.size, 1);
    assert.deepEqual(videos.get('BV1test'), {
      bv: 'BV1test',
      date: '2026-11-26',
      videoTitle: '美股反弹的原因',
      videoDuration: '04:21',
    });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('attaches metadata without changing extracted claims', () => {
  const videos = new Map([
    ['BV1test', { bv: 'BV1test', date: '2026-11-26', videoTitle: '美股反弹的原因', videoDuration: '04:21' }],
  ]);
  const [enriched] = attachVideoMetadata([call], videos);
  assert.equal(enriched.videoTitle, '美股反弹的原因');
  assert.equal(enriched.videoDuration, '04:21');
  assert.equal(enriched.quote, call.quote);
});
