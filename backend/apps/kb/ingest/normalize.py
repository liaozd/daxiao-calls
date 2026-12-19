"""查询侧的同音规范化。

语料是 ASR 产物，同音误写集中在常见抽象词上（实测「价投」约半数被写成
加投/架投/加头，而「地球顶」122 次零变体）。对策是把匹配搬到拼音层：
入库时额外存一份无声调拼音，查询时把问题也转成拼音去匹配。

语料原文 MUST NOT 被改写 —— 否则引用闸门无原文可校验。
"""

import re
from functools import lru_cache

from pypinyin import Style, lazy_pinyin

_CJK_RE = re.compile(r"[一-鿿]")


@lru_cache(maxsize=8192)
def _syllable(char: str) -> str:
    return lazy_pinyin(char, style=Style.NORMAL)[0]


def to_pinyin(text: str) -> str:
    """汉字逐字转无声调音节，音节之间用空格分隔；连续的非汉字原样成组。

    分隔音节而不是连写，是为了让 trigram 落在音节边界附近 —— 连写会让
    「价投」与「投价」这类跨词组合产生假配。
    """
    tokens: list[str] = []
    buffer: list[str] = []

    def flush():
        if buffer:
            tokens.append("".join(buffer))
            buffer.clear()

    for char in text:
        if _CJK_RE.match(char):
            flush()
            tokens.append(_syllable(char))
        elif char.isspace():
            flush()
        else:
            buffer.append(char)
    flush()
    return " ".join(tokens)


def normalize_for_index(text: str) -> str:
    """入库时写入 text_normalized 列的形态。"""
    return to_pinyin(text)


def query_forms(query: str) -> dict[str, str]:
    """一次查询的两种匹配形态：原文走精确/关键词通道，拼音走同音通道。"""
    return {"raw": query, "pinyin": to_pinyin(query)}
