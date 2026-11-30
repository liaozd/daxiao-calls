import assert from 'node:assert/strict';
import test from 'node:test';
import { extractionFingerprint, hashText, isCacheUsable } from './extraction-cache';

test('reuses fingerprint when content and versions are unchanged', () => {
  const a = extractionFingerprint('李大霄说好股票', 'model-a');
  const b = extractionFingerprint('李大霄\n说好股票', 'model-a');
  assert.equal(a.fingerprint, b.fingerprint);
  assert.equal(a.promptVersion, b.promptVersion);
  assert.equal(a.schemaVersion, 2);
});

test('invalidates cache when model changes', () => {
  const a = extractionFingerprint('李大霄说好股票', 'model-a');
  const b = extractionFingerprint('李大霄说好股票', 'model-b');
  assert.notEqual(a.fingerprint, b.fingerprint);
  assert.equal(isCacheUsable({ ...a, llm: true }, b, true), false);
});

test('reuses successful LLM cache but retries a cached LLM failure', () => {
  const current = extractionFingerprint('李大霄说好股票', 'model-a');
  assert.equal(isCacheUsable({ ...current, llm: true }, current, true), true);
  assert.equal(isCacheUsable({ ...current, llm: false }, current, true), false);
});

test('no-key runs preserve same-version LLM cache instead of replacing it with regex fallback', () => {
  const llm = { ...extractionFingerprint('李大霄说好股票', 'model-a'), llm: true };
  const noKey = extractionFingerprint('李大霄说好股票', 'regex');
  assert.equal(isCacheUsable(llm, noKey, false), true);
  assert.equal(isCacheUsable({ ...llm, promptVersion: 'older' }, noKey, false), false);
  assert.equal(isCacheUsable({ ...llm, schemaVersion: 1 }, noKey, false), false);
});

test('hashes deterministically', () => {
  assert.equal(hashText('abc'), hashText('abc'));
  assert.notEqual(hashText('abc'), hashText('abd'));
});
