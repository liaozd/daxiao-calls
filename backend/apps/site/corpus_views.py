"""读者侧页面（fan-corpus-pages）：最新口播、单视频页、搜索与词条。

这些页面只读已入库的语料（Document / Chunk），不依赖观点数据，也不依赖模型
凭据。访客地址不参与任何逻辑：不按访客限流，也不记录访客。
"""

from dataclasses import replace
from urllib.parse import quote, urlencode

from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from apps.kb.models import Chunk
from apps.kb.services import corpus as corpus_scope
from apps.kb.services import glossary, reader_search, transcripts
from apps.kb.services.paging import Page, page_number

READER_DISCLAIMERS = (
    "字幕由 AI 语音识别生成，可能有误，请以原视频为准。",
    "本页只做公开口播的整理，不构成投资建议。",
)

BILIBILI_VIDEO = "https://www.bilibili.com/video/"


def _source_url(document) -> str:
    """「在 B 站观看」的地址：入库时保留的原始地址；不是 B 站视频页就退回按编号拼。"""
    url = (document.meta or {}).get("url") or ""
    if url.startswith(BILIBILI_VIDEO):
        return url
    return f"{BILIBILI_VIDEO}{document.external_id}"


def _query_string(params: dict) -> str:
    """链接里的查询串：空值不出现（没选年份时不该带一个 year=None）。"""
    return urlencode({key: value for key, value in params.items() if value not in (None, "")})


def _pager(path: str, query: dict, page: Page) -> dict:
    """模板里的「上一页 / 下一页」链接：带着已经归一化的查询参数。

    地址上的非法值（乱写的年份、页码）不会原样被带进下一页；没有对应页时为空，
    模板据此不渲染那个入口。
    """

    def link(number: int) -> str:
        return f"{path}?{_query_string({**query, 'page': number})}"

    return {
        "prev_url": link(page.number - 1) if page.has_prev else None,
        "next_url": link(page.number + 1) if page.has_next else None,
    }


@require_http_methods(["GET"])
def videos(request):
    """最新口播：按时间由近及远的视频列表，可按年份筛选。"""
    year = corpus_scope.parse_year(request.GET.get("year"))
    rows, page, overall = transcripts.list_videos(
        year=year, raw_page=request.GET.get("page")
    )
    return render(
        request,
        "site/videos.html",
        {
            "videos": rows,
            "page": page,
            "overall": overall,
            "year": year,
            "years": transcripts.video_years(),
            **_pager("/videos/", {"year": year}, page),
            "disclaimers": READER_DISCLAIMERS,
        },
    )


@require_http_methods(["GET"])
def video(request, bv: str):
    """单视频页：完整逐字转录，每一行带锚点。"""
    document = transcripts.video_by_bv(bv)
    if document is None:
        raise Http404("语料里没有这个视频")
    groups = transcripts.transcript(document)
    older, newer = transcripts.neighbors(document)
    opening = transcripts.opening(groups)
    title = document.title or document.external_id
    og_title = title
    if document.published_at:
        og_title = f"{document.published_at:%Y-%m-%d} {title}"
    return render(
        request,
        "site/video.html",
        {
            "video": document,
            "groups": groups,
            "older": older,
            "newer": newer,
            "opening": opening,
            "source_url": _source_url(document),
            "og_title": og_title,
            "disclaimers": READER_DISCLAIMERS,
        },
    )


# ---------------------------------------------------------------- 口头禅与主题词条

TERM_PAGE_SIZE = 20

TERM_SCOPE_NOTE = (
    "只按原文逐字匹配：标题或口播正文逐字出现该词的视频各计一次，"
    "字幕里的同音误写不计入。"
)
TERM_DISCLAIMER = "仅为原文提及，不构成对点位成立的判断。"
GLOSSARY_DISCLAIMERS = (*READER_DISCLAIMERS, TERM_DISCLAIMER)


