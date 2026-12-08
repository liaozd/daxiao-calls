"""分块与定位符。

坐标系原点是一篇文档的正文（ParsedVideo.text）。块内文本必须能由
text[char_offset:char_end] 逐字取回 —— 这是引用闸门得以存在的前提，
所以本模块不做任何文本变换，包括空白归一。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ChunkPlan:
    text: str
    line_start: int  # 1-based，含
    line_end: int  # 1-based，含
    char_offset: int
    char_end: int


def build_chunks(text: str, target_chars: int = 400) -> list[ChunkPlan]:
    """按行聚合分块。

    空行视为段落边界并切断当前块，因此块内不会跨越空行，偏移与行号都连续可信。
    单行本身超过目标长度时独占一块，不因此丢内容或死循环。
    """
    if not text:
        return []

    lines = text.split("\n")
    # offsets[i] 是第 i 行在 text 中的起始字符位置
    offsets: list[int] = []
    cursor = 0
    for line in lines:
        offsets.append(cursor)
        cursor += len(line) + 1

    chunks: list[ChunkPlan] = []
    bucket: list[int] = []
    bucket_len = 0

    def flush():
        nonlocal bucket, bucket_len
        if not bucket:
            return
        start_idx = bucket[0]
        end_idx = bucket[-1]
        joined = "\n".join(lines[i] for i in bucket)
        chunks.append(
            ChunkPlan(
                text=joined,
                line_start=start_idx + 1,
                line_end=end_idx + 1,
                char_offset=offsets[start_idx],
                char_end=offsets[start_idx] + len(joined),
            )
        )
        bucket = []
        bucket_len = 0

    for idx, line in enumerate(lines):
        if not line.strip():
            flush()
            continue
        added = len(line) + (1 if bucket else 0)
        if bucket and bucket_len + added > target_chars:
            flush()
            added = len(line)
        bucket.append(idx)
        bucket_len += added

    flush()
    return chunks


def build_locator(*, corpus_key: str, external_id: str, published_at, chunk: ChunkPlan) -> dict:
    """口播语料的定位符。换语料时坐标系整套换掉，闸门逻辑不变。"""
    return {
        "corpus": corpus_key,
        "bv": external_id,
        "date": published_at.isoformat() if published_at else None,
        "line_start": chunk.line_start,
        "line_end": chunk.line_end,
        "char_offset": chunk.char_offset,
        "char_end": chunk.char_end,
    }


def resolve_text(text: str, locator: dict) -> str:
    """按定位符从文档正文取回逐字片段。"""
    return text[locator["char_offset"] : locator["char_end"]]
