"""读者侧页面（fan-corpus-pages）的数据库层断言：作用域、视频页、词条、搜索、首页与外壳。

必须打到真实 Postgres：`ILIKE` 与正则走 gin_trgm_ops、按视频分页的窗口函数、
行号与定位符的对齐，换成 sqlite 或 mock 都验证不了这些行为。
"""

import re
from datetime import date, timedelta
from html import unescape

import pytest
from django.test import Client
from django.utils import timezone

from apps.claims.models import PipelineRun
from apps.kb.ingest.chunking import resolve_text
from apps.kb.models import Corpus, Document, IndexBar
from apps.kb.services import corpus as corpus_scope
from apps.kb.services import glossary as glossary_index
from apps.kb.services import reader_search, transcripts
from tests.corpus_helpers import make_corpus as _corpus
from tests.corpus_helpers import make_video as _video
from tests.corpus_helpers import paragraphs, seed_reader_corpus

pytestmark = pytest.mark.db


# ---------------------------------------------------------------- 1.2 作用域与指纹


@pytest.mark.django_db
def test_scope_excludes_policy_and_inactive_corpora():
    active = _corpus("lidaxiao")
    policy = _corpus("policy", kind=Corpus.Kind.POLICY)
    retired = _corpus("old-transcripts", active=False)
    kept = _video(active, "BV1kept", "钻石底成立")
    _video(policy, "BV1policy", "钻石底写在政策文件里")
    _video(retired, "BV1retired", "钻石底来自已停用的语料")

    assert list(corpus_scope.transcript_documents()) == [kept]
    assert list(corpus_scope.transcript_chunks()) == list(kept.chunks.all())


@pytest.mark.django_db
def test_year_filter_includes_both_ends_of_the_year():
    active = _corpus("lidaxiao")
    _video(active, "BV1first", "年初", published_at=date(2024, 1, 1))
    _video(active, "BV1last", "年末", published_at=date(2024, 12, 31))
    _video(active, "BV1before", "前一年末", published_at=date(2023, 12, 31))
    _video(active, "BV1after", "下一年初", published_at=date(2025, 1, 1))

    def bvs(rows):
        return sorted(row.external_id for row in rows)

    assert bvs(corpus_scope.in_year(corpus_scope.transcript_documents(), 2024)) == [
        "BV1first",
        "BV1last",
    ]
    assert sorted(
        corpus_scope.in_year(corpus_scope.transcript_chunks(), 2024)
        .values_list("document__external_id", flat=True)
        .distinct()
    ) == ["BV1first", "BV1last"]


@pytest.mark.django_db
def test_fingerprint_follows_the_corpus_and_nothing_else():
    assert corpus_scope.corpus_version() == (0, "")

    active = _corpus("lidaxiao")
    _video(active, "BV1one", "第一篇")
    after_ingest = corpus_scope.corpus_version()
    assert after_ingest[0] == 1 and after_ingest[1]

    # 行情与观点管线的运行记录不属于语料：指纹不变
    IndexBar.objects.create(
        date=date(2026, 1, 5), open="1", high="1", low="1", close="1"
    )
    PipelineRun.objects.create(kind=PipelineRun.Kind.UPDATE)
    assert corpus_scope.corpus_version() == after_ingest

    _video(active, "BV1two", "第二篇")
    grown = corpus_scope.corpus_version()
    assert grown[0] == 2
    assert grown[1] >= after_ingest[1]

    # 停用语料对访客不存在，指纹随之回落
    active.is_active = False
    active.save(update_fields=["is_active"])
    assert corpus_scope.corpus_version()[0] == 0


# ---------------------------------------------------------------- 2.1 拼回正文与行号


@pytest.mark.django_db
def test_transcript_reassembles_the_source_text_with_aligned_line_numbers():
    corpus = _corpus("lidaxiao")
    text = paragraphs(3, 12)
    document = _video(corpus, "BV1lines", text)
    groups = transcripts.transcript(document)

    # 逐字：拼回的正文就是入库原文（去掉空行）
    assert [line.text for group in groups for line in group.lines] == [
        line for line in text.split("\n") if line
    ]
    # 行号是原文里的真实行号：段间的空行不占元素，但占行号
    numbers = [line.number for group in groups for line in group.lines]
    assert numbers == [number for number, line in enumerate(text.split("\n"), 1) if line]
    assert len(groups) == 3  # 足够长，确实被切成了多块

    for group in groups:
        chunk = document.chunks.get(ordinal=group.ordinal)
        assert group.line_start == chunk.locator["line_start"]
        assert group.lines[0].number == chunk.locator["line_start"]
        assert group.lines[-1].number == chunk.locator["line_end"]
        # 按定位符取回的文本，正是单视频页对应那几行范围内的文字
        assert resolve_text(text, chunk.locator) == chunk.text
        assert chunk.text == "\n".join(line.text for line in group.lines)


