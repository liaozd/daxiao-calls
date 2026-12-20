"""口头禅与主题词条（fan-corpus-pages tasks 3.1 / 3.2）。

词典是代码常量：三类、只有词面、不带任何评价文字。统计只做原文逐字匹配——视频
标题或口播正文出现该词的视频各计一次，同音误写不计入（这是口径，页面上写明）。

索引在进程内按语料版本构建：约 50 个词、合计一万多条记录，占几 MB；每次请求
比对版本指纹，语料变化即重建。不建表、不走缓存中间件。
"""

import threading
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from urllib.parse import quote

from django.db.models.expressions import RawSQL
from django.utils.safestring import mark_safe

from apps.claims.constants import FAMOUS_TERMS
from apps.kb.models import Chunk
from apps.kb.services import corpus as corpus_scope
from apps.kb.services import snippets
from apps.kb.services.retrieval import escape_like


class Category(StrEnum):
    SLOGAN = "slogan"
    NAMED = "named"
    TOPIC = "topic"


CATEGORY_LABELS = {
    Category.SLOGAN: "口头禅",
    Category.NAMED: "名底名顶",
    Category.TOPIC: "主题",
}

# 初始词条取自全量转录的只读统计（提及的视频数）。词典是内容配置：维护者在
# 这里增删词条即可，不需要改规格。
SLOGANS = (
    "做好人", "买好股", "得好报", "好股票", "好公司", "龙头",
    "核心资产", "优质资产", "中国资产", "中国股市",
)
TOPICS = (
    "散户", "美股", "美债", "港股", "恒生", "A股", "红利", "黄金", "国债",
    "房地产", "科技股", "人工智能", "银行", "券商", "基金", "ETF", "牛市",
    "熊市", "反弹", "人民币", "降息", "关税", "IPO", "芯片", "抄底",
)


@dataclass(frozen=True)
class Term:
    text: str
    category: Category


def _terms() -> tuple[Term, ...]:
    terms = [Term(text, Category.SLOGAN) for text in SLOGANS]
    # 名底名顶与观点域的名场面词典同源：两边不会各有一份名单
    terms += [Term(text, Category.NAMED) for text in FAMOUS_TERMS]
    terms += [Term(text, Category.TOPIC) for text in TOPICS]
    return tuple(terms)


TERMS: tuple[Term, ...] = _terms()
_LOOKUP = {term.text.casefold(): term for term in TERMS}


def find_term(raw: str) -> Term | None:
    """词条地址不分大小写：「IPO」与「ipo」是同一个词条。"""
    return _LOOKUP.get((raw or "").strip().casefold())


@dataclass(frozen=True)
class Source:
    """一篇文档在索引里需要的那几项。"""

    id: int
    bv: str
    title: str
    published_at: date | None


@dataclass(frozen=True)
class Mention:
    document_id: int
    bv: str
    title: str
    published_at: date | None
    chunk_id: int | None  # 首个命中块；只在标题里命中的没有
    line_start: int | None


def _mention_order(mention: Mention) -> tuple:
    """与视频列表同一个顺序：由近及远，日期未知的在后，并列按编号倒序。"""
    if mention.published_at is None:
        return (1, 0, -mention.document_id)
    return (0, -mention.published_at.toordinal(), -mention.document_id)


@dataclass(frozen=True)
class TermStats:
    term: Term
    mentions: tuple[Mention, ...]  # 已按 _mention_order 排好

    @property
    def count(self) -> int:
        return len(self.mentions)

    @property
    def first_date(self) -> date | None:
        dated = [m.published_at for m in self.mentions if m.published_at is not None]
        return min(dated) if dated else None

    @property
    def last_date(self) -> date | None:
        dated = [m.published_at for m in self.mentions if m.published_at is not None]
        return max(dated) if dated else None

    def in_year(self, year: int) -> tuple[Mention, ...]:
        return tuple(m for m in self.mentions if m.published_at and m.published_at.year == year)


@dataclass(frozen=True)
class GlossaryIndex:
    stats: dict[str, TermStats]  # 键是词面；只有有命中的词条

    def get(self, term: Term) -> TermStats | None:
        return self.stats.get(term.text)

    @property
    def size(self) -> int:
        return len(self.stats)

    def groups(self) -> list[tuple[str, list[TermStats]]]:
        """按类别分组；同类内视频数多的在前，并列按词面。没有命中的类别不出现。"""
        grouped: list[tuple[str, list[TermStats]]] = []
        for category in Category:
            rows = sorted(
                (stats for stats in self.stats.values() if stats.term.category is category),
                key=lambda stats: (-stats.count, stats.term.text),
            )
            if rows:
                grouped.append((CATEGORY_LABELS[category], rows))
        return grouped

    def top(self, per_category: int = 3) -> list[TermStats]:
        """首页名场面用的卡片：每类取视频数最多的几个。"""
        return [stats for _, rows in self.groups() for stats in rows[:per_category]]

    def suggestions(self, limit: int = 8) -> list[Term]:
        """搜索页的示例词条：全库视频数最多的几个。"""
        ranked = sorted(self.stats.values(), key=lambda stats: (-stats.count, stats.term.text))
        return [stats.term for stats in ranked[:limit]]


