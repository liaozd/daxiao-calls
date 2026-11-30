import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { buildInsights } from './insights';
import { isPublicSemanticCall } from './verification';
import { CLAIM_SCHEMA_VERSION, type Call, type IndexBar, type MetaFile } from './types';

function readJson<T>(file: string, fallback: T): T {
  const full = path.resolve('data', file);
  return fs.existsSync(full) ? (JSON.parse(fs.readFileSync(full, 'utf8')) as T) : fallback;
}

function main() {
  const callsFile = readJson<{ calls: Call[] }>('calls.json', { calls: [] });
  const index = readJson<IndexBar[]>('index.json', []);
  const insights = buildInsights(callsFile.calls, index);
  fs.writeFileSync(
    path.resolve('data/insights.json'),
    JSON.stringify({ ...insights, schemaVersion: CLAIM_SCHEMA_VERSION }, null, 0),
  );
  const metaPath = path.resolve('data/meta.json');
  const meta = readJson<MetaFile>('meta.json', {
    generatedAt: '',
    coverage: '',
    llmUsed: false,
    indexUpdatedAt: null,
  });
  const reviewPath = path.resolve('data/review.jsonl');
  const reviewCalls = fs.existsSync(reviewPath)
    ? fs.readFileSync(reviewPath, 'utf8').split('\n').filter((line) => line.trim()).length
    : 0;
  const semanticCalls = callsFile.calls.filter(isPublicSemanticCall).length;
  const nextMeta: MetaFile = {
    ...meta,
    generatedAt: new Date().toISOString(),
    llmUsed: semanticCalls > 0,
    schemaVersion: CLAIM_SCHEMA_VERSION,
    semanticCalls,
    reviewCalls,
    insightsUpdatedAt: insights.generatedAt,
  };
  fs.writeFileSync(metaPath, JSON.stringify(nextMeta, null, 0));
  console.log(`[insights] years=${insights.years.length} output=data/insights.json`);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  main();
}
