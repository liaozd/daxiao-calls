/** Extraction orchestrator: incremental LLM-only by BV, aggregates data/calls.json. */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseMonthFile } from './parse-md';
import { llmExtractVideo, readLlmConfig, type LlmConfig } from './llm-extract';
import { extractionFingerprint, isCacheUsable, type ExtractionFingerprint } from './extraction-cache';
import { attachVideoMetadata, loadVideoMetadata } from './video-metadata';
import { backfillClaimRelations } from './claim-key';
import type { RejectedLlmCall } from './claim-validation';
import {
  CLAIM_SCHEMA_VERSION,
  EXTRACTION_PROMPT_VERSION,
  type Call,
  type CallsFile,
} from './types';

interface ManifestEntry {
  bv: string;
  processedAt: string;
  llm: boolean;
  fingerprint?: string;
  transcriptHash?: string;
  promptVersion?: string;
  schemaVersion?: number;
  model?: string;
}

interface ExtractedFile {
  bv: string;
  date: string;
  calls: Call[];
  rejected?: RejectedLlmCall[];
  extraction?: ExtractionFingerprint;
}

export interface ExtractDirs {
  dataDir?: string;
  transcriptsDir?: string;
}

function dirs(opts: ExtractDirs = {}) {
  const dataDir = opts.dataDir || path.resolve('data');
  return {
    dataDir,
    extractedDir: path.join(dataDir, 'extracted'),
    manifest: path.join(dataDir, 'manifest.jsonl'),
    reviewQueue: path.join(dataDir, 'review.jsonl'),
    transcriptsDir:
      opts.transcriptsDir || process.env.TRANSCRIPTS_DIR || path.resolve('data/transcripts'),
  };
}

function resolveTranscripts(dir: string): string {
  if (!fs.existsSync(dir)) {
    throw new Error(`transcripts dir not found: ${dir} (set TRANSCRIPTS_DIR)`);
  }
  return dir;
}

function loadManifest(file: string): Map<string, ManifestEntry> {
  const map = new Map<string, ManifestEntry>();
  if (!fs.existsSync(file)) return map;
  for (const line of fs.readFileSync(file, 'utf8').split('\n')) {
    if (!line.trim()) continue;
    const e = JSON.parse(line);
    map.set(e.bv, e);
  }
  return map;
}

export interface ExtractResult {
  totalVideos: number;
  processed: number;
  failed: number;
  calls: number;
  llmUsed: boolean;
}

/** Run incremental LLM-only extraction; without credentials it throws and writes nothing. */
export async function runExtract(opts?: {
  force?: boolean;
  limit?: number;
  fetchImpl?: typeof fetch;
  config?: LlmConfig | null;
} & ExtractDirs): Promise<ExtractResult> {
  const d = dirs(opts);
  const dir = resolveTranscripts(d.transcriptsDir);
  const cfg = opts?.config !== undefined ? opts.config : readLlmConfig();
  if (!cfg) {
    throw new Error(
      'LLM 未配置：请在 .env 设置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL。正则召回已退役，无凭据不产出数据。',
    );
  }
  if (opts?.force) {
    fs.rmSync(d.extractedDir, { recursive: true, force: true });
    fs.rmSync(d.manifest, { force: true });
  }
  fs.mkdirSync(d.extractedDir, { recursive: true });
  const manifest = loadManifest(d.manifest);
  const files = fs
    .readdirSync(dir)
    .filter((f) => /^\d{4}-\d{2}\.md$/.test(f))
    .sort();
  let processed = 0;
  let failed = 0;
  for (const f of files) {
    for (const video of parseMonthFile(path.join(dir, f))) {
      const fingerprint = extractionFingerprint(video.text, cfg.model);
      if (
        isCacheUsable(manifest.get(video.bv), fingerprint) &&
        fs.existsSync(path.join(d.extractedDir, `${video.bv}.json`))
      ) {
        continue;
      }
      if (opts?.limit != null && processed + failed >= opts.limit) {
        return finish(d, files, dir, processed, failed);
      }
      const out = await llmExtractVideo(video, cfg, opts?.fetchImpl ?? fetch);
      if (!out) {
        failed += 1;
        console.error(`[extract] LLM 失败，不写缓存，下次重试: ${video.bv}`);
        continue;
      }
      const extracted: ExtractedFile = {
        bv: video.bv,
        date: video.date,
        calls: out.calls,
        rejected: out.rejected,
        extraction: fingerprint,
      };
      fs.writeFileSync(
        path.join(d.extractedDir, `${video.bv}.json`),
        JSON.stringify(extracted, null, 0),
      );
      fs.appendFileSync(
        d.manifest,
        JSON.stringify({
          bv: video.bv,
          processedAt: new Date().toISOString(),
          llm: true,
          ...fingerprint,
        }) + '\n',
      );
      processed += 1;
    }
  }
  return finish(d, files, dir, processed, failed);
}

