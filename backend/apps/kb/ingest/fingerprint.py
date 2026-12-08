"""内容指纹：决定一个文档是否需要重新入库。

判定同时看正文哈希、解析器版本与嵌入模型版本 —— 任一变化都必须重建，
否则会出现「换了嵌入模型但沿用旧向量」这种无法归因的静默错配。
"""

import hashlib
from pathlib import Path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def fingerprint(*, content_hash: str, parser_version: str, embedding_model: str) -> str:
    return sha256_text(f"{content_hash}|{parser_version}|{embedding_model}")


def needs_reingest(
    stored: dict | None,
    *,
    content_hash: str,
    parser_version: str,
    embedding_model: str,
) -> bool:
    """无历史记录，或任一版本变化，都需要重新入库。"""
    if stored is None:
        return True
    return (
        stored.get("content_hash") != content_hash
        or stored.get("parser_version") != parser_version
        or stored.get("embedding_model") != embedding_model
    )
