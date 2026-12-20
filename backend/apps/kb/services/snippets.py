"""命中片段与高亮（fan-corpus-pages tasks 3.3 / 4.4）。

字幕的行是没有标点的短语（中位 9 个字），所以片段按「行」取、按原样换行显示：
拼成一行或补标点都是在改写原文。高亮先转义再给命中处加标记，原文里的尖括号
只会作为文字出现。
"""

import re
from html import escape

from apps.kb.ingest.normalize import to_pinyin

_CJK = re.compile(r"[一-鿿]")
MARK_BEFORE, MARK_AFTER = "<mark>", "</mark>"


def locate(text: str, needle: str) -> tuple[int, int] | None:
    """首个命中在原文中的起止偏移（大小写不敏感）；没有命中返回 None。"""
    if not needle:
        return None
    found = re.search(re.escape(needle), text, flags=re.IGNORECASE)
    return (found.start(), found.end()) if found else None


def line_index(text: str, offset: int) -> int:
    """偏移量落在第几行（从 0 起）。"""
    return text.count("\n", 0, offset)


def window(text: str, start: int, *, before: int = 2, after: int = 3) -> tuple[str, int]:
    """以命中所在行为中心、前后各取若干行的逐字片段。

    返回（片段, 命中在片段中的起始偏移）。行边界之外就截断，不跨出所在的块。
    """
    lines = text.split("\n")
    hit_line = line_index(text, start)
    low = max(0, hit_line - before)
    high = min(len(lines) - 1, hit_line + after)
    snippet = "\n".join(lines[low : high + 1])
    return snippet, start - sum(len(line) + 1 for line in lines[:low])


def _merged_spans(text: str, needles: list[str]) -> list[tuple[int, int]]:
    """全部命中的起止偏移，重叠的合并成一段（嵌套的命中只包一层）。"""
    spans: list[tuple[int, int]] = []
    for needle in needles:
        if not needle:
            continue
        spans.extend(
            (found.start(), found.end())
            for found in re.finditer(re.escape(needle), text, flags=re.IGNORECASE)
        )
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def highlight(text: str, needles: list[str]) -> str:
    """先转义，再给全部命中加 <mark>；返回可以安全渲染的 HTML。"""
    parts: list[str] = []
    cursor = 0
    for start, end in _merged_spans(text, needles):
        parts.append(escape(text[cursor:start]))
        parts.append(MARK_BEFORE + escape(text[start:end]) + MARK_AFTER)
        cursor = end
    parts.append(escape(text[cursor:]))
    return "".join(parts)


def matched_runs(text: str, needles: list[str]) -> list[str]:
    """命中的写法在原文里连成一片后的文字（如分词片段拼回「美股下跌」），保序去重。"""
    return list(dict.fromkeys(text[start:end] for start, end in _merged_spans(text, needles)))


def first_hit(text: str, needles: list[str]) -> int | None:
    """任一写法在原文里的首个命中位置；都没有命中返回 None。"""
    positions = [start for start, _ in _merged_spans(text, needles)]
    return min(positions) if positions else None


def highlight_span(text: str, offset: int, length: int) -> str:
    """转义整段，只给 [offset, offset+length) 这几个字加高亮（同音命中用）。"""
    return "".join(
        (
            escape(text[:offset]),
            MARK_BEFORE,
            escape(text[offset : offset + length]),
            MARK_AFTER,
            escape(text[offset + length :]),
        )
    )


def homophone_span(text: str, query: str) -> tuple[int, int] | None:
    """按读音定位：原文里读音与查询相同的连续文字（首个）；定位不到返回 None。

    同音命中的是读音而不是字面，没法像逐字命中那样直接高亮；这里找一个读音
    相同的短片段作为「写法不同的那几个字」。查询不含汉字时不适用。
    """
    if not _CJK.search(query):
        return None
    target = to_pinyin(query)
    first_syllable, _, rest = target.partition(" ")
    if not rest:
        return None  # 单个音节太短，按读音定位会满篇假配
    size = len(query)
    for index, char in enumerate(text):
        if to_pinyin(char) != first_syllable:
            continue
        for length in (size - 1, size, size + 1):
            if length <= 0 or index + length > len(text):
                continue
            if to_pinyin(text[index : index + length]) == target:
                return index, index + length
    return None
