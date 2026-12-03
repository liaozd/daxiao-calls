import assert from 'node:assert/strict';
import test from 'node:test';
import { extractionFingerprint, hashText, isCacheUsable } from './extraction-cache';

test('reuses fingerprint when content and versions are unchanged', () => {
  const a = extractionFingerprint('李大霄说好股票', 'model-a');
  const b = extractionFingerprint('李大霄\n说好股票', 'model-a');
  assert.equal(a.fingerprint, b.fingerprint);
  assert.equal(a.promptVersion, '2026-12-01.1');
  assert.equal(a.schemaVersion, 3);
});

test('invalidates cache when model changes', () => {
  const a = extractionFingerprint('李大霄说好股票', 'model-a');
  const b = extractionFingerprint('李大霄说好股票', 'model-b');
  assert.notEqual(a.fingerprint, b.fingerprint);
  assert.equal(isCacheUsable({ ...a, llm: true }, b), false);
});

test('only a recorded LLM success with matching fingerprint is usable', () => {
  const current = extractionFingerprint('李大霄说好股票', 'model-a');
  assert.equal(isCacheUsable({ ...current, llm: true }, current), true);
  assert.equal(isCacheUsable({ ...current, llm: false }, current), false, '失败的抽取必须重试');
  assert.equal(isCacheUsable(undefined, current), false);
});

test('hashes deterministically', () => {
  assert.equal(hashText('abc'), hashText('abc'));
  assert.notEqual(hashText('abc'), hashText('abd'));
});
