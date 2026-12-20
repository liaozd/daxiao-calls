"""读者侧（fan-corpus-pages）不连库的那部分逻辑。

公开名、地址参数解析、查询归一化、片段高亮、进程内词条索引——这些都是纯函数或
只吃内存数据，单元层即可验证。要打到真实 Postgres 的断言在 test_corpus_pages_db.py。
"""

import re
import threading
import time
from datetime import date

from apps.claims.constants import FAMOUS_TERMS
from apps.kb.services import glossary, reader_search, retrieval, snippets
from apps.kb.services.corpus import parse_year
from apps.kb.services.paging import Page, page_number
from apps.kb.services.retrieval import (
    NUMERIC_NEIGHBOURS,
    escape_like,
    mentions_form,
    point_levels,
    strip_points,
)
from apps.kb.services.transcripts import TranscriptChunk, TranscriptLine, opening

# ---------------------------------------------------------------- 1.1 公开名


def test_public_names_are_the_same_logic_as_private_ones():
    """公开名是同一个对象，不是另抄一份：两边对同一输入不可能给出不同结果。"""
    assert escape_like is retrieval._escape_like
    assert mentions_form is retrieval._mentions
    assert strip_points is retrieval._strip_points
    assert NUMERIC_NEIGHBOURS is retrieval._NUMERIC_NEIGHBOURS


def test_point_levels_keeps_only_valid_levels_deduped_in_order():
    assert point_levels("站上3300点，涨了500点，再到3300点") == [3300]
    assert point_levels("先看3500点后看3000点") == [3500, 3000]
    # 中文读法不在这里扩展：那是搜索层按读法召回时做的事
    assert point_levels("三千点附近") == []
    assert point_levels("") == []


# ---------------------------------------------------------------- 1.2 地址参数


def test_parse_year_accepts_only_plausible_four_digit_years():
    assert parse_year("2024") == 2024
    assert parse_year(" 2024 ") == 2024
    assert parse_year(2024) == 2024


def test_parse_year_ignores_anything_else():
    for raw in ("", None, "26aa", "199", "20245", "1999", "9999", "明年", "-1"):
        assert parse_year(raw) is None, raw


# ---------------------------------------------------------------- 2.x 分页与摘要


def test_page_number_falls_back_to_the_first_page():
    assert page_number("2", total=23, size=10) == 2
    assert page_number("3", total=23, size=10) == 3
    for raw in ("", None, "0", "-1", "x", "4", "99"):
        assert page_number(raw, total=23, size=10) == 1, raw


def test_page_knows_its_neighbours():
    first = Page(number=1, size=10, total=23)
    assert (first.pages, first.offset, first.has_prev, first.has_next) == (3, 0, False, True)
    last = Page(number=3, size=10, total=23)
    assert (last.offset, last.has_prev, last.has_next) == (20, True, False)
    empty = Page(number=1, size=10, total=0)
    assert (empty.pages, empty.has_prev, empty.has_next) == (1, False, False)


def _groups(*chunks: list[tuple[int, str]]) -> list[TranscriptChunk]:
    """把「(行号, 文字)」列表拼成单视频页用的块结构。"""
    return [
        TranscriptChunk(
            ordinal=ordinal,
            line_start=lines[0][0],
            lines=[TranscriptLine(number, text, ordinal) for number, text in lines],
        )
        for ordinal, lines in enumerate(chunks)
    ]


def test_opening_flattens_lines_and_truncates_with_an_ellipsis():
    groups = _groups([(1, "第一句。"), (2, "  第二句。 ")], [(4, "第三句。")])
    assert opening(groups) == "第一句。 第二句。 第三句。"
    long = opening(_groups([(1, "字" * 100)]), limit=80)
    assert len(long) == 80 and long.endswith("…") and long.startswith("字" * 10)


# ---------------------------------------------------------------- 3.1 词典


def test_dictionary_has_three_categories_without_duplicates():
    categories = {term.category for term in glossary.TERMS}
    assert categories == set(glossary.Category)
    texts = [term.text for term in glossary.TERMS]
    assert len(texts) == len(set(texts))
    assert all(term.text and not any(ch.isspace() for ch in term.text) for term in glossary.TERMS)
    # 名底名顶与观点域的名场面词典同源
    named = {term.text for term in glossary.TERMS if term.category is glossary.Category.NAMED}
    assert named == set(FAMOUS_TERMS)


