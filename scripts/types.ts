/** Shared types for the extraction pipeline. */

export const CLAIM_SCHEMA_VERSION = 3;
export const EXTRACTION_PROMPT_VERSION = '2026-12-01.1';
export const PUBLISH_CONFIDENCE_THRESHOLD = 0.6;

export type Speaker = '李大霄' | '主持人' | '嘉宾' | '第三方' | '未知';
export type ClaimStatus = 'confirmed' | 'needs_review' | 'rejected';
export type ClaimSubject =
  | '上证指数'
  | 'A股大盘'
  | '港股'
  | '板块'
  | '个股'
  | '其他'
  | '未知';
export type ClaimHorizon = '短期' | '中期' | '长期' | '未声明';
export type ClaimCertainty = '高' | '中' | '低' | '未知';

export interface ExtractionMeta {
  mode: 'llm';
  model: string | null;
  promptVersion: string | null;
  schemaVersion: number;
  validatedAt: string | null;
  rejectionReason?: string;
}

export interface VideoRecord {
  bv: string;
  date: string; // YYYY-MM-DD
  title: string;
  duration: string; // mm:ss
  subtitle: string; // e.g. ai-zh
  sourceFile: string; // e.g. 2025-10.md
  text: string;
}

/** One extracted market call / remark. */
export interface Call {
  bv: string;
  date: string; // YYYY-MM-DD
  videoTitle?: string;
  videoDuration?: string;
  quote: string; // verbatim excerpt from the transcript
  context: string; // surrounding text, may be empty
  type: '点位' | '顶底' | '口号' | '板块观点' | '未分类';
  indexLevel: number | null;
  direction: '看多' | '看空' | '中性';
  confidence: number;
  reason: string;
  /** Optional so older partial records stay readable. */
  schemaVersion?: number;
  speaker?: Speaker;
  claimStatus?: ClaimStatus;
  subject?: ClaimSubject;
  horizon?: ClaimHorizon;
  condition?: string | null;
  certainty?: ClaimCertainty;
  canonicalClaimKey?: string | null;
  /** Schema v3: LLM-only extraction fields. */
  corrected?: string | null;
  isRecap?: boolean;
  side?: 'up' | 'down' | null;
  quoteStart?: number | null;
  repetitionOf?: string | null;
  supersedesHint?: string | null;
  supersedes?: string | null;
  extraction?: ExtractionMeta;
}

export interface CallsFile {
  generatedAt: string;
  schemaVersion?: number;
  videoCount?: number;
  calls: Call[];
}

export interface IndexBar {
  date: string; // YYYY-MM-DD
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface MetaFile {
  generatedAt: string;
  coverage: string;
  llmUsed: boolean;
  indexUpdatedAt: string | null;
  schemaVersion?: number;
  semanticCalls?: number;
  reviewCalls?: number;
  insightsUpdatedAt?: string | null;
  extraction?: string;
}