# ---------------------------------------------------------------- 2.1 列表与相邻视频


@pytest.mark.django_db
def test_video_list_orders_newest_first_and_undated_last():
    corpus = _corpus("lidaxiao")
    old = _video(corpus, "BV1old", "旧", published_at=date(2024, 5, 1))
    new_a = _video(corpus, "BV1newA", "新A", published_at=date(2026, 1, 5))
    new_b = _video(corpus, "BV1newB", "新B", published_at=date(2026, 1, 5))
    undated = _video(corpus, "BV1undated", "未知日期", published_at=None)

    rows, page, overall = transcripts.list_videos(year=None, raw_page="1")
    assert [row.pk for row in rows] == [new_b.pk, new_a.pk, old.pk, undated.pk]
    assert (page.number, page.total, overall) == (1, 4, 4)

    rows, page, overall = transcripts.list_videos(year=2024, raw_page="1")
    assert [row.pk for row in rows] == [old.pk]
    assert (page.total, overall) == (1, 4)
    # 未知日期没有被任何日期填补
    assert transcripts.video_by_bv("BV1undated").published_at is None


@pytest.mark.django_db
def test_video_list_paginates_by_thirty_and_resets_bad_pages():
    corpus = _corpus("lidaxiao")
    for index in range(31):
        _video(corpus, f"BV{index:04d}", "正文")

    first, page, overall = transcripts.list_videos(year=None, raw_page="1")
    second, page2, _ = transcripts.list_videos(year=None, raw_page="2")
    assert (len(first), len(second), overall, page.pages) == (30, 1, 31, 2)
    assert page.has_next and not page.has_prev
    assert page2.has_prev and not page2.has_next
    for raw in ("3", "0", "abc", "", None):
        assert transcripts.list_videos(year=None, raw_page=raw)[1].number == 1, raw


@pytest.mark.django_db
def test_neighbors_follow_the_list_order():
    corpus = _corpus("lidaxiao")
    _video(corpus, "BV1a", "最早", published_at=date(2024, 1, 1))
    _video(corpus, "BV1b", "中间", published_at=date(2024, 6, 1))
    _video(corpus, "BV1c", "同日甲", published_at=date(2025, 1, 1))
    _video(corpus, "BV1d", "同日乙", published_at=date(2025, 1, 1))
    _video(corpus, "BV1u1", "未知一", published_at=None)
    _video(corpus, "BV1u2", "未知二", published_at=None)
    # 列表顺序：同日乙、同日甲、中间、最早、未知二、未知一
    rows, _, _ = transcripts.list_videos(year=None, raw_page="1")
    assert [row.external_id for row in rows] == ["BV1d", "BV1c", "BV1b", "BV1a", "BV1u2", "BV1u1"]

    def around(bv: str) -> tuple[str | None, str | None]:
        older, newer = transcripts.neighbors(Document.objects.get(external_id=bv))
        return (
            older.external_id if older else None,
            newer.external_id if newer else None,
        )

    assert around("BV1d") == ("BV1c", None)
    assert around("BV1c") == ("BV1b", "BV1d")
    assert around("BV1b") == ("BV1a", "BV1c")
    # 最早的有日期视频，后面跟着的是垫底的未知日期
    assert around("BV1a") == ("BV1u2", "BV1b")
    assert around("BV1u2") == ("BV1u1", "BV1a")
    assert around("BV1u1") == (None, "BV1u2")


# ---------------------------------------------------------------- 2.2 / 2.4 视图与模板


@pytest.mark.django_db
def test_videos_page_lists_newest_first_with_year_filter_and_paging():
    corpus = _corpus("lidaxiao")
    for index in range(31):
        _video(corpus, f"BV{index:04d}", "正文", published_at=date(2026, 3, index % 28 + 1))
    _video(corpus, "BVold", "旧年份正文", published_at=date(2024, 5, 1))
    client = Client()

    html = client.get("/videos/").content.decode()
    assert "共 32 个视频" in html
    # 3 月 28 日那条（BV0027）最新，排在最前；旧年份的不在第 1 页
    assert html.index('href="/videos/BV0027/"') < html.index('href="/videos/BV0030/"')
    assert 'href="/videos/BVold/"' not in html
    assert html.count('href="/videos/BV') == 30
    assert "下一页" in html and "上一页" not in html
    assert 'href="/videos/?page=2"' in html

    second = client.get("/videos/?page=2").content.decode()
    assert 'href="/videos/BVold/"' in second and 'href="/videos/BV0027/"' not in second
    assert "上一页" in second and "下一页" not in second

    scoped = client.get("/videos/?year=2024").content.decode()
    assert "2024 年 1 个" in scoped and 'href="/videos/BVold/"' in scoped
    assert 'href="/videos/BV0027/"' not in scoped and "下一页" not in scoped

    # 翻页保留年份；非法年份被当作没选
    first_of_year = client.get("/videos/?year=2026").content.decode()
    assert 'href="/videos/?year=2026&amp;page=2"' in first_of_year
    assert client.get("/videos/?year=26aa").content.decode().count('href="/videos/BV') == 30


