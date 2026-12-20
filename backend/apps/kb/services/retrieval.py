"""三路检索：关键词、拼音同音、精确定位。

两个实现选择值得说明：

* **中文短查询用子串包含而不是 trigram 相似度。** `pg_trgm` 的 `similarity()` 是
  按两边字符三元组的交集算的：4 字查询对上 400 字块，分母是长文本，相似度恒约 0.01，
  永远过不了默认阈值。trigram 索引在这里的价值是让 `ILIKE '%词%'` 也能走索引。
* **不走 `icontains`。** Django 会生成 `UPPER(text) LIKE UPPER(%s)`，套了 `upper()`
  之后 `gin_trgm_ops` 索引用不上，19250 块会退化成顺序扫描。这里用
  `RawSQL("text ILIKE %s")` 让 SQL 保持裸列比较。
"""

import re
from dataclasses import dataclass
from datetime import date as date_cls
from typing import Any

from django.conf import settings
from django.db.models import Q
from django.db.models.expressions import RawSQL

from apps.agent.services.router import BV_RE, POINT_RE, Extracted, extract
from apps.kb.ingest.normalize import normalize_for_index
from apps.kb.models import Chunk
from apps.kb.services.levels import is_valid_point_level
from apps.kb.services.ranking import RetrievalOutcome, retrieve

# 语义检索在块未嵌入时不可用：返回不可用而不是空结果，
# 否则「还没算向量」会被上层读成「语料里没有相关内容」。
VECTOR_UNAVAILABLE = "语料尚未计算向量（chunk.embedding 为空），语义检索通道不可用"


@dataclass(frozen=True)
class Hit:
    key: str
    chunk_id: int
    text: str  # 永远是原文：命中依据是拼音层，但返回给引用校验的必须是逐字原文
    locator: dict[str, Any]
    external_id: str
    title: str
    published_at: date_cls | None
    rank: int


def _escape_like(pattern: str) -> str:
    """转义 LIKE 通配符。

    不转义的话，查询「100%」会把 `%` 当成通配符，召回完全无关的块；
    这是行为错误而不是报错，事后极难察觉。
    """
    out = []
    for char in pattern:
        out.append("\\" + char if char in {"%", "_", "\\"} else char)
    return "".join(out)


def _base_queryset(
    *,
    corpus_keys: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    external_id: str | None = None,
) -> Q:
    """语料作用域与过滤：跨语料时每条命中自带 corpus/external_id，不混源。"""
    query = Q(document__corpus__is_active=True)
    if corpus_keys:
        query &= Q(document__corpus__key__in=corpus_keys)
    if external_id:
        query &= Q(document__external_id=external_id)
    if date_from:
        query &= Q(document__published_at__gte=date_from)
    if date_to:
        query &= Q(document__published_at__lte=date_to)
    return query


# 问句里的功能词。中文没有分词器，靠停词把问句削成可检索的实词片段。
_STOPWORDS = (
    "李大霄", "他", "她", "说过", "说", "讲过", "提到", "有没有", "是否", "怎么",
    "什么", "为什么", "哪些", "哪个", "请问", "告诉", "认为", "觉得", "吗", "呢",
    "的", "了", "是", "在", "和", "与", "对", "就", "也", "都", "要", "会", "吧",
    "啊", "呀", "吧", "过", "个", "这", "那", "什么", "多少", "一次", "一下",
)


def query_terms(text: str, *, min_len: int = 2, max_len: int = 3, cap: int = 12) -> list[str]:
    """把自由问句削成可检索的词面片段。

    整句做子串包含是行不通的：「李大霄说过3300点是底部吗」永远不会逐字出现在口播里。
    这里按标点与停词切开，再对每段中文滑窗出 2–3 字片段——与既有管线
    「三字切分」同一思路，且不需要引入分词依赖。
    """
    stripped = _strip_points(text or "")
    pieces = re.split(r"[\s，。、！？；：,.!?;:\"'“”‘’()（）【】]+", stripped)
    terms: list[str] = []
    for piece in pieces:
        run = piece
        for stop in _STOPWORDS:
            run = run.replace(stop, " ")
        for token in run.split():
            # 保留整词，同时补滑窗片段：整词命中权重高，片段负责召回
            if len(token) >= min_len and token not in terms:
                terms.append(token)
            for size in range(min_len, max_len + 1):
                for start in range(0, max(0, len(token) - size + 1)):
                    window = token[start : start + size]
                    if len(window) == size and window not in terms:
                        terms.append(window)
        if len(terms) >= cap:
            break
    return terms[:cap]


