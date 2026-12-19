"""引用对齐（task 2.3，specs/claim-extraction「原文引用完整性」）。

与 scripts/claim-validation.ts 的 ``alignQuote`` 逐行对应：

- 先找逐字子串（距离 0）；
- 否则在长度 引用±2 的全部窗口上做有界编辑距离（≤3），保留距离最小者；
- 距离为 1 时提前停止（与 TS 相同的优化，也决定了并列距离时保留先找到的窗口）。

文本偏移按 Unicode 码点计（TS 按 UTF-16 码元，两者只对增补平面字符不同；
偏移仅用于内部去重与金标匹配，见 design D4 的约定）。
"""

import re

from .constants import QUOTE_MAX_DISTANCE
from .types import QuoteAlignment

__all__ = [
    "align_quote",
    "bounded_distance",
    "normalize_transcript",
]


def normalize_transcript(text: str) -> str:
    return re.sub(r"\n+", "", text)


def bounded_distance(a: str, b: str, max_distance: int) -> int:
    """有界编辑距离：超过 max_distance 时立即返回 max_distance + 1。"""
    if abs(len(a) - len(b)) > max_distance:
        return max_distance + 1
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        row = [i]
        row_min = i
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            v = min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + cost)
            row.append(v)
            if v < row_min:
                row_min = v
        if row_min > max_distance:
            return max_distance + 1
        prev = row
    return prev[-1]


def align_quote(
    text: str, quote: str, max_distance: int = QUOTE_MAX_DISTANCE
) -> QuoteAlignment | None:
    """在 text 中定位 quote：逐字优先，其次容差窗口。找不到返回 None。"""
    if not quote:
        return None
    # text 是去换行后的形态，引用同样去换行（金标引用可能抄自分段文件）
    needle = normalize_transcript(quote)
    if not needle:
        return None
    idx = text.find(needle)
    if idx >= 0:
        return QuoteAlignment(start=idx, end=idx + len(needle), distance=0)
    best: QuoteAlignment | None = None
    q = len(needle)
    for length in range(max(1, q - 2), q + 3):
        # TS 相同的窗口扫描：距离 1 即提前停止（并列距离保留先找到的窗口）
        for start in range(0, len(text) - length + 1):
            window = text[start : start + length]
            d = bounded_distance(window, needle, max_distance)
            if d <= max_distance and (best is None or d < best.distance):
                best = QuoteAlignment(start=start, end=start + length, distance=d)
                if d == 1:
                    break
    return best