@pytest.mark.django_db
def test_videos_page_shows_only_a_sentence_when_the_corpus_is_empty():
    html = Client().get("/videos/").content.decode()
    assert "口播入库中" in html and 'href="/"' in html
    for absent in ("上一页", "下一页", "按年份筛选", "日期未知"):
        assert absent not in html, absent


@pytest.mark.django_db
def test_video_page_renders_the_full_transcript_with_provenance():
    corpus = _corpus("lidaxiao")
    _video(
        corpus,
        "BV1full",
        "第一句。\n第二句。\n\n第三句。\n<b>不是标记</b>",
        title="完整一期",
        duration="00:19",
    )
    html = Client().get("/videos/BV1full/").content.decode()

    # 行号是原文里的真实行号：段间空行（第 3 行）不占元素
    for number in (1, 2, 4, 5):
        assert f'id="L{number}"' in html
    for number in (3, 6):
        assert f'id="L{number}"' not in html
    # 逐字、不清洗：尖括号原样作为文字显示
    assert "&lt;b&gt;不是标记&lt;/b&gt;" in html
    assert "完整一期" in html and "BV1full" in html
    assert "2026-01-05" in html and "00:19" in html
    assert 'href="https://www.bilibili.com/video/BV1full"' in html and "在 B 站观看" in html
    # 只有一期：没有相邻视频
    assert "上一条" not in html and "下一条" not in html
    # 分享卡片用的元信息：标题带日期，摘要是转录开头且标记符号被转义；不放图片
    assert 'property="og:title" content="2026-01-05 完整一期"' in html
    assert (
        'property="og:description" content="第一句。 第二句。 第三句。 &lt;b&gt;不是标记&lt;/b&gt;"'
        in html
    )
    assert "og:image" not in html
    assert "AI 语音识别生成，可能有误" in html and "不构成投资建议" in html


@pytest.mark.django_db
def test_video_page_links_to_neighbours_and_marks_unknown_dates():
    corpus = _corpus("lidaxiao")
    _video(corpus, "BV1first", "一", published_at=date(2026, 1, 1))
    _video(corpus, "BV1mid", "二", published_at=date(2026, 1, 2))
    _video(corpus, "BV1last", "三", published_at=date(2026, 1, 3))
    client = Client()

    middle = client.get("/videos/BV1mid/").content.decode()
    assert 'href="/videos/BV1first/"' in middle and "上一条" in middle
    assert 'href="/videos/BV1last/"' in middle and "下一条" in middle
    newest = client.get("/videos/BV1last/").content.decode()
    assert "上一条" in newest and "下一条" not in newest

    _video(corpus, "BV1nodate", "无日期", published_at=None)
    undated = client.get("/videos/BV1nodate/").content.decode()
    assert "发布日期未知" in undated
    assert timezone.localdate().isoformat() not in undated
    # 未知日期的垫在列表末尾：它的「下一条」是列表里紧挨着的那条（最早的有日期视频）
    assert 'href="/videos/BV1first/"' in undated and "下一条" in undated


@pytest.mark.django_db
def test_unknown_or_retired_video_is_a_404_with_the_shell():
    active = _corpus("lidaxiao")
    _video(active, "BV1kept", "正文")
    _video(_corpus("retired", active=False), "BV1retired", "停用语料里的视频")
    client = Client()

    for bv in ("BV1missing", "BV1retired", "bv1kept"):
        response = client.get(f"/videos/{bv}/")
        assert response.status_code == 404, bv
        html = response.content.decode()
        assert "大霄市场预测追踪" in html and 'href="/"' in html


# ---------------------------------------------------------------- 3.2 真实库上的索引

# 链接里是百分号编码的地址；Django 测试客户端不解码，访问时要用原始中文路径
_DIAMOND = "/terms/%E9%92%BB%E7%9F%B3%E5%BA%95/"  # /terms/钻石底/
_US_STOCKS = "/terms/%E7%BE%8E%E8%82%A1/"  # /terms/美股/
_DIAMOND_PATH = "/terms/钻石底/"
_US_PATH = "/terms/美股/"
_ENTRY = (
    '<li class="rounded-xl border border-border bg-surface p-4 '
    'transition hover:border-accent/30">'
)


