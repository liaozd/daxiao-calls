"""读者侧的口播全文搜索（fan-corpus-pages tasks 4.1 / 4.2）。

三级级联，不做多路融合（design D1）：原文逐字 → 同音整句 → 分词。每一级都能用一句话
解释「为什么出现这条」。命中以视频为单位计数与分页，每个视频至多取两个命中块（D2）；
点位的独立出现在数据库侧用带边界字符类的正则判定（D3），计数与结果因此是同一个条件。

只读 Chunk / Document。查询只进入参数化的 SQL，拼进 SQL 的只有固定的列名。
命中条件单独跑在块表上（trigram 索引才用得上，见 _hits），语料与年份的作用域在内存里套用。
"""

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from functools import reduce
from operator import and_, or_

from django.db.models import Q
from django.db.models.expressions import RawSQL
from django.utils.safestring import mark_safe

from apps.agent.services.router import BV_RE
from apps.kb.ingest.normalize import to_pinyin
from apps.kb.models import Chunk, Document
from apps.kb.services import corpus as corpus_scope
from apps.kb.services import snippets, transcripts
from apps.kb.services.paging import Page, page_number
from apps.kb.services.retrieval import (
    NUMERIC_NEIGHBOURS,
    escape_like,
    level_variants,
    mentions_form,
    point_levels,
    query_terms,
    strip_points,
)

MIN_LENGTH, MAX_LENGTH = 2, 40
PAGE_SIZE = 10
SNIPPETS_PER_VIDEO = 2
MAX_LABEL_RUNS = 4
# 结果与最新口播同一顺序：发布日期由近及远、日期未知的在后、并列按编号
ORDER_BY = transcripts.ORDER_BY

LEVEL_EXACT = "exact"
LEVEL_PINYIN = "pinyin"
LEVEL_FRAGMENTS = "fragments"
LEVEL_LABELS = {
    LEVEL_EXACT: "原文匹配",
    LEVEL_PINYIN: "同音匹配：字幕里的写法可能不同",
    LEVEL_FRAGMENTS: "分词匹配",
}

_CJK = re.compile(r"[一-鿿]")
# 与问答侧「独立出现」判定同一集合：写法两侧不能是数字或中文数位
_NEIGHBOURS = "".join(sorted(NUMERIC_NEIGHBOURS))


def boundary_pattern(form: str) -> str:
    """点位写法的独立出现，写成数据库能执行的正则：「三千三百」不命中「三千三百五十点」。"""
    return rf"(?:^|[^{_NEIGHBOURS}]){re.escape(form)}(?:[^{_NEIGHBOURS}]|$)"


# ---------------------------------------------------------------- 4.1 查询归一化


@dataclass(frozen=True)
class Plan:
    """一次有效查询的词面形态。"""

    query: str
    bv: str | None  # 查询本身就是一个视频编号
    levels: tuple[int, ...]  # 合理区间内的点位
    residue: str  # 去掉点位读法后剩下的文字
    forms: tuple[str, ...]  # 点位的全部写法（至少两个字）
    fragments: tuple[str, ...]  # 分词片段
    pinyin: str | None  # 同音形态；与原文相同（不含汉字或含点位）时为 None


def plan_query(raw: str) -> Plan | str:
    """查询归一化；不合法时返回原因：blank / too_short / too_long。"""
    query = (raw or "").strip()
    if not query:
        return "blank"
    if len(query) < MIN_LENGTH:
        return "too_short"
    if len(query) > MAX_LENGTH:
        return "too_long"
    empty = Plan(query, bv=None, levels=(), residue="", forms=(), fragments=(), pinyin=None)
    if BV_RE.fullmatch(query):
        return replace(empty, bv=query)

    levels = tuple(point_levels(query))
    # 区间外的数字不是点位，strip_points 原样留着；所以「去掉点位后的文字」只在
    # 确有点位时才不同于整句
    stripped = strip_points(query).strip()
    residue = stripped if levels else ""
    forms: list[str] = []
    for level in levels:
        forms += [form for form in level_variants(level) if len(form) >= 2]
    # 分词片段来自去掉点位后的文字：点位自己由读法召回，不再切成无意义的数字窗口
    fragments = tuple(dict.fromkeys(query_terms(stripped))) if stripped else ()
    pinyin = to_pinyin(query) if not levels and _CJK.search(query) else None
    return Plan(
        query=query,
        bv=None,
        levels=levels,
        residue=residue,
        forms=tuple(dict.fromkeys(forms)),
        fragments=fragments,
        pinyin=pinyin,
    )


