import assert from 'node:assert/strict';
import test from 'node:test';
import { recallCandidates } from './regex-recall';
import type { VideoRecord } from './types';

function video(text: string): VideoRecord {
  return {
    bv: 'BVtest',
    date: '2024-01-01',
    title: 'test',
    duration: '01:00',
    subtitle: 'ai-zh',
    sourceFile: '2024-01.md',
    text,
  };
}

test('recalls a keyword at the start of a short transcript', () => {
  const drafts = recallCandidates(video('李大霄说好股票这是一个测试'));
  assert.equal(drafts.length, 1);
  assert.match(drafts[0].quote, /好股票/);
});

test('merges nearby keyword hits into one candidate window', () => {
  const drafts = recallCandidates(video('好股票和好人好股票'));
  assert.equal(drafts.length, 1);
});