function finish(
  d: ReturnType<typeof dirs>,
  files: string[],
  dir: string,
  processed: number,
  failed: number,
): ExtractResult {
  const totalVideos = files.reduce(
    (n, f) => n + parseMonthFile(path.join(dir, f)).length,
    0,
  );
  return {
    totalVideos,
    processed,
    failed,
    calls: aggregateCalls({ dataDir: d.dataDir, transcriptsDir: dir }).length,
    llmUsed: true,
  } as ExtractResult;
}

/** Append a pipeline run record to data/changelog.json (latest 50). */
function appendChangelog(
  dataDir: string,
  entry: {
    date: string;
    videos: number;
    calls: number;
    confirmed: number;
    indexUpdatedAt: string | null;
    note?: string;
  },
): void {
  const file = path.join(dataDir, 'changelog.json');
  const list: unknown[] = fs.existsSync(file)
    ? JSON.parse(fs.readFileSync(file, 'utf8'))
    : [];
  const head = list[0] as typeof entry | undefined;
  if (
    head &&
    head.date === entry.date &&
    head.videos === entry.videos &&
    head.calls === entry.calls
  ) {
    return;
  }
  list.unshift(entry);
  fs.writeFileSync(file, JSON.stringify(list.slice(0, 50), null, 2));
}

/**
 * Aggregate LLM-extracted/*.json into data/calls.json.
 * Only BVs whose manifest entry matches the current prompt/schema version and a
 * recorded LLM success are included; stale regex-era caches are ignored.
 */
export function aggregateCalls(opts: ExtractDirs = {}): Call[] {
  const d = dirs(opts);
  const dir = resolveTranscripts(d.transcriptsDir);
  const calls: Call[] = [];
  const review: unknown[] = [];
  const seen = new Set<string>();
  const videos = loadVideoMetadata(dir);
  const manifest = loadManifest(d.manifest);
  if (fs.existsSync(d.extractedDir)) {
    for (const f of fs.readdirSync(d.extractedDir)) {
      const bv = f.replace('.json', '');
      const entry = manifest.get(bv);
      if (
        !entry ||
        entry.llm !== true ||
        entry.promptVersion !== EXTRACTION_PROMPT_VERSION ||
        entry.schemaVersion !== CLAIM_SCHEMA_VERSION
      ) {
        continue;
      }
      const j = JSON.parse(fs.readFileSync(path.join(d.extractedDir, f), 'utf8')) as ExtractedFile;
      for (const c of j.calls as Call[]) {
        if (c.claimStatus === 'needs_review') {
          review.push({ kind: 'llm_call', ...c });
        }
        if (c.claimStatus === 'rejected') continue;
        const key = `${c.bv}|${c.quoteStart}|${c.quote}`;
        if (seen.has(key)) continue;
        seen.add(key);
        calls.push(c);
      }
      for (const rejected of j.rejected ?? []) {
        review.push({ kind: 'rejected_llm_call', ...rejected });
      }
    }
  }
  backfillClaimRelations(calls);
  const enrichedCalls = attachVideoMetadata(calls, videos);
  enrichedCalls.sort((a, b) => a.date.localeCompare(b.date));
  const file: CallsFile = {
    generatedAt: new Date().toISOString(),
    schemaVersion: CLAIM_SCHEMA_VERSION,
    videoCount: videos.size,
    calls: enrichedCalls,
  };
  fs.writeFileSync(
    path.join(d.dataDir, 'calls.json'),
    JSON.stringify(file, null, 0),
  );
  fs.writeFileSync(
    d.reviewQueue,
    review.map((entry) => JSON.stringify(entry)).join('\n') + (review.length ? '\n' : ''),
  );
  let indexUpdatedAt: string | null = null;
  try {
    indexUpdatedAt =
      JSON.parse(fs.readFileSync(path.join(d.dataDir, 'meta.json'), 'utf8')).indexUpdatedAt ?? null;
  } catch {
    indexUpdatedAt = null;
  }
  appendChangelog(d.dataDir, {
    date: new Date().toISOString().slice(0, 10),
    videos: videos.size,
    calls: enrichedCalls.length,
    confirmed: enrichedCalls.filter((c) => c.claimStatus === 'confirmed').length,
    indexUpdatedAt,
  });
  return enrichedCalls;
}

// CLI entry: `tsx scripts/extract.ts [--force] [--limit N]`
if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const argv = process.argv.slice(2);
  const force = argv.includes('--force');
  const limitIdx = argv.indexOf('--limit');
  const limit = limitIdx >= 0 ? Number(argv[limitIdx + 1]) : undefined;
  runExtract({ force, limit })
    .then((r) =>
      console.log(
        `[extract] videos=${r.totalVideos} processed=${r.processed} failed=${r.failed} calls=${r.calls} llm=true`,
      ),
    )
    .catch((e) => {
      console.error('[extract] failed:', e.message ?? e);
      process.exit(1);
    });
}