def assemble(
    sources: list[Source],
    body_hits: dict[str, list[tuple[int, int]]],
    locators: dict[int, dict],
) -> dict[str, TermStats]:
    """纯函数：把「哪些视频的正文命中了哪个词（首个命中块）」并入标题命中，按词条成表。

    `body_hits`：词面 → [(文档编号, 首个命中块编号)]；`locators`：块编号 → 定位符。
    零命中的词条不进结果——它们不该出现在任何列表里。
    """
    by_id = {source.id: source for source in sources}
    folded_titles = [(source.id, source.title.casefold()) for source in sources]
    index: dict[str, TermStats] = {}
    for term in TERMS:
        # 文档编号 → 首个命中块；只在标题里命中的没有块
        found: dict[int, int | None] = {}
        for document_id, chunk_id in body_hits.get(term.text, ()):
            found.setdefault(document_id, chunk_id)  # 同一视频多处提及只计一次
        folded = term.text.casefold()
        for document_id, title in folded_titles:
            if document_id not in found and folded in title:
                found[document_id] = None
        if not found:
            continue
        mentions = [
            Mention(
                document_id=document_id,
                bv=by_id[document_id].bv,
                title=by_id[document_id].title,
                published_at=by_id[document_id].published_at,
                chunk_id=chunk_id,
                line_start=locators.get(chunk_id, {}).get("line_start"),
            )
            for document_id, chunk_id in found.items()
        ]
        index[term.text] = TermStats(term, tuple(sorted(mentions, key=_mention_order)))
    return index


def load_index() -> dict[str, TermStats]:
    """走索引的逐字查询：每个词条一次 ILIKE，取「命中的视频与首个命中块」。"""
    documents = corpus_scope.transcript_documents()
    sources = [
        Source(pk, bv, title, published_at)
        for pk, bv, title, published_at in documents.values_list(
            "id", "external_id", "title", "published_at"
        )
    ]
    visible = {source.id for source in sources}
    body_hits: dict[str, list[tuple[int, int]]] = {}
    for term in TERMS:
        # 命中单独跑在块表上：带上语料连接后优化器会弃用 trigram 索引
        # （见 reader_search._hits），作用域在这里按视频编号套用
        rows = (
            Chunk.objects.annotate(hit=RawSQL("text ILIKE %s", (f"%{escape_like(term.text)}%",)))
            .filter(hit=True)
            .values_list("document_id", "id")
            .order_by("document_id", "ordinal")
        )
        first: dict[int, int] = {}
        for document_id, chunk_id in rows:
            if document_id in visible:
                first.setdefault(document_id, chunk_id)  # 同一视频多处提及只取最靠前的块
        body_hits[term.text] = list(first.items())
    wanted = {chunk_id for hits in body_hits.values() for _, chunk_id in hits}
    locators = dict(Chunk.objects.filter(id__in=wanted).values_list("id", "locator"))
    return assemble(sources, body_hits, locators)


BILIBILI_VIDEO = "https://www.bilibili.com/video/"


def entry_for(term: Term, mention: Mention, chunk: Chunk | None) -> dict:
    """词条页与首页名场面共用的一条提及：逐字片段（命中处高亮）与两个跳转入口。"""
    href = f"/videos/{mention.bv}/"
    if chunk is None:
        # 只在标题里命中：片段就是标题，链接到单视频页开头
        snippet = snippets.highlight(mention.title, [term.text])
    else:
        found = snippets.locate(chunk.text, term.text)
        if found is None:
            snippet = snippets.highlight(chunk.text, [term.text])
        else:
            text, _ = snippets.window(chunk.text, found[0])
            snippet = snippets.highlight(text, [term.text])
            line = (mention.line_start or 1) + snippets.line_index(chunk.text, found[0])
            href += f"#L{line}"
    return {
        "bv": mention.bv,
        "title": mention.title or mention.bv,
        "date": mention.published_at,
        "snippet": mark_safe(snippet),
        "href": href,
        "source_url": f"{BILIBILI_VIDEO}{mention.bv}",
    }


def home_cards(per_category: int = 3) -> list[dict]:
    """首页名场面的卡片：每类取视频数最多的几个词条，各带一条最新的提及作为示例。"""
    index = glossary()
    tops = index.top(per_category)
    wanted = [
        stats.mentions[0].chunk_id
        for stats in tops
        if stats.mentions and stats.mentions[0].chunk_id is not None
    ]
    chunks = Chunk.objects.in_bulk(wanted)
    cards = []
    for stats in tops:
        latest = stats.mentions[0]
        cards.append(
            {
                "text": stats.term.text,
                "label": CATEGORY_LABELS[stats.term.category],
                "count": stats.count,
                "first_date": stats.first_date,
                "last_date": stats.last_date,
                "href": f"/terms/{quote(stats.term.text, safe='')}/",
                "example": entry_for(stats.term, latest, chunks.get(latest.chunk_id)),
            }
        )
    return cards


# 进程内缓存：键只有一个（读者页面只读口播转录这一类语料）。
# 版本比对放在锁外：命中缓存时每次请求只付一次指纹查询的代价。
_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple, GlossaryIndex]] = {}
_CACHE_KEY = "transcripts"


def _version() -> tuple:
    return corpus_scope.corpus_version()


def _load() -> dict[str, TermStats]:
    return load_index()


def glossary(version: tuple | None = None) -> GlossaryIndex:
    """当前语料版本下的词条索引；版本变化即重建，并发首访只构建一次。

    `version`：调用方这一请求里已经取过语料版本指纹时传进来，省一次查询。
    """
    version = version if version is not None else _version()
    cached = _CACHE.get(_CACHE_KEY)
    if cached is not None and cached[0] == version:
        return cached[1]
    with _LOCK:
        cached = _CACHE.get(_CACHE_KEY)
        if cached is not None and cached[0] == version:
            return cached[1]
        index = GlossaryIndex(_load())
        _CACHE[_CACHE_KEY] = (version, index)
        return index