def test_find_term_ignores_case_and_surrounding_space():
    assert glossary.find_term("ipo") is glossary.find_term("IPO")
    assert glossary.find_term(" 钻石底 ") is not None
    assert glossary.find_term("不存在的词") is None
    assert glossary.find_term("") is None


# ---------------------------------------------------------------- 3.2 索引的成表与缓存


def _sources(*rows: tuple[int, str, date | None]) -> list[glossary.Source]:
    return [
        glossary.Source(number, f"BV{number}", title, published)
        for number, title, published in rows
    ]


def test_assemble_counts_videos_and_merges_title_hits():
    sources = _sources(
        (1, "钻石底来了", date(2024, 1, 1)),
        (2, "普通复盘", date(2025, 6, 1)),
        (3, "钻石底与地球顶", None),  # 只在标题里命中，且日期未知
        (4, "无关", date(2026, 1, 1)),
    )
    body_hits = {"钻石底": [(2, 11), (2, 12), (1, 10)]}  # 视频 2 的正文里有两处命中
    locators = {10: {"line_start": 5}, 11: {"line_start": 9}, 12: {"line_start": 20}}

    index = glossary.assemble(sources, body_hits, locators)
    stats = index["钻石底"]

    # 同一视频多处提及只计一次：正文命中的 2 个视频 + 只在标题里命中的 1 个
    assert stats.count == 3
    by_document = {mention.document_id: mention for mention in stats.mentions}
    assert (by_document[2].chunk_id, by_document[2].line_start) == (11, 9)  # 首个命中块
    assert by_document[1].chunk_id == 10
    assert by_document[3].chunk_id is None and by_document[3].line_start is None
    # 首末日期取有日期的视频的最早与最晚；未知日期的计入视频数但不参与
    assert (stats.first_date, stats.last_date) == (date(2024, 1, 1), date(2025, 6, 1))
    # 顺序与视频列表一致：由近及远，日期未知的在后
    assert [mention.document_id for mention in stats.mentions] == [2, 1, 3]
    assert [m.document_id for m in stats.in_year(2024)] == [1]
    # 标题里的「地球顶」计入自己的词条；没有任何视频命中的词条不在索引里
    assert [m.document_id for m in index["地球顶"].mentions] == [3]
    assert "黄金坑" not in index and "ETF" not in index

    grouped = glossary.GlossaryIndex(index).groups()
    assert [label for label, _ in grouped] == ["名底名顶"]
    assert [stats.term.text for stats in grouped[0][1]] == ["钻石底", "地球顶"]  # 视频数多的在前


def test_index_is_rebuilt_when_the_corpus_version_changes(monkeypatch):
    versions = iter([(1, "a"), (1, "a"), (2, "b")])
    builds = []
    monkeypatch.setattr(glossary, "_version", lambda: next(versions))
    monkeypatch.setattr(glossary, "_load", lambda: builds.append(1) or {})
    monkeypatch.setattr(glossary, "_CACHE", {})

    first = glossary.glossary()
    assert glossary.glossary() is first and len(builds) == 1
    assert glossary.glossary() is not first and len(builds) == 2


def test_concurrent_first_access_builds_only_once(monkeypatch):
    started = threading.Event()
    calls = []

    def slow_load():
        calls.append(threading.current_thread().name)
        started.set()
        time.sleep(0.05)
        return {}

    monkeypatch.setattr(glossary, "_version", lambda: (7, "x"))
    monkeypatch.setattr(glossary, "_load", slow_load)
    monkeypatch.setattr(glossary, "_CACHE", {})

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(glossary.glossary())) for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(calls) == 1
    assert len({id(result) for result in results}) == 1


# ---------------------------------------------------------------- 3.3 / 4.4 片段与高亮


def test_locate_is_case_insensitive_and_reports_offsets():
    text = "说说etf和ETF"
    assert snippets.locate(text, "ETF") == (2, 5)
    assert snippets.locate(text, "etf") == (2, 5)
    assert snippets.locate(text, "没有") is None
    assert snippets.locate(text, "") is None


def test_window_takes_whole_lines_around_the_hit():
    text = "一\n二\n三\n钻石底成立\n五\n六\n七\n八"
    snippet, offset = snippets.window(text, 6)  # 6 是「钻」的偏移
    assert snippet == "二\n三\n钻石底成立\n五\n六\n七"
    assert snippet[offset:].startswith("钻石底成立")
    # 贴着开头时只向后取，不越界
    snippet, offset = snippets.window(text, 0)
    assert snippet == "一\n二\n三\n钻石底成立" and offset == 0