# ---------------------------------------------------------------- 4.2 命中条件


class _Matcher:
    """命中条件的构造器：条件是 RawSQL 里的裸列比较，trigram 索引才用得上。

    「至少一组成立」里的每组单独成一条查询，再把结果并起来：几种点位写法写进
    同一条 OR，优化器会按整体选计划、一并退回顺序扫描（全量语料实测 366ms，
    拆开是 130ms）；`require` 是每组都要另外满足的条件（点位之外的文字）。
    """

    def __init__(self) -> None:
        self.annotations: dict[str, RawSQL] = {}
        self.alternatives: list[Q] = []
        self.require = Q()

    def _clause(self, sql: str, param: str) -> Q:
        name = f"probe_{len(self.annotations)}"
        self.annotations[name] = RawSQL(sql, (param,))
        return Q(**{name: True})

    def _group(self, clauses: list[tuple[str, str]]) -> Q:
        return reduce(and_, (self._clause(sql, param) for sql, param in clauses))

    def either(self, groups: list[list[tuple[str, str]] | Q]) -> None:
        """至少一组成立（每组一条查询）；组内的条件要同时成立。"""
        self.alternatives.extend(
            group if isinstance(group, Q) else self._group(group) for group in groups
        )

    def all_of(self, clauses: list[tuple[str, str]]) -> None:
        for sql, param in clauses:
            self.require &= self._clause(sql, param)


def _like(column: str, needle: str) -> tuple[str, str]:
    return f"{column} ILIKE %s", f"%{escape_like(needle)}%"


def _independent(form: str) -> list[tuple[str, str]]:
    """独立出现 = 逐字命中 且 两侧不是数位。

    正则两侧的字符类切不出可用的三元组，索引对它无能为力；先用 ILIKE 把候选块
    缩到少数，再用正则复核，两个条件才会都走索引。
    """
    return [_like("text", form), ("text ~ %s", boundary_pattern(form))]


def _matcher(plan: Plan, level: str) -> _Matcher | None:
    """某一级的命中条件；这一级对当前查询不适用时返回 None。"""
    matcher = _Matcher()
    if level == LEVEL_EXACT:
        if plan.forms:
            matcher.either([_independent(form) for form in plan.forms])
            if plan.residue:
                matcher.all_of([_like("text", plan.residue)])
        else:
            matcher.either([[_like("text", plan.query)]])
    elif level == LEVEL_PINYIN:
        if plan.pinyin is None:
            return None
        matcher.either([[_like("text_normalized", plan.pinyin)]])
    elif plan.fragments:
        # 点位约束保留：分词级也不返回没有提到该点位的视频
        # 点位约束保留：分词级也不返回没有提到该点位的视频
        if plan.forms:
            points = reduce(or_, (matcher._group(_independent(form)) for form in plan.forms))
            matcher.alternatives = [
                matcher._group([_like("text", fragment)]) & points
                for fragment in plan.fragments
            ]
        else:
            matcher.either([[_like("text", fragment)] for fragment in plan.fragments])
    else:
        return None
    return matcher


Hits = dict[int, list[int]]  # 视频编号 → 命中的块编号（按块序号）