def _term_corpus() -> Corpus:
    corpus = _corpus("lidaxiao")
    _video(
        corpus,
        "BV1diamond",
        "今天聊聊钻石底\n\n钻石底成立",
        title="聊聊钻石底",
        published_at=date(2024, 3, 1),
    )
    _video(corpus, "BV1title", "正文与词条无关", title="钻石底专辑", published_at=date(2025, 3, 1))
    _video(corpus, "BV1earth", "地球顶", published_at=date(2026, 1, 1))
    glossary_index._CACHE.clear()
    return corpus


@pytest.mark.django_db
def test_index_counts_titles_and_bodies_case_insensitively():
    corpus = _corpus("lidaxiao")
    body = _video(
        corpus,
        "BV1body",
        "正文里说IPO定调\n\n还有钻石底",
        title="普通复盘",
        published_at=date(2024, 1, 1),
    )
    _video(corpus, "BV1title", "正文与词条无关", title="ipo来了", published_at=date(2025, 6, 1))
    _video(corpus, "BV1earth", "地球顶", title="地球顶", published_at=None)
    glossary_index._CACHE.clear()

    index = glossary_index.glossary()
    ipo = index.get(glossary_index.find_term("IPO"))
    assert ipo.count == 2  # 「IPO」与「ipo」是同一个词条
    # 由近及远；标题命中的没有命中块
    assert [(m.bv, m.chunk_id is not None) for m in ipo.mentions] == [
        ("BV1title", False),
        ("BV1body", True),
    ]
    assert (ipo.first_date, ipo.last_date) == (date(2024, 1, 1), date(2025, 6, 1))

    second_chunk = body.chunks.get(ordinal=1)
    diamond = index.get(glossary_index.find_term("钻石底"))
    # 首个命中块是第 2 块，行号取自它的定位符
    assert [(m.bv, m.chunk_id, m.line_start) for m in diamond.mentions] == [
        ("BV1body", second_chunk.pk, second_chunk.locator["line_start"])
    ]
    assert second_chunk.locator["line_start"] == 3

    earth = index.get(glossary_index.find_term("地球顶"))
    # 标题与正文都命中只计一次；日期未知的计入视频数但没有首末日期
    assert earth.count == 1 and (earth.first_date, earth.last_date) == (None, None)
    assert index.get(glossary_index.find_term("黄金坑")) is None
    assert [label for label, _ in index.groups()] == ["名底名顶", "主题"]
    assert [term.text for term in index.suggestions(3)] == ["IPO", "地球顶", "钻石底"]


# ---------------------------------------------------------------- 3.3 词条索引页与词条页


@pytest.mark.django_db
def test_terms_page_groups_by_category_and_links_each_term():
    _term_corpus()
    html = Client().get("/terms/").content.decode()

    assert f'href="{_DIAMOND}"' in html and 'href="/terms/%E5%9C%B0%E7%90%83%E9%A1%B6/"' in html
    assert "2 个视频" in html and "1 个视频" in html
    assert "2024-03-01 → 2025-03-01" in html
    assert "黄金坑" not in html
    # 口头禅一类没有任何命中：不出现空的分组标题
    assert '<h2 class="text-section font-bold">名底名顶</h2>' in html
    assert '<h2 class="text-section font-bold">口头禅</h2>' not in html
    assert "不构成对点位成立的判断" in html and "不构成投资建议" in html


