"""解析产物落库。

分两阶是有意为之：解析是确定性的（同输入同输出、零成本、可重跑），
嵌入是付费的（按 fingerprint 增量）。混在一起会让「改了分块参数」这种
纯解析变更也重付一次嵌入费，而且任一步失败都说不清脏在哪一层。

因此 Chunk.embedding 允许为空，并用 embedding_model='' 显式记录
「这块还没算向量」——语义检索据此拒绝服务，而不是把空结果读成「没找到」。
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.db import transaction

from apps.kb.ingest.chunking import build_chunks, build_locator
from apps.kb.ingest.fingerprint import needs_reingest, sha256_text
from apps.kb.ingest.md_transcript import parse_month_file
from apps.kb.ingest.normalize import normalize_for_index
from apps.kb.models import Chunk, Corpus, Document

MONTH_RE_PATTERN = "2*.md"


@dataclass
class IngestReport:
    files: int = 0
    files_failed: int = 0
    documents_parsed: int = 0
    documents_written: int = 0
    documents_skipped: int = 0
    documents_failed: int = 0
    chunks_written: int = 0
    chunks_embedded: int = 0
    issues: list[dict[str, Any]] = field(default_factory=list)
    self_check: dict[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> str:
        """全批失败与部分失败要能区分，页面上报的说法不同。"""
        if not (self.documents_failed or self.files_failed):
            return "ok"
        # 一篇都没处理成才算全批失败：增量重跑时大批文档被跳过不是失败
        if self.documents_written == 0 and self.documents_skipped == 0:
            return "failed"
        return "partial"


def _month_files(root: Path) -> list[Path]:
    return sorted(p for p in root.glob(MONTH_RE_PATTERN) if p.is_file())


def ingest_corpus(
    *,
    root: Path,
    corpus_key: str,
    parser_version: str,
    embedding_model: str,
    target_chars: int,
    embed: Callable[[list[str]], list[list[float]]] | None = None,
    batch_chars: int = 6000,
    progress: Callable[[str], None] | None = None,
) -> IngestReport:
    """把 `root` 下的月度转录灌进 corpus/document/chunk。

    ``embed`` 为空时只写文本与定位符，向量留 NULL 且 embedding_model 记空串：
    这不是降级兜底，而是把「已解析」与「已嵌入」当作两个真实状态分别记录。
    """
    report = IngestReport()
    files = _month_files(root)
    report.files = len(files)
    if not files:
        raise ValueError(f"{root} 下没有月度 md 文件")

    corpus, _ = Corpus.objects.get_or_create(
        key=corpus_key,
        defaults={
            "kind": Corpus.Kind.TRANSCRIPT,
            "display_name": "李大霄口播转录",
            "parser": parser_version,
            "embedding_model": embedding_model,
        },
    )

    # 一次性把现况读进内存：2700 个视频逐条查库在远程实例上就是 2700 次往返
    stored_docs = {
        doc.external_id: doc
        for doc in Document.objects.filter(corpus=corpus).only(
            "external_id", "content_hash", "parser_version", "embedding_model"
        )
    }

    for path in files:
        try:
            result = parse_month_file(path)
        except Exception as exc:  # 文件级失败隔离：坏一个文件不阻断整批
            report.files_failed += 1
            report.issues.append(
                {"stage": "parse-file", "source": path.name, "external_id": "",
                 "reason": f"{type(exc).__name__}: {exc}"}
            )
            continue
        report.documents_parsed += len(result.videos)
        for issue in result.issues:
            # 解析阶段被整篇拒收的文档同样计入失败：否则「所有文档都解析失败」
            # 会被报成 ok，与「全批失败」的要求相悖
            report.documents_failed += 1
            report.issues.append(
                {"stage": "parse", "source": path.name, "external_id": issue.external_id,
                 "reason": issue.reason}
            )
        if progress:
            progress(f"{path.name}: 解析出 {len(result.videos)} 个视频")

        for video in result.videos:
            try:
                _store_video(
                    corpus=corpus,
                    video=video,
                    source_path=str(path),
                    content_hash=sha256_text(video.text),
                    parser_version=parser_version,
                    embedding_model=embedding_model,
                    target_chars=target_chars,
                    stored_docs=stored_docs,
                    embed=embed,
                    batch_chars=batch_chars,
                    report=report,
                )
            except Exception as exc:  # 单篇失败隔离：坏一条不阻断整批
                report.documents_failed += 1
                report.issues.append(
                    {"stage": "store", "source": path.name, "external_id": video.external_id,
                     "reason": f"{type(exc).__name__}: {exc}"}
                )

    report.self_check = _self_check(corpus, report, parser_version, embedding_model)
    return report


def _store_video(
    *,
    corpus: Corpus,
    video,
    source_path: str,
    content_hash: str,
    parser_version: str,
    embedding_model: str,
    target_chars: int,
    stored_docs: dict[str, Document],
    embed,
    batch_chars: int,
    report: IngestReport,
) -> None:
    """写一个视频。返回前要么整块提交，要么整块回滚——不留半篇文档。"""
    stored = stored_docs.get(video.external_id)
    if stored is not None and not needs_reingest(
        {
            "content_hash": stored.content_hash,
            "parser_version": stored.parser_version,
            "embedding_model": stored.embedding_model,
        },
        content_hash=content_hash,
        parser_version=parser_version,
        embedding_model=embedding_model,
    ):
        report.documents_skipped += 1
        return

    plans = build_chunks(video.text, target_chars=target_chars)
    if not plans:
        raise ValueError("分块结果为空，拒绝写入一个没有内容的文档")

    vectors: list[list[float]] | None = None
    if embed is not None:
        vectors = _embed_in_batches(video.text, plans, embed=embed, batch_chars=batch_chars)

    with transaction.atomic():
        document = Document.objects.update_or_create(
            corpus=corpus,
            external_id=video.external_id,
            defaults={
                "title": video.title,
                "published_at": video.published_at,
                "source_path": source_path,
                "content_hash": content_hash,
                "parser_version": parser_version,
                # 未嵌入时记空串而不是缺省：让「不需要向量」与「还没算向量」可区分
                "embedding_model": embedding_model if vectors is not None else "",
                "meta": {"url": video.url, **video.meta},
            },
        )[0]
        # 重建而非增量：分块边界会变，残留旧块会让定位符指向错位
        Chunk.objects.filter(document=document).delete()
        rows: list[Chunk] = []
        for ordinal, plan in enumerate(plans):
            rows.append(
                Chunk(
                    document=document,
                    ordinal=ordinal,
                    text=plan.text,
                    text_normalized="",
                    locator=build_locator(
                        corpus_key=corpus.key,
                        external_id=video.external_id,
                        published_at=video.published_at,
                        chunk=plan,
                    ),
                )
            )
        Chunk.objects.bulk_create(rows)
        if vectors is not None:
            _attach_vectors(rows, vectors, embedding_model=embedding_model)
            report.chunks_embedded += len(rows)
        _fill_normalized(rows)

    report.documents_written += 1
    report.chunks_written += len(rows)
    # 回填内存快照：同一轮里若同一 external_id 再次出现，不该被判定为需要重建
    stored_docs[video.external_id] = document


def _fill_normalized(rows: list[Chunk]) -> None:
    """写入拼音规范化形态，供同音召回命中；返回给前端的仍是 text 原文。"""
    for row in rows:
        row.text_normalized = normalize_for_index(row.text)
    Chunk.objects.bulk_update(rows, ["text_normalized"])


def _embed_in_batches(text: str, plans, *, embed, batch_chars: int) -> list[list[float]]:
    """按字符预算切批调用嵌入模型。

    批次大小按字符而不是条数：一条口播可能上千字，按条切批会让单请求远超模型上限。
    """
    vectors: list[list[float]] = []
    bucket: list[str] = []
    budget = 0
    for plan in plans:
        if bucket and budget + len(plan.text) > batch_chars:
            vectors.extend(embed(bucket))
            bucket, budget = [], 0
        bucket.append(plan.text)
        budget += len(plan.text)
    if bucket:
        vectors.extend(embed(bucket))
    if len(vectors) != len(plans):
        raise ValueError(f"向量条数与分块条数不符：{len(vectors)} != {len(plans)}")
    return vectors


def _attach_vectors(rows: list[Chunk], vectors: list[list[float]], *, embedding_model: str) -> None:
    for row, vector in zip(rows, vectors, strict=True):
        row.embedding = vector
        row.embedding_model = embedding_model
    Chunk.objects.bulk_update(rows, ["embedding", "embedding_model"])


def _self_check(
    corpus: Corpus, report: IngestReport, parser_version: str, embedding_model: str
) -> dict:
    """入库后自己数一遍：计数对不上说明有行被静默丢弃。"""
    docs = Document.objects.filter(corpus=corpus)
    chunks = Chunk.objects.filter(document__corpus=corpus)
    return {
        "documents_in_db": docs.count(),
        "chunks_in_db": chunks.count(),
        "chunks_missing_embedding": chunks.filter(embedding__isnull=True).count(),
        "chunks_with_embedding": chunks.filter(embedding__isnull=False).count(),
        "parser_versions": sorted(set(docs.values_list("parser_version", flat=True))),
        "embedding_models": sorted(set(chunks.values_list("embedding_model", flat=True))),
        "documents_written_this_run": report.documents_written,
        "chunks_written_this_run": report.chunks_written,
        "expected_parser_version": parser_version,
        "expected_embedding_model": embedding_model,
    }
