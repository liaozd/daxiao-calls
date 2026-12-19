"""逐字引用闸门（specs/answer-grounding「逐字引用强制」「原文与修正分离」）。

判定是确定性的：引用要么能在定位符指向的源文本中逐字找到，要么在容许的编辑
距离内找到最接近的连续片段并据源文本纠正回来，否则剔除。不存在「看起来对
就放行」的路径 —— 这是整个平台可信度的地基。
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum


class CitationVerdict(StrEnum):
    VERBATIM = "verbatim"
    ASR_CORRECTED = "asr_corrected"
    UNLOCATABLE = "unlocatable"
    NOT_VERBATIM = "not_verbatim"
    EMPTY = "empty"

    @property
    def accepted(self) -> bool:
        return self in (CitationVerdict.VERBATIM, CitationVerdict.ASR_CORRECTED)


# 修正读法的身份标签：呈现时必须带上，否则读者分不清哪句是原话、哪句是我们的读法
CORRECTED_LABEL = "系统修正"


@dataclass
class Citation:
    """一条待校验的引用。

    quote 是模型给出的文本；校验通过后 quote 会被规整为**源文本里的逐字片段**，
    模型的写法移到 corrected。因此下游永远可以信任 quote 是原文。
    """

    quote: str
    locator: dict = field(default_factory=dict)
    corrected: str = ""
    verdict: CitationVerdict | None = None
    reason: str = ""
    char_offset: int | None = None

    def as_payload(self) -> dict:
        """给呈现层的双字段视图：原文与修正并存，绝不同时缺位。

        修正读法是可选的，原文不是 —— 所以 `verbatim` 永远有值，而 `corrected`
        为空时 `corrected_label` 也为空，模板不需要自己猜该不该显示标签。
        """
        return {
            "verbatim": self.quote,
            "corrected": self.corrected,
            "corrected_label": CORRECTED_LABEL if self.corrected else "",
            "locator": self.locator,
            "verdict": self.verdict.value if self.verdict else "",
            "reason": self.reason,
            "char_offset": self.char_offset,
        }


SourceResolver = Callable[[dict], "str | None"]


def bounded_edit_distance(a: str, b: str, limit: int) -> int:
    """编辑距离，超过 limit 立即返回 limit+1。

    提前退出是必要的：闸门会在源文本上滑动比对，全长 DP 的成本随语料线性放大，
    而这里只需要知道「是否超过容许距离」。
    """
    la, lb = len(a), len(b)
    if abs(la - lb) > limit:
        return limit + 1
    if la == 0:
        return lb
    if lb == 0:
        return la

    previous = list(range(lb + 1))
    for i in range(1, la + 1):
        current = [i] + [0] * lb
        ai = a[i - 1]
        row_min = current[0]
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            current[j] = min(
                previous[j] + 1,      # 删除
                current[j - 1] + 1,   # 插入
                previous[j - 1] + cost,  # 替换
            )
            if current[j] < row_min:
                row_min = current[j]
        # 整行都超限就不必继续
        if row_min > limit:
            return limit + 1
        previous = current
    return previous[lb]


def best_substring(source: str, quote: str, limit: int) -> tuple[int, int, str] | None:
    """在 source 中找与 quote 编辑距离最小且不超过 limit 的连续片段。

    返回 (起始偏移, 结束偏移, 片段原文)。找不到返回 None。

    决胜规则（编辑距离相同时）：
      1. 片段长度与 quote 最接近者优先 —— 这样「改了一个字」不会被误判成
         「少引了一个字」，返回的是模型真正想引的那段，假设最少；
      2. 仍相同则取更靠前的位置，保证判定与扫描顺序无关、可复现。

    只在长度与 quote 相差不超过 limit 的窗口内比对 —— 拼接或大段截断的引用
    长度会明显偏离，这一层就能先挡掉大部分，不必逐窗跑 DP。
    """
    n, m = len(source), len(quote)
    if n == 0 or m == 0:
        return None

    min_len = max(1, m - limit)
    best: tuple[int, int, str] | None = None
    # 不可达的哨兵；候选必须显式通过 distance <= limit 才参与比较，
    # 否则 limit=0 时长度决胜会让距离 1 的片段被误接受。
    best_key = (limit + 1, limit + 1, n)

    for start in range(n):
        if n - start < min_len:
            break
        for length in range(min_len, min(m + limit, n - start) + 1):
            gap = abs(length - m)
            if gap > limit:
                continue
            candidate = source[start : start + length]
            distance = bounded_edit_distance(quote, candidate, limit)
            if distance > limit:
                continue
            key = (distance, gap, start)
            if key < best_key:
                best_key = key
                best = (start, start + length, candidate)
                if distance == 0 and gap == 0:
                    return best
    return best


def verify_citation(
    citation: Citation,
    resolve: SourceResolver,
    *,
    max_edit_distance: int = 3,
) -> Citation:
    """就地判定一条引用并返回（原对象被规整，quote 保证为源文本逐字片段）。"""
    quote = (citation.quote or "").strip()
    if not quote:
        citation.verdict = CitationVerdict.EMPTY
        citation.reason = "引用为空"
        return citation

    source = resolve(citation.locator)
    if source is None:
        citation.verdict = CitationVerdict.UNLOCATABLE
        citation.reason = "定位符无法解析回源文本"
        return citation

    offset = source.find(quote)
    if offset >= 0:
        citation.verdict = CitationVerdict.VERBATIM
        citation.reason = ""
        citation.char_offset = offset
        return citation

    match = best_substring(source, quote, max_edit_distance)
    if match is None:
        citation.verdict = CitationVerdict.NOT_VERBATIM
        citation.reason = (
            "引用与源文本不一致（改写、拼接或省略），"
            f"且在容许的 {max_edit_distance} 个编辑距离内找不到对应片段"
        )
        return citation

    start, end, verbatim = match
    # 规整：quote 变回源文本的逐字片段，模型原本的写法留作 corrected
    citation.corrected = quote
    citation.quote = verbatim
    citation.char_offset = start
    citation.verdict = CitationVerdict.ASR_CORRECTED
    citation.reason = f"按 ASR 容差接受，已据源文本纠正（源片段区间 {start}:{end}）"
    return citation


@dataclass
class GateOutcome:
    accepted: list[Citation]
    dropped: list[Citation]
    # 全部被剔除时必须转拒答，而不是发布一条无引用的结论
    all_dropped: bool

    @property
    def dropped_reasons(self) -> list[str]:
        return [c.reason for c in self.dropped]


def verify_citations(
    citations: list[Citation],
    resolve: SourceResolver,
    *,
    max_edit_distance: int = 3,
) -> GateOutcome:
    """批量校验。

    返回的 all_dropped 覆盖两种情形：传入了引用但全部被剔除，以及压根没有引用。
    两者都不得发布 —— 「结论无引用」与「引用全部无效」在准入上是同一个结果。
    """
    accepted: list[Citation] = []
    dropped: list[Citation] = []
    for citation in citations:
        verify_citation(citation, resolve, max_edit_distance=max_edit_distance)
        if citation.verdict is not None and citation.verdict.accepted:
            accepted.append(citation)
        else:
            dropped.append(citation)
    return GateOutcome(accepted=accepted, dropped=dropped, all_dropped=not accepted)
