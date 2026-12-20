"""读者侧的转录页面数据（fan-corpus-pages task 2.1）。

视频列表、按定位符拼回逐字正文、相邻视频。只读 Document / Chunk，不写任何表。
"""

from dataclasses import dataclass

from django.db.models import F, Q, QuerySet

from apps.kb.models import Document
from apps.kb.services import corpus as corpus_scope
from apps.kb.services.paging import Page, page_number

LIST_PAGE_SIZE = 30

# 由近及远；发布日期未知的排在最后，并列时编号大的在前——同一份语料上的
# 分页与「上一条 / 下一条」因此始终是确定的顺序
ORDER_BY = (F("published_at").desc(nulls_last=True), "-id")


@dataclass(frozen=True)
class TranscriptLine:
    number: int  # 1 起行号，与定位符的 line_start 同一坐标系
    text: str
    ordinal: int  # 所在块的序号


@dataclass(frozen=True)
class TranscriptChunk:
    ordinal: int
    line_start: int
    lines: list[TranscriptLine]


def _ordered(queryset: QuerySet[Document]) -> QuerySet[Document]:
    return queryset.select_related("corpus").order_by(*ORDER_BY)


def list_videos(*, year: int | None, raw_page) -> tuple[list[Document], Page, int]:
    """（本页视频，分页信息，不限年份时的总数）。"""
    scoped = corpus_scope.transcript_documents()
    overall = scoped.count()
    if year is not None:
        scoped = corpus_scope.in_year(scoped, year)
    total = scoped.count()
    page = Page(page_number(raw_page, total=total, size=LIST_PAGE_SIZE), LIST_PAGE_SIZE, total)
    rows = list(_ordered(scoped)[page.offset : page.offset + page.size])
    return rows, page, overall


def latest_videos(limit: int = 6) -> list[Document]:
    """首页「最新口播」用的最近几条（按日期取前几条，走索引，不需要缓存）。"""
    return list(_ordered(corpus_scope.transcript_documents())[:limit])


def video_years() -> list[int]:
    """有视频的发布年份，由近及远。发布日期未知的视频不在其中。"""
    return [
        moment.year
        for moment in corpus_scope.transcript_documents().dates(
            "published_at", "year", order="DESC"
        )
    ]


def video_by_bv(bv: str) -> Document | None:
    return _ordered(corpus_scope.transcript_documents()).filter(external_id=bv).first()


def neighbors(document: Document) -> tuple[Document | None, Document | None]:
    """列表顺序里紧挨着的更早一条与更新一条。

    列表由近及远、日期未知的垫底。「更新一条」是列表里排在它前面的一条：
    有日期的视频取日期更大的那些里最近的那个，未知日期的视频先取编号更大的
    未知日期，没有才轮到最早的那个有日期视频。「更早一条」同理取后面的一条：
    日期更小的那些里最近的那个——只有当它已经是最早的有日期视频时，后面跟着
    的才是垫底的未知日期。
    """
    scoped = corpus_scope.transcript_documents()
    published = document.published_at
    if published is not None:
        newer = (
            scoped.filter(
                Q(published_at__gt=published) | Q(published_at=published, id__gt=document.id)
            )
            .order_by("published_at", "id")
            .first()
        )
        older = (
            scoped.filter(
                Q(published_at__lt=published) | Q(published_at=published, id__lt=document.id)
            )
            .order_by(*ORDER_BY)
            .first()
        )
        if older is None:
            older = scoped.filter(published_at__isnull=True).order_by("-id").first()
    else:
        newer = (
            scoped.filter(published_at__isnull=True, id__gt=document.id)
            .order_by("id")
            .first()
        )
        if newer is None:
            newer = scoped.exclude(published_at__isnull=True).order_by("published_at", "id").first()
        older = (
            scoped.filter(published_at__isnull=True, id__lt=document.id).order_by("-id").first()
        )
    return older, newer


def transcript(document: Document) -> list[TranscriptChunk]:
    """按块的顺序取回逐字正文；行号取自定位符，块与块之间是原文的空行。"""
    groups: list[TranscriptChunk] = []
    for chunk in document.chunks.order_by("ordinal"):
        start = int(chunk.locator.get("line_start") or 1)
        lines = [
            TranscriptLine(number=start + offset, text=line, ordinal=chunk.ordinal)
            for offset, line in enumerate(chunk.text.split("\n"))
        ]
        groups.append(
            TranscriptChunk(ordinal=chunk.ordinal, line_start=start, lines=lines)
        )
    return groups


def opening(groups: list[TranscriptChunk], limit: int = 80) -> str:
    """转录开头的摘要（分享卡片用）：换行换成空格，超长截断并加省略号。"""
    text = " ".join(line.text for group in groups for line in group.lines)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