def _hits(matcher: _Matcher, visible: set[int]) -> Hits:
    """某一级的命中：单表查块表，再在内存里套用语料作用域。

    条件必须单独跑在 kb_chunk 上。只要把「限定口播语料」写成连接或 IN 子查询，
    优化器就改成按文档逐个扫块、不再用 trigram 索引（全量语料实测 0.3ms → 138ms）。
    结果只有几千行（视频编号, 块编号），放进内存做集合运算是廉价的。
    """
    rows: list[tuple[int, int, int]] = []
    for condition in matcher.alternatives:
        rows.extend(
            Chunk.objects.annotate(**matcher.annotations)
            .filter(condition & matcher.require)
            .values_list("document_id", "id", "ordinal")
        )
    rows.sort(key=lambda row: (row[0], row[2]))
    hits: Hits = {}
    for document_id, chunk_id, _ in rows:
        if document_id in visible:
            hits.setdefault(document_id, []).append(chunk_id)
    return hits


# ---------------------------------------------------------------- 4.4 片段与装配


@dataclass(frozen=True)
class Piece:
    """一个命中块：逐字片段（命中处高亮，已转义）与它在单视频页的位置。"""

    snippet: str
    href: str


@dataclass(frozen=True)
class Entry:
    bv: str
    title: str
    published_at: date | None
    pieces: list[Piece]

    @property
    def href(self) -> str:
        return self.pieces[0].href if self.pieces else f"/videos/{self.bv}/"


@dataclass(frozen=True)
class Result:
    state: str  # invalid / empty_corpus / not_found / results
    plan: Plan | None = None
    reason: str = ""  # invalid 时的原因
    level: str = ""
    total: int = 0
    page: Page = field(default_factory=lambda: Page(1, PAGE_SIZE, 0))
    entries: list[Entry] = field(default_factory=list)
    matched: tuple[str, ...] = ()  # 分词级实际命中的片段
    homophone_extra: int = 0  # 原文级之外、仅同音命中的视频数


def _needles(plan: Plan, level: str, text: str) -> list[str]:
    """这个块里实际命中的写法。数据库已经按条件筛过，这里只为高亮与定位。"""
    if level == LEVEL_EXACT:
        if not plan.forms:
            return [plan.query]
        found = [form for form in plan.forms if mentions_form(text, form)]
        if plan.residue and plan.residue.lower() in text.lower():
            found.append(plan.residue)
        # 正则与 Python 判定若不一致，宁可整块不高亮也不标错位置
        return found or []
    if level == LEVEL_FRAGMENTS:
        return [fragment for fragment in plan.fragments if fragment.lower() in text.lower()]
    return []


def _piece(plan: Plan, level: str, text: str, line_start: int, bv: str) -> Piece:
    """命中块 → 片段：定位首个命中，取它前后几行的逐字窗口，行号换成行锚点。"""
    needles = _needles(plan, level, text)
    span = snippets.homophone_span(text, plan.query) if level == LEVEL_PINYIN else None
    start = span[0] if span else snippets.first_hit(text, needles)
    # 片段是先转义再加高亮标记的 HTML，模板按安全内容渲染
    if start is None:
        return Piece(snippet=mark_safe(snippets.highlight(text, [])), href=f"/videos/{bv}/")
    window_text, offset = snippets.window(text, start)
    if span is None:
        snippet = snippets.highlight(window_text, needles)
    else:
        # 同音命中：只标出读音相同的那几个字
        snippet = snippets.highlight_span(window_text, offset, span[1] - span[0])
    line = line_start + snippets.line_index(text, start)
    return Piece(snippet=mark_safe(snippet), href=f"/videos/{bv}/#L{line}")


def _level_hits(plan: Plan, level: str, visible: set[int]) -> Hits | None:
    """这一级的命中；这一级对当前查询不适用时返回 None。"""
    matcher = _matcher(plan, level)
    return None if matcher is None else _hits(matcher, visible)


