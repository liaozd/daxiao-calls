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

/** No-key runs may reuse any model's cache for the same content and rule versions. */
export function isCacheUsable(
  cached: (Partial<ExtractionFingerprint> & { llm?: boolean }) | undefined,
  current: ExtractionFingerprint,
  hasLlmConfig: boolean,
): boolean {
  if (!cached) return false;
  if (cached.fingerprint === current.fingerprint) {
    return hasLlmConfig ? cached.llm === true : true;
  }
  if (hasLlmConfig) return false;
  return (
    cached.transcriptHash === current.transcriptHash &&
    cached.promptVersion === current.promptVersion &&
    cached.schemaVersion === current.schemaVersion
  );
}