def _materialize(rows, k: int) -> list[Hit]:
    hits: list[Hit] = []
    for position, (pk, text, _normalized, locator, ext, title, published) in enumerate(rows):
        hits.append(
            Hit(
                key=f"chunk:{pk}", chunk_id=pk, text=text, locator=locator, external_id=ext,
                title=title or "", published_at=published, rank=position,
            )
        )
        if len(hits) >= k:
            break
    return hits


def _ranked(
    qs,
    terms: list[str],
    *,
    field: str,
    k: int,
    probe_cap: int = 600,
    score_column: str = "text",
) -> list[Hit]:
    """OR 召回 + 命中片段数打分。

    单条 ILIKE 只能表达「含某个词」，无法表达「含得越多越相关」；
    所以先用索引把候选压到 probe_cap 行（按日期倒序，天然偏向近期），
    再在 Python 里按命中的不同片段数重排。

    ``score_column`` 必须与 ``field`` 是同一列：同音通道按拼音形态过滤，
    若仍拿原文重排，拼音词永远匹配不上，通道会静默返回空。
    """
    columns = (
        "id", "text", "text_normalized", "locator", "document__external_id",
        "document__title", "document__published_at",
    )
    if not terms:
        # 没有词面条件时按作用域直接列内容（日期倒序）：
        # 「BV1xxx 说过什么」这类问题里，过滤条件本身就是答案的范围
        rows = qs.order_by("-document__published_at", "ordinal").values_list(*columns)[:k]
        return _materialize(rows, k)
    conditions = Q()
    annotations = {}
    for index, term in enumerate(terms):
        name = f"probe_{index}"
        annotations[name] = RawSQL(f'{field} ILIKE %s', (f"%{_escape_like(term)}%",))
        conditions |= Q(**{name: True})
    rows = (
        qs.annotate(**annotations)
        .filter(conditions)
        .order_by("-document__published_at")
        .values_list(*columns)[:probe_cap]
    )
    scored: list[tuple[int, int, Hit]] = []
    for position, (pk, text, normalized, locator, ext, title, published) in enumerate(rows):
        haystack = (normalized if score_column == "text_normalized" else text).lower()
        matched = sum(1 for term in terms if term.lower() in haystack)
        if not matched:
            continue
        scored.append((matched, position, Hit(
            key=f"chunk:{pk}", chunk_id=pk, text=text, locator=locator, external_id=ext,
            title=title or "", published_at=published, rank=position,
        )))
    # 命中片段数多的排前；同分时保持日期倒序
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [hit for _, _, hit in scored[:k]]


def keyword_channel(query: str, *, k: int = 24, **scope) -> list[Hit]:
    """词面通道：单个词按整词查，问句则先切成片段。"""
    text = query.strip()
    scope_q = _base_queryset(**scope)
    if not text:
        # 无词面条件时只有在作用域足够窄（点名了某篇文档）才列出内容，
        # 否则等于把整个语料倒出来
        if not scope.get("external_id"):
            return []
        return _ranked(Chunk.objects.filter(scope_q), [], field="kb_chunk.text", k=k)
    terms = [text] if len(text) <= 4 else query_terms(text)
    return _ranked(Chunk.objects.filter(scope_q), terms, field="kb_chunk.text", k=k)


def pinyin_channel(query: str, *, k: int = 24, **scope) -> list[Hit]:
    """同音通道：查询侧转成拼音形态，在 text_normalized 上做同样的片段匹配。

    语料正文一个字节都不改——逐字引用闸门需要原文作为事实源，改了就无从校验。
    """
    text = query.strip()
    if not text:
        return []
    terms = [normalize_for_index(text)] if len(text) <= 4 else [
        normalize_for_index(term) for term in query_terms(text)
    ]
    terms = [term for term in terms if term]
    qs = Chunk.objects.filter(_base_queryset(**scope))
    return _ranked(
        qs, terms, field="kb_chunk.text_normalized", k=k, score_column="text_normalized"
    )


