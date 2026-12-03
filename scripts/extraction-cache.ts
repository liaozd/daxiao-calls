import { createHash } from 'node:crypto';
import { CLAIM_SCHEMA_VERSION, EXTRACTION_PROMPT_VERSION } from './types';

export interface ExtractionFingerprint {
  fingerprint: string;
  transcriptHash: string;
  promptVersion: string;
  schemaVersion: number;
  model: string;
}

export function hashText(text: string): string {
  return createHash('sha256').update(text).digest('hex');
}

export function extractionFingerprint(text: string, model: string): ExtractionFingerprint {
  const transcriptHash = hashText(text.replace(/\n+/g, ''));
  const promptVersion = EXTRACTION_PROMPT_VERSION;
  const schemaVersion = CLAIM_SCHEMA_VERSION;
  const fingerprint = hashText(
    [transcriptHash, promptVersion, String(schemaVersion), model].join('|'),
  );
  return { fingerprint, transcriptHash, promptVersion, schemaVersion, model };
}

/** LLM-only cache: same fingerprint and a recorded LLM success means reusable. */
export function isCacheUsable(
  cached: (Partial<ExtractionFingerprint> & { llm?: boolean }) | undefined,
  current: ExtractionFingerprint,
): boolean {
  if (!cached) return false;
  return cached.fingerprint === current.fingerprint && cached.llm === true;
}
