import assert from 'node:assert/strict';
import test from 'node:test';
import { llmExtract } from './llm-extract';
import type { CallDraft } from './regex-recall';

const draft: CallDraft = {
  bv: 'BVtest',
  date: '2024-09-18',
  quote: '李大霄说我看好上证指数',
  context: '',
};
const cfg = { baseUrl: 'https://example.invalid', apiKey: 'test', model: 'test' };

function response(text: string): Response {
  return new Response(JSON.stringify({ choices: [{ message: { content: text } }] }), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  });
}

test('repairs one malformed JSON response', async () => {
  let calls = 0;
  const fetchImpl = (async () => {
    calls++;
    return response(
      calls === 1
        ? 'not json'
        : JSON.stringify([
            {
              id: 0,
              quote: '我看好上证指数',
              type: '顶底',
              indexLevel: null,
              direction: '看多',
              confidence: 0.9,
              reason: '明确看好',
              speaker: '李大霄',
              claimStatus: 'confirmed',
              subject: '上证指数',
              horizon: '中期',
              condition: null,
              certainty: '高',
              canonicalClaimKey: '上证-看多',
            },
          ]),
    );
  }) as typeof fetch;
  const result = await llmExtract([draft], cfg, fetchImpl);
  assert.equal(calls, 2);
  assert.equal(result?.calls.length, 1);
  assert.equal(result?.calls[0].claimStatus, 'confirmed');
});
