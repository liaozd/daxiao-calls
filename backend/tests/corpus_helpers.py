"""读者页面测试共用的小语料：按真实入库的方式造语料、视频与块。

分块、定位符、拼音列都与 ingest 一致，行号才能和单视频页对得上。
"""

from datetime import date

from apps.kb.ingest.chunking import build_chunks, build_locator
from apps.kb.ingest.normalize import normalize_for_index
from apps.kb.models import Chunk, Corpus, Document


def make_corpus(key: str, *, kind: str = Corpus.Kind.TRANSCRIPT, active: bool = True) -> Corpus:
    return Corpus.objects.create(
        key=key,
        kind=kind,
        display_name=key,
        parser="md_transcript-test",
        embedding_model="",
        is_active=active,
    )


def make_video(
    corpus: Corpus,
    bv: str,
    text: str,
    *,
    title: str | None = None,
    published_at: date | None = date(2026, 1, 5),
    duration: str = "01:23",
) -> Document:
    """按真实入库的方式造一个视频：分块、定位符、拼音列都与 ingest 一致。"""
    document = Document.objects.create(
        corpus=corpus,
        external_id=bv,
        title=f"{bv} 标题" if title is None else title,
        published_at=published_at,
        source_path=f"{bv}.md",
        content_hash="hash",
        parser_version="md_transcript-test",
        embedding_model="",
        meta={
            "url": f"https://www.bilibili.com/video/{bv}",
            "duration": duration,
            "subtitle": "ai-zh",
        },
    )
    for ordinal, plan in enumerate(build_chunks(text)):
        Chunk.objects.create(
            document=document,
            ordinal=ordinal,
            text=plan.text,
            text_normalized=normalize_for_index(plan.text),
            locator=build_locator(
                corpus_key=corpus.key,
                external_id=bv,
                published_at=published_at,
                chunk=plan,
            ),
        )
    return document




def paragraphs(count: int, lines_each: int) -> str:
    """若干段、每段若干行短句，段间空行——和真实转录的形状一致。"""
    return "\n\n".join(
        "\n".join(f"第{n}段第{i}句话。" for i in range(1, lines_each + 1))
        for n in range(1, count + 1)
    )


def seed_reader_corpus() -> Corpus:
    """给其它测试文件用的一份小语料：三类词条各有命中，首页的名场面因此有卡片。"""
    corpus = make_corpus("lidaxiao")
    make_video(
        corpus,
        "BV1seedA",
        "今天聊聊钻石底\n\n做好人买好股",
        title="钻石底与做好人",
        published_at=date(2024, 3, 1),
    )
    make_video(corpus, "BV1seedB", "美股又涨了", title="美股", published_at=date(2025, 3, 1))
    return corpus
