"""增量指纹：内容哈希 + 解析器版本 + 嵌入模型版本，三者任一变化都必须重建。

三个维度分开记是故意的：缺一个就会出现「换了嵌入模型却沿用旧向量」这种无法归因的
静默错配 —— 它不报错，只会让检索结果悄悄变差。

注意：`_store_video` 在没有向量时把 `Document.embedding_model` 记为空串（表示
「已解析未嵌入」），因此「嵌入模型变化触发重算」这条必须注入 embed 才能走到真实
路径；只改参数不注入 embed 的话，存储值恒为空串，指纹永远对不上。
"""

import pytest

from apps.kb.ingest.persist import ingest_corpus
from apps.kb.models import Chunk, Document

pytestmark = pytest.mark.db

PARSER = "md_transcript-test"
DIM = 1024


def _month_file(*, bv: str, title: str, day: str, body: str) -> str:
    url = f"https://www.bilibili.com/video/{bv}"
    return (
        f"## [{day} {title}]({url})\n"
        "\n"
        f"**BV**: {bv} ｜ **发布**: {day} ｜ **时长**: 03:21 ｜ **字幕**: ai-zh"
        f" ｜ [原始出处]({url})\n"
        "\n"
        f"{body}\n"
    )


def _write_corpus(root, *, february_body: str = "二月视频的正文\n第二行") -> None:
    (root / "2026-01.md").write_text(
        _month_file(
            bv="BV1aaaaaaaa", title="一月视频", day="2026-01-05", body="一月视频的正文\n第二行"
        ),
        encoding="utf-8",
    )
    (root / "2026-02.md").write_text(
        _month_file(bv="BV1bbbbbbbb", title="二月视频", day="2026-02-05", body=february_body),
        encoding="utf-8",
    )


def _fake_embed(texts):
    """固定向量即可：本组测的是「要不要重建」，不是向量质量。"""
    return [[0.1] * DIM for _ in texts]


def _ingest(root, *, parser_version=PARSER, embedding_model="embed-v1"):
    return ingest_corpus(
        root=root,
        corpus_key="lidaxiao",
        parser_version=parser_version,
        embedding_model=embedding_model,
        target_chars=400,
        embed=_fake_embed,
    )


@pytest.mark.django_db
def test_unchanged_rerun_skips_everything_without_duplicates(tmp_path):
    _write_corpus(tmp_path)
    first = _ingest(tmp_path)
    assert first.documents_written == 2
    assert first.documents_failed == 0
    chunks_after_first = Chunk.objects.count()

    second = _ingest(tmp_path)

    assert second.documents_written == 0
    assert second.documents_skipped == 2
    assert second.documents_failed == 0
    # 不产生重复记录：文档数不变，块数也不变（重建会先删后插，条数相同不代表没动过，
    # 所以这里比的是「一个都没重建」）
    assert Document.objects.count() == 2
    assert Chunk.objects.count() == chunks_after_first


@pytest.mark.django_db
def test_single_file_revision_rebuilds_only_that_file(tmp_path):
    _write_corpus(tmp_path)
    _ingest(tmp_path)
    untouched = Document.objects.get(external_id="BV1aaaaaaaa")
    untouched_ingested_at = untouched.ingested_at

    (tmp_path / "2026-02.md").write_text(
        _month_file(
            bv="BV1bbbbbbbb", title="二月视频", day="2026-02-05", body="修订后的正文\n第二行"
        ),
        encoding="utf-8",
    )
    report = _ingest(tmp_path)

    assert report.documents_written == 1
    assert report.documents_skipped == 1
    revised = Document.objects.get(external_id="BV1bbbbbbbb")
    assert "修订后的正文" in revised.chunks.first().text
    # 未修订的那篇既没被重建，内容也还在
    untouched.refresh_from_db()
    assert untouched.ingested_at == untouched_ingested_at
    assert "一月视频的正文" in untouched.chunks.first().text


@pytest.mark.django_db
def test_embedding_model_change_triggers_recompute(tmp_path):
    _write_corpus(tmp_path)
    _ingest(tmp_path, embedding_model="embed-v1")
    assert set(Document.objects.values_list("embedding_model", flat=True)) == {"embed-v1"}

    report = _ingest(tmp_path, embedding_model="embed-v2")

    assert report.documents_written == 2
    assert report.documents_skipped == 0
    # 旧向量必须整体换掉，而不是沿用
    assert set(Document.objects.values_list("embedding_model", flat=True)) == {"embed-v2"}
    assert set(Chunk.objects.values_list("embedding_model", flat=True)) == {"embed-v2"}


@pytest.mark.django_db
def test_parser_version_change_triggers_recompute(tmp_path):
    """解析器版本与嵌入模型版本是同一条失效规则，spec 要求「任一版本变化」都重建。"""
    _write_corpus(tmp_path)
    _ingest(tmp_path, parser_version=PARSER)

    report = _ingest(tmp_path, parser_version=PARSER + "-2")

    assert report.documents_written == 2
    assert report.documents_skipped == 0
    assert set(Document.objects.values_list("parser_version", flat=True)) == {PARSER + "-2"}
