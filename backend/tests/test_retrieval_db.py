"""检索三路的数据库层断言（tasks 3.1 / 3.4 / 3.5）。

必须打到真实 Postgres：`ILIKE` 走 gin_trgm_ops、定位符是 jsonb、语料作用域是跨表
过滤，换成 sqlite 或 mock 都验证不了这些行为。
"""

from datetime import date

import pytest

from apps.kb.ingest.normalize import normalize_for_index
from apps.kb.models import Chunk, Corpus, Document
from apps.kb.services.retrieval import search

pytestmark = pytest.mark.db


def _corpus(key: str, *, kind: str = Corpus.Kind.TRANSCRIPT) -> Corpus:
    return Corpus.objects.create(
        key=key,
        kind=kind,
        display_name=key,
        parser="md_transcript-test",
        embedding_model="",
    )


def _document(corpus: Corpus, *, external_id: str, published_at=date(2026, 1, 5)) -> Document:
    return Document.objects.create(
        corpus=corpus,
        external_id=external_id,
        title=f"{external_id} 标题",
        published_at=published_at,
        source_path=f"{external_id}.md",
        content_hash="hash",
        parser_version="md_transcript-test",
        embedding_model="",
    )


def _chunk(document: Document, text: str, *, ordinal: int = 0) -> Chunk:
    return Chunk.objects.create(
        document=document,
        ordinal=ordinal,
        text=text,
        text_normalized=normalize_for_index(text),
        locator={
            "corpus": document.corpus.key,
            "bv": document.external_id,
            "date": document.published_at.isoformat() if document.published_at else None,
            "line_start": 1,
            "line_end": 1,
            "char_offset": 0,
            "char_end": len(text),
        },
    )


def _texts(result) -> list[str]:
    return [hit.text for hit, _ in result.ranked()]


# ------------------------------------------------------------ 3.1 同音召回


@pytest.mark.django_db
def test_homophone_query_recalls_miswritten_chunks():
    """「价投」在语料里被 ASR 写成加投/架投：同音通道 MUST 召回，且返回逐字原文。"""
    corpus = _corpus("lidaxiao")
    doc = _document(corpus, external_id="BV1aaaaaaaa")
    _chunk(doc, "他说加投才是长期主义", ordinal=0)
    _chunk(doc, "架投这个词我讲过很多次", ordinal=1)
    _chunk(doc, "今天天气不错", ordinal=2)

    result = search("价投")

    ranked = result.ranked()
    texts = [hit.text for hit, _ in ranked]
    assert any("加投" in text for text in texts)
    assert any("架投" in text for text in texts)
    assert "今天天气不错" not in texts
    # 命中依据是拼音层，但交给引用闸门的 MUST 是逐字原文而非纠正后的文本
    stored = dict(Chunk.objects.values_list("id", "text"))
    assert all(hit.text == stored[hit.chunk_id] for hit, _ in ranked)
    assert all("pinyin" in fused.channels for _, fused in ranked)


# ------------------------------------------------------------ 3.4 精确匹配


@pytest.mark.django_db
def test_level_query_does_not_return_nearby_levels():
    """问 3300 就不能返回讲 3350 的块 —— 那是替用户改写问题。"""
    corpus = _corpus("lidaxiao")
    doc = _document(corpus, external_id="BV1aaaaaaaa")
    _chunk(doc, "我认为三千三百点是底部", ordinal=0)
    _chunk(doc, "三千三百五十点才是阻力", ordinal=1)

    result = search("3300点")

    assert _texts(result) == ["我认为三千三百点是底部"]
    assert result.scopes["levels"] == [3300]


@pytest.mark.django_db
def test_bv_query_only_returns_that_video():
    corpus = _corpus("lidaxiao")
    target = _document(corpus, external_id="BV1aaaaaaaa")
    other = _document(corpus, external_id="BV1bbbbbbbb")
    _chunk(target, "三千三百点是底部")
    _chunk(other, "三千三百点是底部")

    result = search("BV1aaaaaaaa 3300点")

    assert [hit.external_id for hit, _ in result.ranked()] == ["BV1aaaaaaaa"]


@pytest.mark.django_db
def test_out_of_range_number_is_plain_text():
    """「500点」低于合理指数下界，是点数变动而非点位：MUST NOT 走点位过滤与读法扩展。"""
    corpus = _corpus("lidaxiao")
    doc = _document(corpus, external_id="BV1aaaaaaaa")
    _chunk(doc, "今天涨了500点", ordinal=0)
    _chunk(doc, "今天涨了五百点", ordinal=1)

    result = search("500点")

    assert result.scopes["levels"] == []
    assert _texts(result) == ["今天涨了500点"]


# ------------------------------------------------------------ 3.5 作用域与过滤


@pytest.mark.django_db
def test_corpus_scope_does_not_leak_across_corpora():
    transcripts = _corpus("lidaxiao")
    policy = _corpus("policy", kind=Corpus.Kind.POLICY)
    _chunk(_document(transcripts, external_id="BV1aaaaaaaa"), "三千三百点是底部")
    _chunk(_document(policy, external_id="文号2026-1"), "三千三百点是底部")

    scoped = search("3300点", corpus_keys=["lidaxiao"])
    assert [hit.locator["corpus"] for hit, _ in scoped.ranked()] == ["lidaxiao"]

    # 不限定范围时两类语料都回来，且每条命中各自标明来源
    both = search("3300点")
    assert {hit.locator["corpus"] for hit, _ in both.ranked()} == {"lidaxiao", "policy"}


@pytest.mark.django_db
def test_date_range_filter_excludes_outside_documents():
    corpus = _corpus("lidaxiao")
    january = _document(corpus, external_id="BV1aaaaaaaa", published_at=date(2026, 1, 5))
    june = _document(corpus, external_id="BV1bbbbbbbb", published_at=date(2026, 6, 5))
    _chunk(january, "三千三百点是底部")
    _chunk(june, "三千三百点是底部")

    result = search("3300点", date_from="2026-03-01", date_to="2026-12-31")

    assert [hit.external_id for hit, _ in result.ranked()] == ["BV1bbbbbbbb"]


@pytest.mark.django_db
def test_single_document_scope():
    corpus = _corpus("lidaxiao")
    _chunk(_document(corpus, external_id="BV1aaaaaaaa"), "三千三百点是底部")
    _chunk(_document(corpus, external_id="BV1bbbbbbbb"), "三千三百点是底部")

    result = search("3300点", external_id="BV1bbbbbbbb")

    assert [hit.external_id for hit, _ in result.ranked()] == ["BV1bbbbbbbb"]
