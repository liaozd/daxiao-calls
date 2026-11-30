/** Extraction orchestrator: incremental by BV, aggregates data/calls.json. */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseMonthFile } from './parse-md';
import { recallCandidates, type CallDraft } from './regex-recall';
import { readLlmConfig, llmExtract } from './llm-extract';
import { extractionFingerprint, isCacheUsable, type ExtractionFingerprint } from './extraction-cache';
import { attachVideoMetadata, loadVideoMetadata } from './video-metadata';
import type { RejectedLlmCall } from './claim-validation';
import {
  CLAIM_SCHEMA_VERSION,
  type Call,
  type CallsFile,
} from './types';

const DATA_DIR = path.resolve('data');
const EXTRACTED_DIR = path.join(DATA_DIR, 'extracted');
const MANIFEST = path.join(DATA_DIR, 'manifest.jsonl');
const REVIEW_QUEUE = path.join(DATA_DIR, 'review.jsonl');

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

function transcriptsDir(): string {
  const d = process.env.TRANSCRIPTS_DIR || path.resolve('data/transcripts');
  if (!fs.existsSync(d)) {
    console.error(`transcripts dir not found: ${d} (set TRANSCRIPTS_DIR)`);
    process.exit(1);
  }
  return d;
}

function loadManifest(): Map<string, ManifestEntry> {
  const map = new Map<string, ManifestEntry>();
  if (!fs.existsSync(MANIFEST)) return map;
  for (const line of fs.readFileSync(MANIFEST, 'utf8').split('\n')) {
    if (!line.trim()) continue;
    const e = JSON.parse(line);
    map.set(e.bv, e);
  }
  return map;
}

/** Convert regex candidates to placeholder calls (LLM-free fallback). */
function fallbackCalls(drafts: CallDraft[]): Call[] {
  return drafts.map((d) => ({
    bv: d.bv,
    date: d.date,
    quote: d.quote,
    context: '',
    type: '未分类',
    indexLevel: null,
    direction: '中性',
    confidence: 0.3,
    reason: '正则召回，未经 LLM 精抽',
    schemaVersion: CLAIM_SCHEMA_VERSION,
    speaker: '未知',
    claimStatus: 'needs_review',
    subject: '未知',
    horizon: '未声明',
    condition: null,
    certainty: '未知',
    canonicalClaimKey: null,
    extraction: {
      mode: 'regex',
      model: null,
      promptVersion: null,
      schemaVersion: CLAIM_SCHEMA_VERSION,
      validatedAt: null,
      rejectionReason: 'LLM 未配置或调用失败，仅正则召回',
    },
  }));
}

export interface ExtractResult {
  totalVideos: number;
  processed: number;
  calls: number;
  llmUsed: boolean;
}

/** Run incremental extraction; returns summary. */
export async function runExtract(opts?: {
  force?: boolean;
}): Promise<ExtractResult> {
  const dir = transcriptsDir();
  if (opts?.force) {
    fs.rmSync(EXTRACTED_DIR, { recursive: true, force: true });
    fs.rmSync(MANIFEST, { force: true });
  }
  fs.mkdirSync(EXTRACTED_DIR, { recursive: true });
  const manifest = loadManifest();
  const cfg = readLlmConfig();
  const files = fs
    .readdirSync(dir)
    .filter((f) => /^\d{4}-\d{2}\.md$/.test(f))
    .sort();
  let processed = 0;
  let llmUsed = false;
  for (const f of files) {
    for (const video of parseMonthFile(path.join(dir, f))) {
      const cacheModel = cfg?.model ?? 'regex';
      const fingerprint = extractionFingerprint(video.text, cacheModel);
      const cached = manifest.get(video.bv);
      if (
        isCacheUsable(cached, fingerprint, Boolean(cfg)) &&
        fs.existsSync(path.join(EXTRACTED_DIR, `${video.bv}.json`))
      ) {
        continue;
      }

      const drafts = recallCandidates(video);
      let calls: Call[];
      let rejected: RejectedLlmCall[] = [];
      let videoLlmUsed = false;
      if (cfg && drafts.length > 0) {
        try {
          const out = await llmExtract(drafts, cfg);
          if (out) {
            calls = out.calls;
            rejected = out.rejected;
            videoLlmUsed = true;
            llmUsed = true;
          } else {
            calls = fallbackCalls(drafts);
          }
        } catch {
          calls = fallbackCalls(drafts);
        }
      } else {
        calls = fallbackCalls(drafts);
      }
      const extracted: ExtractedFile = {
        bv: video.bv,
        date: video.date,
        calls,
        rejected,
        extraction: fingerprint,
      };
      fs.writeFileSync(
        path.join(EXTRACTED_DIR, `${video.bv}.json`),
        JSON.stringify(extracted, null, 0),
      );
      fs.appendFileSync(
        MANIFEST,
        JSON.stringify({
          bv: video.bv,
          processedAt: new Date().toISOString(),
          llm: videoLlmUsed,
          ...fingerprint,
        }) + '\n',
      );
      processed++;
    }
  }
  return {
    totalVideos: countVideos(files, dir),
    processed,
    calls: aggregateCalls().length,
    llmUsed,
  };
}

function countVideos(files: string[], dir: string): number {
  return files.reduce((n, f) => n + parseMonthFile(path.join(dir, f)).length, 0);
}

/** Aggregate extracted/*.json into data/calls.json; returns call count. */
export function aggregateCalls(): Call[] {
  const calls: Call[] = [];
  const review: unknown[] = [];
  const seen = new Set<string>();
  const videos = loadVideoMetadata(transcriptsDir());
  if (fs.existsSync(EXTRACTED_DIR)) {
    for (const f of fs.readdirSync(EXTRACTED_DIR)) {
      const j = JSON.parse(fs.readFileSync(path.join(EXTRACTED_DIR, f), 'utf8')) as ExtractedFile;
      for (const c of j.calls as Call[]) {
        if (c.extraction?.mode === 'llm' && c.claimStatus !== 'confirmed') {
          review.push({ kind: 'llm_call', ...c });
          continue;
        }
        const key = `${c.bv}|${c.quote}`;
        if (seen.has(key)) continue;
        seen.add(key);
        calls.push(c);
      }
      for (const rejected of j.rejected ?? []) {
        review.push({ kind: 'rejected_llm_call', ...rejected });
      }
    }
  }
  const enrichedCalls = attachVideoMetadata(calls, videos);
  enrichedCalls.sort((a, b) => a.date.localeCompare(b.date));
  const file: CallsFile = {
    generatedAt: new Date().toISOString(),
    schemaVersion: CLAIM_SCHEMA_VERSION,
    videoCount: videos.size,
    calls: enrichedCalls,
  };
  fs.writeFileSync(
    path.join(DATA_DIR, 'calls.json'),
    JSON.stringify(file, null, 0),
  );
  fs.writeFileSync(
    REVIEW_QUEUE,
    review.map((entry) => JSON.stringify(entry)).join('\n') + (review.length ? '\n' : ''),
  );
  return enrichedCalls;
}

// CLI entry: `tsx scripts/extract.ts [--force]`
if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const force = process.argv.includes('--force');
  runExtract({ force })
    .then((r) =>
      console.log(
        `[extract] videos=${r.totalVideos} processed=${r.processed} calls=${r.calls} llm=${r.llmUsed}`,
      ),
    )
    .catch((e) => {
      console.error('[extract] failed:', e);
      process.exit(1);
    });
}
