/** `npm run update`: extract -> fetch index -> meta -> git commit/push. */
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { runExtract } from './extract';
import { readLlmConfig } from './llm-extract';
import { hasAnnotatedGold } from './gold-sample';
import { buildInsights } from './insights';
import { summarizeYear } from './insight-summary';
import { isPublicSemanticCall } from './verification';
import {
  CLAIM_SCHEMA_VERSION,
  type Call,
  type IndexBar,
  type MetaFile,
} from './types';

const DATA_DIR = path.resolve('data');
const args = process.argv.slice(2);
const force = args.includes('--force');
const noPush = args.includes('--no-push');
const noCommit = args.includes('--no-commit');
const skipGate = args.includes('--skip-gate');

function transcriptsDir(): string {
  return process.env.TRANSCRIPTS_DIR || path.resolve('data/transcripts');
}

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

/** Coverage string from the transcripts file list, e.g. "2022-05 → 2026-11". */
function coverage(): string {
  const dir = transcriptsDir();
  const files = fs
    .readdirSync(dir)
    .filter((f) => /^\d{4}-\d{2}\.md$/.test(f))
    .sort();
  if (files.length === 0) return 'unknown';
  return `${files[0].replace('.md', '')} → ${files.at(-1)!.replace('.md', '')}`;
}

async function main() {
  if (!skipGate && !hasAnnotatedGold(path.resolve(process.env.GOLD_DIR || path.join(DATA_DIR, 'gold')))) {
    throw new Error(
      '金标标注未完成，阻断全量重抽：先 `npm run gold` 生成清单、完成 data/gold/templates 标注并 `npm run eval` 验证；' +
        '试点可用 `npm run extract -- --limit 150`；确需越过门槛用 --skip-gate。',
    );
  }
  const t0 = Date.now();
  const r = await runExtract({ force });

  // Index bars are public data; acquisition happens in the maintainer-private repo.
  const indexPath = path.join(DATA_DIR, 'index.json');
  if (!fs.existsSync(indexPath)) {
    throw new Error('缺少 data/index.json：请先由维护者完成私有指数采集并提交数据。');
  }
  const index: IndexBar[] = JSON.parse(fs.readFileSync(indexPath, 'utf8'));
  const calls: Call[] = JSON.parse(
    fs.readFileSync(path.join(DATA_DIR, 'calls.json'), 'utf8'),
  ).calls;

  const insights = buildInsights(calls, index);
  const llmConfig = readLlmConfig();
  if (llmConfig) {
    for (const year of insights.years) {
      year.summary = await summarizeYear(year, llmConfig);
    }
  }
  fs.writeFileSync(
    path.join(DATA_DIR, 'insights.json'),
    JSON.stringify(insights, null, 0),
  );

  const reviewPath = path.join(DATA_DIR, 'review.jsonl');
  const reviewCalls = fs.existsSync(reviewPath)
    ? fs.readFileSync(reviewPath, 'utf8').split('\n').filter((line) => line.trim()).length
    : 0;
  const semanticCalls = calls.filter(isPublicSemanticCall).length;
  const meta: MetaFile = {
    generatedAt: new Date().toISOString(),
    coverage: coverage(),
    llmUsed: semanticCalls > 0,
    indexUpdatedAt: index.at(-1)?.date ?? null,
    schemaVersion: CLAIM_SCHEMA_VERSION,
    semanticCalls,
    reviewCalls,
    insightsUpdatedAt: insights.generatedAt,
    extraction: 'llm-only',
  };
  fs.writeFileSync(
    path.join(DATA_DIR, 'meta.json'),
    JSON.stringify(meta, null, 0),
  );
  console.log(
    `[update] videos=${r.totalVideos} processed=${r.processed} failed=${r.failed} calls=${r.calls} semantic=${meta.semanticCalls} review=${meta.reviewCalls} llm=${meta.llmUsed} index=bars:${index.length}`,
  );
  console.log(`[update] took ${Date.now() - t0}ms`);

  if (noCommit) {
    console.log('[update] --no-commit: skip git steps');
    return;
  }
  const git = (a: string[], quiet = false) => {
    const q = spawnSync('git', a, { stdio: quiet ? 'pipe' : 'inherit' });
    return q.status === 0;
  };
  git(['add', 'data/calls.json', 'data/index.json', 'data/meta.json', 'data/insights.json'], true);
  const staged = spawnSync('git', ['diff', '--cached', '--quiet'], { stdio: 'pipe' });
  if (staged.status === 0) {
    console.log('[update] nothing to commit');
    return;
  }
  if (!git(['commit', '-m', `data: 更新至 ${today()}`])) {
    console.error('[update] git commit failed');
    process.exit(1);
  }
  if (noPush) {
    console.log('[update] --no-push: committed locally, not pushed');
    return;
  }
  if (!git(['push'])) {
    console.error('[update] git push failed');
    process.exit(1);
  }
  console.log('[update] pushed; EdgeOne will auto-build');
}

main().catch((e) => {
  console.error('[update] failed:', e);
  process.exit(1);
});
