/**
 * Astro 参考渲染生成器（unify-django-app task 1.3）。
 *
 * 用合成数据集构建 Astro 站（有数据 + 空态两套），把每页的可见文本与内嵌
 * JSON 载荷规范化后落盘 backend/tests/fixtures/parity/render/。
 * Python 侧迁移后按同一路径渲染并与之比对。
 */
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { buildInsights } from '../insights';
import { CLAIM_SCHEMA_VERSION, type Call, type IndexBar } from '../types';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '../..');
const PARITY = path.join(ROOT, 'backend/tests/fixtures/parity');
const DATASET = path.join(PARITY, 'dataset');
const RENDER = path.join(PARITY, 'render');

const FIXED_NOW = '2026-12-11T00:00:00.000Z';

function writeInsights(dataDir: string, calls: Call[], index: IndexBar[]): void {
  const insights = buildInsights(calls, index, FIXED_NOW);
  fs.writeFileSync(
    path.join(dataDir, 'insights.json'),
    JSON.stringify({ ...insights, schemaVersion: CLAIM_SCHEMA_VERSION }),
  );
}

function prepareWithData(): void {
  writeInsights(
    DATASET,
    (JSON.parse(fs.readFileSync(path.join(DATASET, 'calls.json'), 'utf8')) as CallsFile).calls,
    JSON.parse(fs.readFileSync(path.join(DATASET, 'index.json'), 'utf8')) as IndexBar[],
  );
}

function prepareEmpty(): string {
  const dir = path.join(PARITY, 'dataset-empty');
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(
    path.join(dir, 'calls.json'),
    JSON.stringify({ generatedAt: FIXED_NOW, schemaVersion: CLAIM_SCHEMA_VERSION, videoCount: 0, calls: [] }),
  );
  fs.writeFileSync(path.join(dir, 'index.json'), '[]');
  fs.writeFileSync(
    path.join(dir, 'meta.json'),
    JSON.stringify({ generatedAt: FIXED_NOW, coverage: '', llmUsed: false, indexUpdatedAt: null }),
  );
  writeInsights(dir, [], []);
  return dir;
}

function astroBuild(siteDataDir: string, outDir: string): void {
  const result = spawnSync(
    path.join(ROOT, 'node_modules/.bin/astro'),
    ['build', '--outDir', outDir],
    {
      cwd: ROOT,
      env: { ...process.env, SITE_DATA_DIR: siteDataDir },
      stdio: 'pipe',
      encoding: 'utf8',
    },
  );
  if (result.status !== 0) {
    console.error(result.stdout, result.stderr);
    throw new Error(`astro build failed for ${siteDataDir}`);
  }
}

// ---------------------------------------------------------------- 规范化

const ENTITIES: Record<string, string> = {
  '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&apos;': "'", '&#39;': "'",
  '&#x27;': "'", '&nbsp;': ' ', '&#160;': ' ',
};

function textDump(html: string): string {
  return html
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/<script[\s\S]*?<\/script>/gi, '')
    .replace(/<style[\s\S]*?<\/style>/gi, '')
    .replace(/<[^>]+>/g, '\n')
    .replace(/&#(\d+);/g, (_, code) => String.fromCodePoint(Number(code)))
    .replace(/&[a-z]+;/gi, (m) => ENTITIES[m.toLowerCase()] ?? m)
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .join('\n');
}

function extractPayloads(html: string): Record<string, unknown> {
  const payloads: Record<string, unknown> = {};
  const re = /<script type="application\/json" id="([^"]+)"[^>]*>([\s\S]*?)<\/script>/g;
  for (const match of html.matchAll(re)) {
    payloads[match[1]] = JSON.parse(match[2]);
  }
  return payloads;
}

function collectPages(dist: string): Array<{ path: string; text: string; payloads: Record<string, unknown> }> {
  const pages: Array<{ path: string; text: string; payloads: Record<string, unknown> }> = [];
  const walk = (dir: string, rel: string): void => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const full = path.join(dir, entry.name);
      const relPath = path.posix.join(rel, entry.name);
      if (entry.isDirectory()) {
        walk(full, relPath);
      } else if (entry.name === 'index.html') {
        const html = fs.readFileSync(full, 'utf8');
        const pagePath = rel === '' ? '/' : `/${rel}/`;
        pages.push({ path: pagePath, text: textDump(html), payloads: extractPayloads(html) });
      }
    }
  };
  walk(dist, '');
  return pages;
}

async function main(): Promise<void> {
  fs.rmSync(RENDER, { recursive: true, force: true });
  fs.mkdirSync(RENDER, { recursive: true });

  prepareWithData();
  const emptyDir = prepareEmpty();

  const tmpRoot = fs.mkdtempSync('/tmp/daxiao-ref-');
  const distData = path.join(tmpRoot, 'dist-data');
  const distEmpty = path.join(tmpRoot, 'dist-empty');
  astroBuild(DATASET, distData);
  astroBuild(emptyDir, distEmpty);

  const withData = collectPages(distData);
  const empty = collectPages(distEmpty);
  fs.writeFileSync(path.join(RENDER, 'with-data.json'), JSON.stringify({ pages: withData }, null, 1));
  fs.writeFileSync(path.join(RENDER, 'empty.json'), JSON.stringify({ pages: empty }, null, 1));

  const cardCount = withData.filter((p) => p.path.startsWith('/cards/')).length;
  const yearCount = withData.filter((p) => /^\/report\/\d{4}\/$/.test(p.path)).length;
  console.log(
    `[make-reference] with-data=${withData.length} pages (cards=${cardCount}, years=${yearCount}), empty=${empty.length} pages → ${RENDER}`,
  );
  fs.rmSync(tmpRoot, { recursive: true, force: true });
}

main().catch((e) => {
  console.error('[make-reference] failed:', e);
  process.exit(1);
});
