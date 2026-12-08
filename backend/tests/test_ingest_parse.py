from pathlib import Path

import pytest

from apps.kb.ingest.chunking import build_chunks, build_locator, resolve_text
from apps.kb.ingest.md_transcript import parse_month_text

# 真实元数据行的组成，拼出来与仓库内月度文件一致（用全角竖线分隔）
_META_LINE = " ｜ ".join(
    [
        "**BV**: BV1aaa1111",
        "**发布**: 2026-11-30",
        "**时长**: 04:22",
        "**字幕**: ai-zh",
        "[原始出处](https://www.bilibili.com/video/BV1aaa1111)",
        "**播放**: 96171",
        "**评论**: 1315",
    ]
)

SAMPLE = f"""---
up: 李大霄
mid: "2137589551"
year: 2026
month: 11
videos: 2
updated: 2026-12-06
---

# 2026-11 李大霄视频口播合集

## [2026-11-30 巴菲特与芒格的价投智慧](https://www.bilibili.com/video/BV1aaa1111)

{_META_LINE}

很多人一进来这个市场呢
他就已经被这个投机的氛围给洗脑了

所以加投的人是收不到学费的

## [2026-11-29 第二段](https://www.bilibili.com/video/BV1bbb2222)

**BV**: BV1bbb2222 ｜ **发布**: 2026-11-29 ｜ **时长**: 01:00 ｜ **字幕**: ai-zh

地球顶的说法要继续警惕
"""


def test_parses_two_videos():
    result = parse_month_text(SAMPLE, "2026-11.md")
    assert [v.external_id for v in result.videos] == ["BV1aaa1111", "BV1bbb2222"]
    assert not result.issues


def test_metadata_line_excluded_from_body():
    """引用里不该混进格式串，所以元数据行不进正文。"""
    result = parse_month_text(SAMPLE, "2026-11.md")
    assert "**BV**" not in result.videos[0].text
    assert "｜" not in result.videos[0].text


def test_extracts_provenance_fields():
    video = parse_month_text(SAMPLE, "2026-11.md").videos[0]
    assert video.published_at.isoformat() == "2026-11-30"
    assert video.title == "巴菲特与芒格的价投智慧"
    assert video.url == "https://www.bilibili.com/video/BV1aaa1111"
    assert video.meta["duration"] == "04:22"
    assert video.meta["subtitle"] == "ai-zh"
    assert video.meta["plays"] == 96171
    assert video.meta["source_url"] == "https://www.bilibili.com/video/BV1aaa1111"


def test_blank_line_separates_paragraphs():
    """空行是段落边界，块不得跨越它。"""
    result = parse_month_text(SAMPLE, "2026-11.md")
    video = result.videos[0]
    assert list(video.lines) == video.text.split("\n")
    assert any(line == "" for line in video.lines)


def test_missing_bv_rejects_whole_document():
    """无 BV 无法溯源：整篇拒收，而不是补一个假标识。"""
    content = "## [2026-01-01 无标识](https://x/y)\n\n正文内容\n"
    result = parse_month_text(content, "t.md")
    assert result.videos == []
    assert len(result.issues) == 1
    assert "BV" in result.issues[0].reason


def test_empty_body_rejected():
    content = "## [2026-01-01 只有标题](https://x/y)\n\n**BV**: BV1zzz\n\n\n"
    result = parse_month_text(content, "t.md")
    assert result.videos == []
    assert result.issues[0].reason == "正文为空"


def test_unknown_publish_date_stays_unknown():
    """缺日期的段落 MUST NOT 被入库日期或当前日期冒充。"""
    content = "## [只有标题没有日期](https://x/y)\n\n**BV**: BV1ccc1111\n\n正文一句\n"
    result = parse_month_text(content, "t.md")
    assert len(result.videos) == 1
    assert result.videos[0].published_at is None


