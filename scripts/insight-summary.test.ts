import assert from 'node:assert/strict';
import test from 'node:test';
import { buildInsights, type YearInsight } from './insights';
import { summarizeYear } from './insight-summary';
import { CLAIM_SCHEMA_VERSION, type Call, type IndexBar } from './types';

const call: Call = {
  bv: 'BV1',
  date: '2024-01-01',
  quote: '我看好上证指数',
  context: '',
  type: '顶底',
  indexLevel: null,
  direction: '看多',
  confidence: 0.9,
  reason: 'test',
  schemaVersion: CLAIM_SCHEMA_VERSION,
  speaker: '李大霄',
  claimStatus: 'confirmed',
  subject: '上证指数',
  horizon: '中期',
  condition: null,
  certainty: '高',
  canonicalClaimKey: null,
  extraction: {
    mode: 'llm',
    model: 'test',
    promptVersion: 'test',
    schemaVersion: CLAIM_SCHEMA_VERSION,
    validatedAt: '2026-11-29T00:00:00Z',
  },
};
const index: IndexBar[] = Array.from({ length: 120 }, (_, i) => {
  const date = new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10);
  return { date, open: 3000, high: 3000, low: 3000, close: 3000 + i };
});
const year: YearInsight = buildInsights([call], index).years[0];
const cfg = { baseUrl: 'https://example.invalid', apiKey: 'test', model: 'test' };

function response(text: string): Response {
  return new Response(JSON.stringify({ choices: [{ message: { content: text } }] }), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  });
}

test('accepts a summary that only cites known cases', async () => {
  const id = year.cases[0].id;
  const fetchImpl = (async () => response(`本年观点可回溯至 [case:${id}]。`)) as typeof fetch;
  assert.match(await summarizeYear(year, cfg, fetchImpl), /本年观点/);
});

test('falls back when summary cites an unknown case', async () => {
  const fetchImpl = (async () => response('虚构结论 [case:not-real]。')) as typeof fetch;
  assert.equal(await summarizeYear(year, cfg, fetchImpl), year.summary);
});

test('falls back when summary makes claims without citing a case', async () => {
  const fetchImpl = (async () => response('本年观点表现稳健。')) as typeof fetch;
  assert.equal(await summarizeYear(year, cfg, fetchImpl), year.summary);
});

test('falls back when the summary service fails', async () => {
  const fetchImpl = (async () => {
    throw new Error('network down');
  }) as typeof fetch;
  assert.equal(await summarizeYear(year, cfg, fetchImpl), year.summary);
});
