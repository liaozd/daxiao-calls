"""月度口播转录（YYYY-MM.md）解析器。

行为与既有 TS 解析器 scripts/parse-md.ts 对齐，并额外保留原始出处链接与
互动数据，因为溯源需要它们。

已知格式：
    ## [YYYY-MM-DD 标题](bilibili URL)

    **BV**: BVxxx ｜ **发布**: date ｜ **时长**: mm:ss ｜ **字幕**: ai-zh ｜ [原始出处](URL) ｜ ...

    逐行 ASR 文本（已按句换行）

字幕标注为 ai-zh 时正文含大量无标点口语与同音误写，这是语料属性而非缺陷，
本解析器 MUST NOT 做任何清洗或改写。
"""

import re
from datetime import date

from .contract import ParsedVideo, ParseIssue, ParseResult

SECTION_RE = re.compile(r"^## \[(\d{4}-\d{2}-\d{2}) ([^\]]+)\]\((https?://[^\s)]+)\)")
# 无日期的标题段：允许发布日期留空，而不是拿解析日或入库日去填
SECTION_NO_DATE_RE = re.compile(r"^## \[([^\]]+)\]\((https?://[^\s)]+)\)")
BV_RE = re.compile(r"\*\*BV\*\*:\s*(BV[0-9A-Za-z]+)")
DURATION_RE = re.compile(r"\*\*时长\*\*:\s*([\d:]+)")
SUBTITLE_RE = re.compile(r"\*\*字幕\*\*:\s*(\S+)")
PUBLISH_RE = re.compile(r"\*\*发布\*\*:\s*(\d{4}-\d{2}-\d{2})")
SOURCE_LINK_RE = re.compile(r"\[原始出处\]\((https?://[^\s)]+)\)")
_PLAIN_FIELDS = (("播放", "plays"), ("评论", "comments"), ("弹幕", "danmaku"), ("封面", "cover"))


def _int_or_text(raw: str) -> int | str:
    return int(raw) if raw.isdigit() else raw


def parse_month_text(content: str, source_path: str) -> ParseResult:
    """解析一个月度文件正文。"""
    videos: list[ParsedVideo] = []
    issues: list[ParseIssue] = []
    lines = content.split("\n")

    current: dict | None = None
    body: list[str] = []
    has_meta_line = False

    def flush():
        if current is None:
            return
        text = "\n".join(body).strip()
        if not current["bv"]:
            # 无 BV 号就无从溯源，整篇拒收（而非收下再补一个假标识）
            issues.append(
                ParseIssue(
                    external_id=current["title"][:64],
                    source_path=source_path,
                    reason="缺少 BV 号，无法建立溯源标识",
                )
            )
            return
        if not text:
            issues.append(
                ParseIssue(
                    external_id=current["bv"],
                    source_path=source_path,
                    reason="正文为空",
                )
            )
            return
        videos.append(
            ParsedVideo(
                external_id=current["bv"],
                title=current["title"],
                published_at=current["published_at"],
                text=text,
                lines=tuple(text.split("\n")),
                url=current["url"],
                meta=current["meta"],
            )
        )

    for raw in lines:
        m = SECTION_RE.match(raw)
        published_at: date | None = None
        title = ""
        url = ""
        if m:
            published_at = date.fromisoformat(m.group(1))
            title = m.group(2).strip()
            url = m.group(3)
        else:
            m2 = SECTION_NO_DATE_RE.match(raw)
            if m2:
                title = m2.group(1).strip()
                url = m2.group(2)
            else:
                if current is not None:
                    # 元数据行留在 meta，不进正文，避免引用里混进格式噪声
                    if not has_meta_line and "**BV**" in raw:
                        bv = BV_RE.search(raw)
                        if bv:
                            current["bv"] = bv.group(1)
                        for pattern, key in (
                            (DURATION_RE, "duration"),
                            (SUBTITLE_RE, "subtitle"),
                            (SOURCE_LINK_RE, "source_url"),
                        ):
                            found = pattern.search(raw)
                            if found:
                                current["meta"][key] = found.group(1)
                        for label, key in _PLAIN_FIELDS:
                            found = re.search(rf"\*\*{label}\*\*:\s*([^\s｜]+)", raw)
                            if found:
                                current["meta"][key] = _int_or_text(found.group(1))
                        has_meta_line = True
                        continue
                    body.append(raw)
                continue

        flush()
        body = []
        has_meta_line = False
        current = {
            "bv": "",
            "title": title,
            "published_at": published_at,
            "url": url,
            "meta": {"section_date": published_at.isoformat() if published_at else None},
        }

    flush()
    return ParseResult(videos=videos, issues=issues)


def parse_month_file(path) -> ParseResult:
    from pathlib import Path

    return parse_month_text(Path(path).read_text(encoding="utf-8"), str(Path(path).name))