def test_highlight_escapes_markup_and_marks_every_hit():
    assert (
        snippets.highlight("<b>钻石底</b>，钻石底成立", ["钻石底"])
        == "&lt;b&gt;<mark>钻石底</mark>&lt;/b&gt;，<mark>钻石底</mark>成立"
    )
    assert snippets.highlight("说说Etf", ["ETF"]) == "说说<mark>Etf</mark>"
    assert snippets.highlight("a & b", ["b"]) == "a &amp; <mark>b</mark>"
    # 嵌套的命中只包一层
    assert snippets.highlight("三千三百点", ["三千三百", "三千"]) == "<mark>三千三百</mark>点"
    assert snippets.highlight("无关", [""]) == "无关"


def test_homophone_span_finds_the_miswritten_word_by_sound():
    assert snippets.homophone_span("他说加投才是长期主义", "价投") == (2, 4)
    assert snippets.homophone_span("价投很好", "价投") == (0, 2)
    assert snippets.homophone_span("今天天气不错", "价投") is None
    # 查询不含汉字、或只有一个音节时不做按读音定位
    assert snippets.homophone_span("说说ETF", "ETF") is None
    assert snippets.homophone_span("牛市来了", "牛") is None


# ---------------------------------------------------------------- 4.1 查询归一化


def test_query_length_rules():
    assert reader_search.plan_query("") == "blank"
    assert reader_search.plan_query("   ") == "blank"
    assert reader_search.plan_query("钻") == "too_short"
    assert reader_search.plan_query(None) == "blank"
    assert reader_search.plan_query("字" * 41) == "too_long"
    assert reader_search.plan_query(" 字" * 20).query == "字 " * 19 + "字"


def test_video_id_query_is_recognised_as_such():
    plan = reader_search.plan_query("BV1xb4z1c7i")
    assert plan.bv == "BV1xb4z1c7i"
    assert plan.levels == () and plan.fragments == () and plan.pinyin is None
    # 不够长的编号按普通文字处理
    assert reader_search.plan_query("BV12").bv is None


def test_point_queries_get_every_written_form():
    plan = reader_search.plan_query("3000点")
    assert plan.levels == (3000,)
    # 问答侧的读法扩展给出三种写法：数字、逐位读法、省位读法
    assert set(plan.forms) == {"3000", "三零零零", "三千"}
    assert (plan.residue, plan.pinyin) == ("", None)  # 点位不做同音级：拼音列里写法与原文相同

    plan = reader_search.plan_query("站上3300点")
    assert set(plan.forms) == {"3300", "三三零零", "三千三百", "三千三"}
    assert plan.residue == "站上"
    assert "站上" in plan.fragments


def test_out_of_range_numbers_are_plain_text():
    plan = reader_search.plan_query("涨了500点")
    assert plan.levels == () and plan.forms == () and plan.residue == ""
    assert plan.query == "涨了500点"


def test_fragments_and_pinyin_forms():
    plan = reader_search.plan_query("美股下跌怎么办")
    assert "美股" in plan.fragments and "下跌" in plan.fragments
    assert plan.pinyin == "mei gu xia die zen me ban"
    # 不含汉字的查询没有同音级
    assert reader_search.plan_query("ETF").pinyin is None
    assert reader_search.plan_query("ETF").query == "ETF"


def test_boundary_pattern_matches_only_standalone_forms():
    pattern = reader_search.boundary_pattern("三千三百")
    standalone = re.compile(pattern)
    assert standalone.search("站上三千三百点")
    assert standalone.search("三千三百")
    assert standalone.search("到三千三百了")
    assert not standalone.search("三千三百五十点")
    assert not standalone.search("一万三千三百")
    pattern = reader_search.boundary_pattern("三千三")
    assert not re.compile(pattern).search("三千三百点")  # 「三千三」不能只是「三千三百」的前缀


def test_snippet_helpers_for_runs_and_spans():
    # 片段在原文里连成一片后拼回完整的词；不相邻的各自成段
    assert snippets.matched_runs("美股下跌了怎么办", ["美股", "股下", "下跌", "怎么办"]) == [
        "美股下跌",
        "怎么办",
    ]
    assert snippets.matched_runs("无关", ["美股"]) == []
    assert snippets.first_hit("说说ETF", ["ETF"]) == 2
    assert snippets.first_hit("无关", ["ETF"]) is None
    assert snippets.highlight_span("a加投b", 1, 2) == "a<mark>加投</mark>b"