@require_http_methods(["GET"])
def terms(request):
    """词条索引：三类分组，只有有命中的词条。"""
    index = glossary.glossary()
    return render(
        request,
        "site/terms.html",
        {
            "groups": index.groups(),
            "total": index.size,
            "scope_note": TERM_SCOPE_NOTE,
            "disclaimers": GLOSSARY_DISCLAIMERS,
        },
    )


@require_http_methods(["GET"])
def term(request, name: str):
    """词条页：视频数、首末提及日期与按时间由近及远的每一次提及。"""
    found = glossary.find_term(name)
    stats = glossary.glossary(corpus_scope.corpus_version()).get(found) if found else None
    if stats is None:
        raise Http404("没有这个词条")
    year = corpus_scope.parse_year(request.GET.get("year"))
    mentions = stats.mentions if year is None else stats.in_year(year)
    page = Page(
        page_number(request.GET.get("page"), total=len(mentions), size=TERM_PAGE_SIZE),
        TERM_PAGE_SIZE,
        len(mentions),
    )
    rows = mentions[page.offset : page.offset + page.size]
    chunks = Chunk.objects.in_bulk(
        [mention.chunk_id for mention in rows if mention.chunk_id is not None]
    )
    return render(
        request,
        "site/term.html",
        {
            "term": stats,
            "label": glossary.CATEGORY_LABELS[stats.term.category],
            "year": year,
            "year_total": len(mentions) if year is not None else stats.count,
            "years": sorted(
                {m.published_at.year for m in stats.mentions if m.published_at}, reverse=True
            ),
            "entries": [
                glossary.entry_for(stats.term, mention, chunks.get(mention.chunk_id))
                for mention in rows
            ],
            "page": page,
            **_pager(f"/terms/{quote(stats.term.text, safe='')}/", {"year": year}, page),
            "scope_note": TERM_SCOPE_NOTE,
            "summary": f"{stats.count} 个视频提及「{stats.term.text}」",
            "disclaimers": GLOSSARY_DISCLAIMERS,
        },
    )


# ---------------------------------------------------------------- 口播全文搜索

INVALID_MESSAGES = {
    "blank": "请输入要查的词。",
    "too_short": "至少输入两个字。",
    "too_long": "查询最长 40 个字，精简后再试。",
}


@require_http_methods(["GET"])
def search(request):
    """口播全文搜索：原文逐字 → 同音 → 分词，命中以视频为单位。

    结果页声明不被搜索引擎收录：`?q=` 的组合是无穷多的地址，收录只会制造重复页面。
    """
    raw = request.GET.get("q", "")
    year = corpus_scope.parse_year(request.GET.get("year"))
    pinyin_only = request.GET.get("match") == reader_search.LEVEL_PINYIN
    if "q" in request.GET:
        result = reader_search.run(
            raw,
            year=year,
            match="pinyin" if pinyin_only else "auto",
            raw_page=request.GET.get("page"),
        )
    else:
        result = reader_search.Result(state="landing")
    if result.plan and result.plan.bv:
        # 查询本身是一个视频编号：已收录的直接进单视频页
        if transcripts.video_by_bv(result.plan.bv) is not None:
            return redirect("site:video", result.plan.bv)
        result = replace(result, state="bv_missing")

    query = result.plan.query if result.plan else raw.strip()
    params = {"q": query, "year": year, "match": "pinyin" if pinyin_only else ""}
    show_examples = result.state in ("landing", "invalid", "not_found", "bv_missing")
    return render(
        request,
        "site/search.html",
        {
            "result": result,
            "query": query,
            "year": year,
            "years": transcripts.video_years(),
            "pinyin_only": pinyin_only,
            "level_label": reader_search.LEVEL_LABELS.get(result.level, ""),
            "message": INVALID_MESSAGES.get(result.reason, ""),
            "examples": glossary.glossary().suggestions() if show_examples else [],
            "homophone_url": f"/search/?{_query_string({**params, 'match': 'pinyin'})}",
            "back_params": _query_string({"q": query, "year": year}),
            **_pager("/search/", params, result.page),
            "disclaimers": READER_DISCLAIMERS,
        },
        status=400 if result.state == "invalid" else 200,
    )