def vector_status(**scope) -> tuple[bool, str]:
    """语义通道可用性。未嵌入时明确不可用，而不是静默返回空。"""
    qs = Chunk.objects.filter(_base_queryset(**scope))
    total = qs.count()
    embedded = qs.filter(embedding__isnull=False).count()
    if total == 0:
        return False, "该作用域下没有任何块"
    if embedded == 0:
        return False, VECTOR_UNAVAILABLE
    if embedded < total:
        return True, f"仅 {embedded}/{total} 块已嵌入，语义召回不完整"
    return True, "可用"


_CN_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")
_CN_UNITS = {4: ("千", "百", "十", ""), 3: ("百", "十", ""), 5: ("万", "千", "百", "十", "")}


def level_variants(level: int) -> list[str]:
    """一个点位在口播里的可能写法。

    只用阿拉伯数字过滤是错的：转录里说的是「三千三百点」「三千三」，
    而 index 里的 3300 只出现在标题与我们的查询里。按数字过滤会把
    全部真实命中筛光，表现却是「语料里没有相关内容」——一个彻底的误报。
    """
    digits = str(level)
    forms = [digits, digits.translate(_CN_DIGITS)]
    units = _CN_UNITS.get(len(digits))
    if units:
        spoken = ""
        for char, unit in zip(digits, units, strict=True):
            if char == "0":
                continue
            spoken += char.translate(_CN_DIGITS) + unit
        if spoken:
            forms.append(spoken)
            # 「三千三百」常省作「三千三」：末位单位去掉的写法也认
            forms.append(spoken.rstrip("十百千万"))
    return list(dict.fromkeys(forms))


def _in_range(level: int) -> bool:
    cfg = settings.RETRIEVAL
    return is_valid_point_level(
        level, min_level=cfg["point_level_min"], max_level=cfg["point_level_max"]
    )


def _levels(found: Extracted) -> list[int]:
    """只认落在合理指数区间内的点位。

    「涨了500点」是点数变动而非指数点位：越界数字按普通文本走词面通道，
    既不做读法扩展也不做过滤 —— 当成点位会把真正相关的块筛光。
    """
    return [level for level in found.levels if _in_range(level)]


def _strip_points(text: str) -> str:
    """摘掉合理区间内的点位读法；越界数字原样留下交给词面通道。"""
    out: list[str] = []
    cursor = 0
    for match in POINT_RE.finditer(text):
        if not _in_range(int(match.group(1))):
            continue
        out.append(text[cursor : match.start()])
        out.append(" ")
        cursor = match.end()
    out.append(text[cursor:])
    return "".join(out)


# 点位写法的两侧若紧邻数字或中文数位，说明它是更长数字的一部分
_NUMERIC_NEIGHBOURS = set("0123456789零一二三四五六七八九十百千万")


def _mentions(text: str, form: str) -> bool:
    """点位写法是否真的独立出现。

    不看边界的话，「三千三百」会把「三千三百五十点」也算作命中 ——
    等于把 3350 当成 3300 返回，正是精确匹配要杜绝的。
    """
    start = 0
    while (index := text.find(form, start)) != -1:
        before = text[index - 1] if index > 0 else ""
        after = text[index + len(form) :][:1]
        if before not in _NUMERIC_NEIGHBOURS and after not in _NUMERIC_NEIGHBOURS:
            return True
        start = index + 1
    return False


def _level_filter(question: str, hits: list[Hit]) -> list[Hit]:
    """点位匹配：查询含具体点位时，只保留正文出现该点位任一写法的块。

    不做近似匹配——问 3300 点却返回讲 3350 点的块，是在替用户改写问题。
    """
    levels = _levels(extract(question))
    if not levels:
        return hits
    variants = [form for level in levels for form in level_variants(level)]
    return [hit for hit in hits if any(_mentions(hit.text, form) for form in variants)]


@dataclass(frozen=True)
class SearchResults:
    """融合结果。

    `RetrievalOutcome` 里只有 FusedHit（key + 分数 + 命中通道），正文与定位符
    留在 hits 里——两者分开是因为融合阶段只关心排序，把大块文本带进打分
    会让一次排序复制几十 KB 字符串。
    """

    outcome: RetrievalOutcome
    hits: dict[str, Hit]
    vector: tuple[bool, str]
    scopes: dict[str, Any]

    def ranked(self) -> list[tuple[Hit, Any]]:
        return [
            (self.hits[item.key], item)
            for item in self.outcome.effective
            if item.key in self.hits
        ]


