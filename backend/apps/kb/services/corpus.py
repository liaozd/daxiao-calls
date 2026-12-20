"""读者侧的语料作用域与版本指纹（fan-corpus-pages task 1.2）。

最新口播、单视频页、搜索与词条只读「在用的口播转录」语料：政策语料不进这些
页面，停用的语料对访客不存在。问答检索的作用域是调用方逐次传入的；这里把
读者页面的那一份固定下来，免得四个入口各写一遍、日后漂移。
"""

from datetime import date

from django.db.models import Count, Max, QuerySet
from django.utils import timezone

from apps.kb.models import Chunk, Corpus, Document


def transcript_documents() -> QuerySet[Document]:
    return Document.objects.filter(
        corpus__is_active=True, corpus__kind=Corpus.Kind.TRANSCRIPT
    )


def transcript_chunks() -> QuerySet[Chunk]:
    return Chunk.objects.filter(
        document__corpus__is_active=True,
        document__corpus__kind=Corpus.Kind.TRANSCRIPT,
    )


def transcript_document_ids(year: int | None = None) -> set[int]:
    """读者页面可见的视频编号集合（可按年份收窄）。

    全文命中是在块表上单表取的（带上语料连接后优化器会弃用 trigram 索引，
    见 reader_search._hits），语料与年份的作用域因此在这里取成集合、在内存里套用。
    语料只有几千篇视频，这个集合很小。
    """
    documents = transcript_documents()
    if year is not None:
        documents = in_year(documents, year)
    return set(documents.values_list("id", flat=True))


def parse_year(raw) -> int | None:
    """地址上的年份参数：四位、不早于 2000、不晚于明年才算数，其余当作没选。"""
    text = str(raw or "").strip()
    if not (text.isdigit() and len(text) == 4):
        return None
    year = int(text)
    if year < 2000 or year > timezone.localdate().year + 1:
        return None
    return year


def in_year(queryset: QuerySet, year: int) -> QuerySet:
    """限定发布年份（含 1 月 1 日与 12 月 31 日）。文档与块两种查询都能用。"""
    prefix = "document__" if queryset.model is Chunk else ""
    return queryset.filter(
        **{
            f"{prefix}published_at__gte": date(year, 1, 1),
            f"{prefix}published_at__lte": date(year, 12, 31),
        }
    )


def corpus_version() -> tuple[int, str]:
    """语料版本指纹：在用的口播转录文档数与最新入库时间。

    语料单独变化时它必须变化——观点数、行情数与运行记录都不反映入库；反过来
    观点或行情变化时它不变，进程内按它缓存的词条索引不必重建。
    """
    summary = transcript_documents().aggregate(total=Count("id"), latest=Max("ingested_at"))
    latest = summary["latest"]
    return summary["total"] or 0, latest.isoformat() if latest else ""