def test_locator_roundtrips_verbatim():
    """分块的核心不变量：按定位符取回的片段与块文本逐字一致。"""
    video = parse_month_text(SAMPLE, "2026-11.md").videos[0]
    for chunk in build_chunks(video.text, target_chars=30):
        locator = build_locator(
            corpus_key="bilibili_daxiao",
            external_id=video.external_id,
            published_at=video.published_at,
            chunk=chunk,
        )
        assert resolve_text(video.text, locator) == chunk.text
        assert locator["line_start"] <= locator["line_end"]
        lines = video.text.split("\n")
        assert lines[locator["line_start"] - 1] in chunk.text
        assert lines[locator["line_end"] - 1] in chunk.text


def test_chunks_never_span_blank_line():
    video = parse_month_text(SAMPLE, "2026-11.md").videos[0]
    for chunk in build_chunks(video.text, target_chars=400):
        assert "\n\n" not in chunk.text


def test_long_single_line_not_lost():
    """单行超目标长度时独占一块，不得丢弃也不得死循环。"""
    long_line = "市场" * 300
    content = f"## [2026-01-01 长句](https://x/y)\n\n**BV**: BV1ddd1111\n\n{long_line}\n"
    video = parse_month_text(content, "t.md").videos[0]
    chunks = build_chunks(video.text, target_chars=100)
    assert "".join(c.text for c in chunks) == long_line


REAL_MONTH = Path(__file__).resolve().parents[2] / "data" / "transcripts" / "2026-11.md"


@pytest.mark.skipif(not REAL_MONTH.exists(), reason="仓库内转录文件不存在")
def test_parses_real_month_file():
    """真实语料规模核对（与既有 TS 解析器一致的口径）。"""
    result = parse_month_text(REAL_MONTH.read_text(encoding="utf-8"), REAL_MONTH.name)
    assert len(result.videos) == 101
    assert all(v.external_id.startswith("BV") for v in result.videos)
    assert all(v.text for v in result.videos)


ALL_MONTHS = sorted(REAL_MONTH.parent.glob("2*.md")) if REAL_MONTH.exists() else []


@pytest.mark.skipif(not ALL_MONTHS, reason="仓库内转录文件不存在")
def test_locators_roundtrip_verbatim_on_full_corpus():
    """引用闸门的地基不变量，必须在全部真实语料上成立，而不是只在样例上成立。

    同时核对全量规模与实测基线一致（2709 视频 / 19,250 块 / 剔除 0）。
    """
    from apps.kb.ingest.chunking import build_chunks as bc

    videos = 0
    chunks = 0
    issues = 0
    for path in ALL_MONTHS:
        result = parse_month_text(path.read_text(encoding="utf-8"), path.name)
        issues += len(result.issues)
        for video in result.videos:
            videos += 1
            for chunk in bc(video.text):
                locator = build_locator(
                    corpus_key="bilibili_daxiao",
                    external_id=video.external_id,
                    published_at=video.published_at,
                    chunk=chunk,
                )
                got = resolve_text(video.text, locator)
                where = f"{path.name} {video.external_id} L{chunk.line_start}-{chunk.line_end}"
                assert got == chunk.text, where
                chunks += 1

    assert issues == 0, f"解析出现剔除：{issues}"
    assert videos == 2709
    assert chunks > 15000


@pytest.mark.skipif(not REAL_MONTH.exists(), reason="仓库内转录文件不存在")
def test_locators_roundtrip_verbatim_on_real_corpus():
    """单月抽样：定位符逐字回取，且块数落在实测量级。"""
    result = parse_month_text(REAL_MONTH.read_text(encoding="utf-8"), REAL_MONTH.name)
    chunks = 0
    for video in result.videos:
        for chunk in build_chunks(video.text):
            locator = build_locator(
                corpus_key="bilibili_daxiao",
                external_id=video.external_id,
                published_at=video.published_at,
                chunk=chunk,
            )
            assert resolve_text(video.text, locator) == chunk.text, video.external_id
            chunks += 1
    # 实测该月 101 个视频产出 587 块；下界只用于捕捉「解析大面积失效」这类回归
    assert chunks > 400