def _entries(hits: Hits, page: Page, plan: Plan, level: str) -> tuple[list[Entry], tuple[str, ...]]:
    """本页的视频（由近及远、日期未知的在后）及其至多两个命中块；分词级还给出实际命中的片段。"""
    ordered = (
        Document.objects.filter(id__in=hits)
        .order_by(*ORDER_BY)
        .values_list("id", flat=True)[page.offset : page.offset + page.size]
    )
    ids = list(ordered)
    if not ids:
        return [], ()
    wanted = [
        chunk_id
        for document_id in ids
        for chunk_id in hits[document_id][:SNIPPETS_PER_VIDEO]
    ]
    chunks: dict[int, list[Chunk]] = {}
    for chunk in Chunk.objects.filter(id__in=wanted).order_by("document_id", "ordinal"):
        chunks.setdefault(chunk.document_id, []).append(chunk)
    documents = Document.objects.in_bulk(ids)
    entries: list[Entry] = []
    runs: Counter[str] = Counter()
    for document_id in ids:
        rows, document = chunks.get(document_id), documents.get(document_id)
        if not rows or document is None:
            continue
        bv = document.external_id
        pieces = [
            _piece(
                plan,
                level,
                chunk.text,
                int(chunk.locator.get("line_start") or 1),
                bv,
            )
            for chunk in rows
        ]
        entries.append(Entry(bv, document.title or bv, document.published_at, pieces))
        if level == LEVEL_FRAGMENTS:
            for chunk in rows:
                runs.update(snippets.matched_runs(chunk.text, _needles(plan, level, chunk.text)))
    # 分词级在页面上标明实际命中的片段：取本页里最常见的几个
    matched = tuple(text for text, _ in runs.most_common(MAX_LABEL_RUNS))
    return entries, matched


# ---------------------------------------------------------------- 入口


def run(raw: str, *, year: int | None, match: str = "auto", raw_page=None) -> Result:
    """执行一次搜索。

    `match="pinyin"` 是访客从「另有 N 个视频的字幕写法不同」点进来：单独列出仅同音
    命中的视频。其余情况按 原文 → 同音 → 分词 级联，停在第一个有命中的级别。
    """
    planned = plan_query(raw)
    if isinstance(planned, str):
        return Result(state="invalid", reason=planned)
    plan: Plan = planned
    if plan.bv:
        return Result(state="bv", plan=plan)  # 视频编号直达由视图处理
    if not corpus_scope.transcript_documents().exists():
        return Result(state="empty_corpus", plan=plan)
    visible = corpus_scope.transcript_document_ids(year)

    exact_hits = _level_hits(plan, LEVEL_EXACT, visible)
    assert exact_hits is not None
    pinyin_hits = _level_hits(plan, LEVEL_PINYIN, visible) or {}
    # 写法不同的视频：同音命中、原文却没有命中的那些
    others = set(pinyin_hits) - set(exact_hits)
    level, hits, extra = "", {}, 0
    if match == LEVEL_PINYIN and others:
        # 访客从「另有 N 个视频的字幕写法不同」点进来：单独列出它们
        level = LEVEL_PINYIN
        hits = {document_id: pinyin_hits[document_id] for document_id in others}
    elif exact_hits:
        # 原文有命中时同音不退让，只把「写法不同」的视频数告诉访客
        level, hits, extra = LEVEL_EXACT, exact_hits, len(others)
    elif pinyin_hits:
        level, hits = LEVEL_PINYIN, pinyin_hits
    else:
        fragment_hits = _level_hits(plan, LEVEL_FRAGMENTS, visible)
        if not fragment_hits:
            return Result(state="not_found", plan=plan)
        level, hits = LEVEL_FRAGMENTS, fragment_hits

    total = len(hits)
    page = Page(page_number(raw_page, total=total, size=PAGE_SIZE), PAGE_SIZE, total)
    entries, matched = _entries(hits, page, plan, level)
    return Result(
        state="results",
        plan=plan,
        level=level,
        total=total,
        page=page,
        entries=entries,
        matched=matched,
        homophone_extra=extra,
    )
