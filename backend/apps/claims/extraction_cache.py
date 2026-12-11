"""全文直抽的分块与增量指纹（task 2.2）。

与 scripts/llm-extract.ts 的 ``chunkTranscript``、scripts/extraction-cache.ts
逐行对应：切块参数 8000/200，指纹 = 转录哈希 + Prompt 版本 + Schema 版本 + 模型。
"""

import hashlib
from dataclasses import asdict, dataclass

from .constants import CHUNK_LIMIT, CHUNK_OVERLAP, CLAIM_SCHEMA_VERSION, EXTRACTION_PROMPT_VERSION
from .types import TranscriptChunk

__all__ = [
    "ExtractionFingerprint",
    "chunk_transcript",
    "extraction_fingerprint",
    "hash_text",
    "is_cache_usable",
    "normalize_transcript",
]


def normalize_transcript(text: str) -> str:
    """去掉全部换行：引用对齐与指纹都在这个规范化形态上进行。"""
    import re

    return re.sub(r"\n+", "", text)


def chunk_transcript(text: str) -> list[TranscriptChunk]:
    """超长转录按 8000 字窗口、200 字重叠切块，offset 为全文绝对位置。"""
    if len(text) <= CHUNK_LIMIT:
        return [TranscriptChunk(text=text, offset=0)]
    chunks: list[TranscriptChunk] = []
    start = 0
    while True:
        end = min(len(text), start + CHUNK_LIMIT)
        chunks.append(TranscriptChunk(text=text[start:end], offset=start))
        if end == len(text):
            break
        start = end - CHUNK_OVERLAP
    return chunks


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ExtractionFingerprint:
    fingerprint: str
    transcript_hash: str
    prompt_version: str
    schema_version: int
    model: str

    def to_ts(self) -> dict:
        data = asdict(self)
        data["transcriptHash"] = data.pop("transcript_hash")
        data["promptVersion"] = data.pop("prompt_version")
        data["schemaVersion"] = data.pop("schema_version")
        return data


def extraction_fingerprint(text: str, model: str) -> ExtractionFingerprint:
    transcript_hash = hash_text(normalize_transcript(text))
    return ExtractionFingerprint(
        fingerprint=hash_text(
            "|".join([transcript_hash, EXTRACTION_PROMPT_VERSION, str(CLAIM_SCHEMA_VERSION), model])
        ),
        transcript_hash=transcript_hash,
        prompt_version=EXTRACTION_PROMPT_VERSION,
        schema_version=CLAIM_SCHEMA_VERSION,
        model=model,
    )


def is_cache_usable(cached: dict | None, current: ExtractionFingerprint) -> bool:
    """同指纹且记录了 LLM 成功才可复用；版本任何一项变化都失效。"""
    if not cached:
        return False
    return cached.get("fingerprint") == current.fingerprint and cached.get("llm") is True