@pytest.mark.django_db
def test_term_page_lists_mentions_newest_first_with_snippets():
    _term_corpus()
    client = Client()
    html = client.get(_DIAMOND_PATH).content.decode()

    assert "共 <strong class=\"tabular-nums text-text\">2</strong> 个视频提及" in html
    assert "2024-03-01" in html and "2025-03-01" in html
    # 日期新的在前；只在标题里命中的那条以标题为片段、链到单视频页开头
    assert html.index('href="/videos/BV1title/"') < html.index('href="/videos/BV1diamond/#L1"')
    assert '<mark>钻石底</mark>专辑' in html
    # 正文命中：首个命中块（第 1 块第 1 行）的逐字片段，链接直达单视频页的那一行
    assert '今天聊聊<mark>钻石底</mark>' in html
    assert 'href="https://www.bilibili.com/video/BV1diamond"' in html
    assert "在转录中查看" in html and "B 站原视频" in html
    assert "只按原文逐字匹配" in html
    assert 'property="og:description" content="2 个视频提及「钻石底」"' in html
    assert "上一页" not in html and "下一页" not in html

    scoped = client.get(f"{_DIAMOND_PATH}?year=2024").content.decode()
    assert "2024 年 1 个视频提及" in scoped
    assert 'href="/videos/BV1title/"' not in scoped
    # 语料里没有这个词条，或者词条没有任何命中：404 且带外壳
    for path in ("/terms/黄金坑/", "/terms/不存在的词/"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert "大霄市场预测追踪" in response.content.decode()


@pytest.mark.django_db
def test_term_address_ignores_case():
    corpus = _corpus("lidaxiao")
    _video(corpus, "BV1ipo", "ipo定了", published_at=date(2026, 1, 1))
    glossary_index._CACHE.clear()
    client = Client()

    upper = client.get("/terms/IPO/").content.decode()
    lower = client.get("/terms/ipo/").content.decode()
    assert upper == lower
    assert "共 <strong class=\"tabular-nums text-text\">1</strong> 个视频提及" in upper


@pytest.mark.django_db
def test_term_page_paginates_by_twenty_and_keeps_the_year():
    corpus = _corpus("lidaxiao")
    for index in range(75):
        _video(
            corpus,
            f"BV{index:04d}",
            "聊聊美股",
            published_at=date(2026, 1, 1) + timedelta(days=index),
        )
    glossary_index._CACHE.clear()
    client = Client()

    first = client.get(_US_PATH).content.decode()
    assert first.count(_ENTRY) == 20
    assert "第 1 / 4 页" in first
    assert "下一页" in first and "上一页" not in first
    assert f'href="{_US_STOCKS}?page=2"' in first

    fourth = client.get(f"{_US_PATH}?page=4").content.decode()
    assert fourth.count(_ENTRY) == 15
    assert "上一页" in fourth and "下一页" not in fourth

    # 翻页保留年份；页码越界回到第 1 页
    may = client.get(f"{_US_PATH}?year=2026&page=2").content.decode()
    assert f'href="{_US_STOCKS}?year=2026&amp;page=3"' in may
    assert client.get(f"{_US_PATH}?page=99").content.decode().count(_ENTRY) == 20


@pytest.mark.django_db
def test_glossary_pages_without_any_hit_show_a_sentence_or_404():
    html = Client().get("/terms/").content.decode()
    assert "暂无词条" in html and 'href="/"' in html
    assert "按年份筛选" not in html and "上一页" not in html
    assert Client().get(_DIAMOND_PATH).status_code == 404


# ---------------------------------------------------------------- 4.2 搜索：三级匹配与分页


def _search_corpus() -> Corpus:
    corpus = _corpus("lidaxiao")
    _video(
        corpus,
        "BV1diamond",
        "今天聊聊钻石底\n\n钻石底还在",
        title="钻石底专题",
        published_at=date(2024, 5, 1),
    )
    _video(corpus, "BV1misc", "今天聊别的", title="其他", published_at=date(2024, 5, 2))
    _video(corpus, "BV1homophone", "他说加投才是长期主义", published_at=date(2025, 1, 1))
    _video(corpus, "BV1homophone2", "架投这个词我讲过", title="架投", published_at=date(2025, 1, 2))
    _video(corpus, "BV1homophone3", "加头才是正道", published_at=None)
    return corpus


def _bvs(result) -> list[str]:
    return [entry.bv for entry in result.entries]


@pytest.mark.django_db
def test_search_exact_level_counts_videos_and_merges_their_hits():
    _search_corpus()
    result = reader_search.run("钻石底", year=None)

    assert (result.state, result.level, result.total) == ("results", "exact", 1)
    entry = result.entries[0]
    # 同一视频的两个命中块合并在一个条目里；链接指向各自的首个命中行
    assert entry.bv == "BV1diamond"
    assert [piece.href for piece in entry.pieces] == [
        "/videos/BV1diamond/#L1",
        "/videos/BV1diamond/#L3",
    ]
    assert "<mark>钻石底</mark>" in entry.pieces[0].snippet
    assert "今天聊聊" in entry.pieces[0].snippet
    # 这个查询的同音级没有别的视频
    assert result.homophone_extra == 0


@pytest.mark.django_db
def test_search_falls_back_to_homophones_and_keeps_the_original_text():
    _search_corpus()
    result = reader_search.run("价投", year=None)

    assert (result.state, result.level, result.total) == ("results", "pinyin", 3)
    # 由近及远，日期未知的在后
    assert _bvs(result) == ["BV1homophone2", "BV1homophone", "BV1homophone3"]
    # 片段是逐字原文，高亮落在读音相同的那几个字上
    assert result.entries[0].pieces[0].snippet == "<mark>架投</mark>这个词我讲过"
    assert result.entries[1].pieces[0].snippet == "他说<mark>加投</mark>才是长期主义"
    assert result.entries[2].pieces[0].href == "/videos/BV1homophone3/#L1"


@pytest.mark.django_db
def test_exact_hits_do_not_mix_in_homophones_but_point_to_them():
    corpus = _search_corpus()
    _video(corpus, "BV1literal", "价投是正道", published_at=date(2026, 1, 1))
    _video(corpus, "BV1literal2", "谈谈价投", published_at=date(2026, 1, 2))

    result = reader_search.run("价投", year=None)
    assert (result.level, result.total) == ("exact", 2)
    assert set(_bvs(result)) == {"BV1literal", "BV1literal2"}
    assert result.homophone_extra == 3

    only = reader_search.run("价投", year=None, match="pinyin")
    assert (only.level, only.total) == ("pinyin", 3)  # 不含已有原文命中的那两个
    assert set(_bvs(only)) == {"BV1homophone", "BV1homophone2", "BV1homophone3"}
    assert only.homophone_extra == 0

    # 同时命中的视频只算在原文级里
    # 既有原文命中又有同音写法的视频，不算进「写法不同」
    _video(corpus, "BV1both", "价投加投都提过", published_at=date(2026, 1, 3))
    assert reader_search.run("价投", year=None).homophone_extra == 3


@pytest.mark.django_db
def test_match_pinyin_falls_back_to_the_cascade_when_there_is_no_homophone_level():
    _search_corpus()
    # 点位查询没有同音级：match=pinyin 被当作没选
    assert reader_search.run("钻石底", year=None, match="pinyin").level == "exact"


@pytest.mark.django_db
def test_search_falls_back_to_fragments_when_nothing_else_matches():
    corpus = _search_corpus()
    _video(corpus, "BV1us", "美股跌了很多\n大家很慌", published_at=date(2026, 1, 1))
    _video(corpus, "BV1fall", "后来下跌了", published_at=date(2026, 1, 2))

    # 整句没有出现：按片段召回，并标明实际命中的片段
    result = reader_search.run("美股下跌", year=None)
    assert (result.state, result.level, result.total) == ("results", "fragments", 2)
    assert set(_bvs(result)) == {"BV1us", "BV1fall"}
    assert set(result.matched) == {"美股", "下跌"}
    assert "<mark>美股</mark>跌了很多" in next(
        e for e in result.entries if e.bv == "BV1us"
    ).pieces[0].snippet


@pytest.mark.django_db
def test_point_queries_match_every_form_but_only_standalone_ones():
    corpus = _corpus("lidaxiao")
    _video(corpus, "BV1digits", "大盘站上3000点", published_at=date(2026, 1, 1))
    _video(corpus, "BV1spoken", "大盘站上三千点", published_at=date(2026, 1, 2))
    _video(corpus, "BV1nearby", "涨到三千五百点", published_at=date(2026, 1, 3))
    _video(corpus, "BV1other", "三千三再说", published_at=date(2026, 1, 4))  # 「三千三」= 3300
    _video(corpus, "BV1more", "三千五百", published_at=date(2026, 1, 5))

    result = reader_search.run("3000点", year=None)
    assert (result.level, set(_bvs(result))) == ("exact", {"BV1digits", "BV1spoken"})

    _video(corpus, "BV13300", "三千三百点", published_at=date(2026, 1, 6))
    _video(corpus, "BV13350", "三千三百五十点", published_at=date(2026, 1, 7))
    result = reader_search.run("3300点", year=None)
    assert set(_bvs(result)) == {"BV13300", "BV1other"}

    # 区间外的数字按普通文本：只命中逐字一致的写法
    _video(corpus, "BV1plain", "涨了500点", published_at=date(2026, 1, 8))
    _video(corpus, "BV1plain2", "涨了5000点", published_at=date(2026, 1, 9))
    result = reader_search.run("涨了500点", year=None)
    assert (result.level, set(_bvs(result))) == ("exact", {"BV1plain"})


@pytest.mark.django_db
def test_search_pages_by_ten_videos_and_keeps_the_year():
    corpus = _corpus("lidaxiao")
    for index in range(22):
        _video(
            corpus,
            f"BV{index:04d}",
            "聊聊钻石底",
            published_at=date(2026, 1, 1) + timedelta(days=index),
        )
    _video(corpus, "BV1undated", "钻石底", published_at=None)

    first = reader_search.run("钻石底", year=None, raw_page="1")
    second = reader_search.run("钻石底", year=None, raw_page="2")
    third = reader_search.run("钻石底", year=None, raw_page="3")
    assert (first.total, len(first.entries), len(second.entries), len(third.entries)) == (
        23,
        10,
        10,
        3,
    )
    assert (first.page.has_prev, first.page.has_next) == (False, True)
    assert (second.page.has_prev, second.page.has_next) == (True, True)
    assert (third.page.has_prev, third.page.has_next) == (True, False)
    # 发布日期未知的排在最后
    assert _bvs(first)[0] == "BV0021" and third.entries[-1].bv == "BV1undated"
    for raw in ("4", "0", "abc", "", None):
        assert reader_search.run("钻石底", year=None, raw_page=raw).page.number == 1, raw

    scoped = reader_search.run("钻石底", year=2026, raw_page="3")
    assert scoped.total == 22 and _bvs(scoped) == ["BV0001", "BV0000"]
    assert reader_search.run("钻石底", year=2025).state == "not_found"


@pytest.mark.django_db
def test_each_video_shows_at_most_two_hits():
    corpus = _corpus("lidaxiao")
    _video(corpus, "BV1three", "钻石底\n\n钻石底\n\n钻石底", published_at=date(2026, 1, 1))
    result = reader_search.run("钻石底", year=None)
    assert result.total == 1 and len(result.entries[0].pieces) == 2


# ---------------------------------------------------------------- 4.5 搜索页


@pytest.mark.django_db
def test_search_page_states_and_status_codes():
    client = Client()
    landing = Client().get("/search/")
    html = landing.content.decode()
    assert landing.status_code == 200
    assert 'name="robots" content="noindex, follow"' in html
    assert "他常说的词" not in html  # 语料为空，没有示例词条

    too_short = client.get("/search/", {"q": "钻"})
    assert too_short.status_code == 400 and "至少输入两个字" in too_short.content.decode()
    blank = client.get("/search/", {"q": "  "})
    assert blank.status_code == 400 and "请输入要查的词" in blank.content.decode()
    too_long = client.get("/search/", {"q": "字" * 41})
    assert too_long.status_code == 400 and "查询最长 40 个字" in too_long.content.decode()
    empty = client.get("/search/", {"q": "钻石底"})
    assert empty.status_code == 200 and "口播还在入库" in empty.content.decode()


@pytest.mark.django_db
def test_search_page_renders_results_with_provenance_and_links():
    _search_corpus()
    client = Client()
    html = client.get("/search/", {"q": "钻石底"}).content.decode()

    assert '找到 <strong class="tabular-nums text-text">1</strong> 个视频' in html
    assert "原文匹配" in html
    assert 'href="/videos/BV1diamond/#L1"' in html and "钻石底专题" in html
    assert 'href="https://www.bilibili.com/video/BV1diamond"' in html
    assert "在转录中查看" in html and "在 B 站观看" in html
    assert "2024-05-01 · BV1diamond" in html
    assert 'name="robots" content="noindex, follow"' in html
    assert "AI 语音识别生成，可能有误" in html and "不构成投资建议" in html

    # 没有找到：说清楚，并给出可以点的词条
    missing = client.get("/search/", {"q": "量子纠缠"}).content.decode()
    assert "语料里没有找到「量子纠缠」" in missing
    assert 'href="/search/?q=%E9%92%BB%E7%9F%B3%E5%BA%95"' in missing
    assert "在转录中查看" not in missing

    # 落地页的示例词条来自词条索引
    assert "他常说的词" in client.get("/search/").content.decode()


@pytest.mark.django_db
def test_search_page_links_homophones_separately():
    corpus = _search_corpus()
    _video(corpus, "BV1literal", "价投是正道", published_at=date(2026, 1, 1))
    client = Client()

    html = client.get("/search/", {"q": "价投"}).content.decode()
    assert "找到 <strong class=\"tabular-nums text-text\">1</strong> 个视频" in html
    assert "另有 3 个视频的字幕写法不同" in html
    assert 'href="/search/?q=%E4%BB%B7%E6%8A%95&amp;match=pinyin"' in html
    assert 'href="/videos/BV1homophone' not in html

    only = client.get("/search/", {"q": "价投", "match": "pinyin"}).content.decode()
    assert "找到 <strong class=\"tabular-nums text-text\">3</strong> 个视频" in only
    assert "同音匹配" in only and 'href="/videos/BV1homophone/#L1"' in only
    assert 'href="/search/?q=%E4%BB%B7%E6%8A%95"' in only  # 返回原文匹配的结果


@pytest.mark.django_db
def test_search_page_redirects_video_ids_and_paging_links_keep_filters():
    corpus = _search_corpus()
    for index in range(12):
        _video(corpus, f"BV{index:04d}", "聊聊钻石底", published_at=date(2024, 2, 1))
    client = Client()

    redirected = client.get("/search/", {"q": "BV1diamond"})
    assert redirected.status_code == 302 and redirected["Location"] == "/videos/BV1diamond/"
    missing = client.get("/search/", {"q": "BV1notthere"})
    assert missing.status_code == 200 and "语料里没有这个视频" in missing.content.decode()

    html = client.get("/search/", {"q": "钻石底", "year": "2024"}).content.decode()
    assert "（2024 年）" in html and "下一页" in html and "上一页" not in html
    # 模板的自动转义对「&year」这类看似实体的片段网开一面，比较前先还原
    assert (
        'href="/search/?q=%E9%92%BB%E7%9F%B3%E5%BA%95&year=2024&page=2"' in unescape(html)
    )


@pytest.mark.django_db
def test_result_links_land_on_the_line_that_contains_the_hit():
    corpus = _corpus("lidaxiao")
    _video(
        corpus,
        "BV1esc",
        "先说别的\n再说<b>不是标记</b>\n钻石底在这里",
        published_at=date(2026, 1, 1),
    )
    result = reader_search.run("钻石底", year=None)
    piece = result.entries[0].pieces[0]
    # 片段里的尖括号作为文字显示，只高亮命中词
    assert "&lt;b&gt;" in piece.snippet and "<b>" not in piece.snippet
    assert piece.href == "/videos/BV1esc/#L3"

    page = Client().get(piece.href).content.decode()
    line = re.search(r'<p id="L3"[^>]*>([^<]*)</p>', page)
    assert line and line.group(1) == "钻石底在这里"
    assert "&lt;b&gt;不是标记&lt;/b&gt;" in page


# ---------------------------------------------------------------- 5.1–5.4 首页与外壳


@pytest.mark.django_db
def test_home_latest_videos_and_search_appear_only_with_a_corpus():
    client = Client()
    bare = client.get("/").content.decode()
    for absent in ("最新口播", "全部口播", 'role="search"', 'href="/videos/BV1seedA"'):
        assert absent not in bare, absent

    seed_reader_corpus()
    html = client.get("/").content.decode()
    assert "最新口播" in html and 'href="/videos/"' in html and "全部口播" in html
    # 由近及远；观点数据为空时观点板块照常收缩
    assert (
        html.index('href="/videos/BV1seedB/"') < html.index('href="/videos/BV1seedA/"')
    )
    assert "观点时间线" not in html and "上证指数与预测标注" in html
    assert '<form class="mt-4 flex gap-2" action="/search/" method="get" role="search">' in html
    # 从首页的搜索框提交：带着关键词进入结果页
    results = client.get("/search/", {"q": "钻石底"}).content.decode()
    assert "找到 <strong class=\"tabular-nums text-text\">1</strong> 个视频" in results


@pytest.mark.django_db
def test_home_moments_are_glossary_cards_that_match_the_term_pages():
    client = Client()
    seed_reader_corpus()
    html = client.get("/").content.decode()

    assert "名场面回顾" in html and "原文提及" in html
    # 三类各一张：名底名顶、口头禅、主题
    for label in ("名底名顶", "口头禅", "主题"):
        assert f'<span class="pill pill-muted">{label}</span>' in html, label
    assert "2024-03-01 → 2024-03-01" in html and "1 个视频" in html
    # 卡片链到词条页，示例链到单视频页的那一行与 B 站
    assert 'href="/terms/%E9%92%BB%E7%9F%B3%E5%BA%95/"' in html
    assert 'href="/videos/BV1seedA/#L1"' in html
    assert 'href="https://www.bilibili.com/video/BV1seedA"' in html
    assert "仅为原文提及，不构成对点位成立的判断" in html
    # 卡片数字与词条页一致
    term = client.get("/terms/钻石底/").content.decode()
    assert '共 <strong class="tabular-nums text-text">1</strong> 个视频提及' in term
    # 词典里没有任何词条命中时，区块不渲染
    Corpus.objects.update(is_active=False)
    plain = _corpus("plain")
    _video(plain, "BV1plain", "正文里没有任何词典词条", published_at=date(2026, 1, 1))
    assert "名场面回顾" not in client.get("/").content.decode()


@pytest.mark.django_db
def test_shell_offers_corpus_entries_on_every_page_when_the_corpus_exists():
    client = Client()
    bare = client.get("/").content.decode()
    for absent in ('>搜索</a>', '>口播</a>', '>名场面</a>'):
        assert absent not in bare, absent

    seed_reader_corpus()
    for path in ("/", "/videos/BV1seedA/", "/terms/", "/search/?q=钻石底", "/report/"):
        html = client.get(path).content.decode()
        # 桌面导航与窄屏菜单各一个
        assert html.count('>搜索</a>') == 2, path
        assert html.count('>口播</a>') == 2, path
        assert html.count('>名场面</a>') == 2, path
        assert "首页" in html and "年度战报" in html and "提问" in html

    # 已登录时的「提问 / 我的提问 / 用户名退出」不受影响
    from django.contrib.auth.models import User

    client.force_login(User.objects.create_user("fan"))
    html = client.get("/").content.decode()
    assert "我的提问" in html and "fan 退出" in html
    assert html.count('>搜索</a>') == 2 and html.count('>口播</a>') == 2