def search(
    question: str,
    *,
    k_keyword: int = 24,
    k_pinyin: int = 24,
    k_fused: int = 8,
    rrf_k: int = 60,
    low_relevance_threshold: float = 0.0,
    **scope,
) -> SearchResults:
    """融合检索入口。

    精确通道不是「第三路打分」，而是过滤器：它把候选缩到与硬线索相容的块，
    再让关键词与拼音两路在其中排序。点位这类条件宁可少返回，也不返回相近但不同的数。
    """
    text = question.strip()
    found = extract(text)
    levels = _levels(found)
    scopes = {"levels": levels, "dates": list(found.dates), **_hard_scopes(found), **scope}
    external_id = scopes.get("external_id")
    db_scope = {
        key: scopes[key] for key in ("corpus_keys", "date_from", "date_to", "external_id")
        if scopes.get(key)
    }

    by_key: dict[str, Hit] = {}
    rankings: dict[str, list[str]] = {}

    # 有 BV 号时用编号本身做词面检索：正文里可能直接念到编号
    # 先剥掉 BV（它是过滤器）再剥掉点位（正文里是中文读法），剩下才是真正的词面条件
    residue = _strip_points(BV_RE.sub(" ", text).strip()).strip()
    probe = residue or text
    candidates = keyword_channel(probe, k=k_keyword, **db_scope)
    if not candidates and probe != text:
        candidates = keyword_channel(text, k=k_keyword, **db_scope)
    if not candidates and external_id:
        # 只有编号、没有其它词：把该视频的块按顺序交出去
        candidates = keyword_channel("", k=k_keyword, **db_scope)

    # 点位读法也要单独探一次：正文写「三千三百点」而查询里是 3300，
    # 只按削掉数字后的句子检索会让候选集压根不含真正回答该问题的块
    for level in levels:
        for form in level_variants(level):
            if len(form) < 2:
                continue
            for hit in keyword_channel(form, k=k_keyword, **db_scope):
                candidates.append(hit)
            if len(candidates) >= k_keyword:
                break
        if len(candidates) >= k_keyword:
            break
    # 去重并保序
    seen: set[str] = set()
    unique = []
    for hit in candidates:
        if hit.key not in seen:
            seen.add(hit.key)
            unique.append(hit)
    candidates = unique[: k_keyword * 2]

    if candidates:
        by_key.update({hit.key: hit for hit in candidates})
        rankings["keyword"] = [hit.key for hit in candidates]

    pinyin = pinyin_channel(residue or text, k=k_pinyin, **db_scope)
    if pinyin:
        by_key.update({hit.key: hit for hit in pinyin})
        rankings["pinyin"] = [hit.key for hit in pinyin]

    # 点位过滤作用于全部候选：问 3300 点就不该返回只讲 3350 点的块
    allowed = {hit.key for hit in _level_filter(text, list(by_key.values()))}
    if levels:
        rankings = {
            name: [key for key in keys if key in allowed] for name, keys in rankings.items()
        }
        rankings = {name: keys for name, keys in rankings.items() if keys}

    outcome = retrieve(
        rankings,
        rrf_k=rrf_k,
        low_relevance_threshold=low_relevance_threshold,
        top_k=k_fused,
    )
    return SearchResults(
        outcome=outcome,
        hits=by_key,
        vector=vector_status(**db_scope),
        scopes=scopes,
    )


def _hard_scopes(found: Extracted) -> dict[str, Any]:
    """把问题里的硬线索转成过滤条件（视频编号）。点位与日期另作他用。"""
    return {"external_id": found.bv[0]} if found.bv else {}


# ---------------------------------------------------------------- 读者侧复用的公开名
# 粉丝搜索页与词条页必须和问答共用同一份词面逻辑，两边对「3300 点」才给出同一组
# 命中。这里只给出公开名字，私有实现一行不动。

NUMERIC_NEIGHBOURS = _NUMERIC_NEIGHBOURS
escape_like = _escape_like
mentions_form = _mentions
strip_points = _strip_points


def point_levels(text: str) -> list[int]:
    """文本里落在合理指数区间内的点位，去重保序。"""
    return list(dict.fromkeys(_levels(extract(text))))
