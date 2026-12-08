"""检索结果融合（specs/hybrid-retrieval「关键词与语义双路召回」「空结果可区分」）。

融合是纯函数，与数据库无关：各通道各自返回有序候选，这里按倒数排名融合，
再按相关度阈值把「有效命中」与「低相关」分开。

区分低相关而不是直接丢弃，是为了让调用方能作出可解释的拒答 —— 「检索过但都不够
相关」与「语料里根本没有」是两种不同的事实，混为一谈会让拒答理由失真。
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FusedHit:
    key: str
    score: float
    # 命中来自哪些通道，便于解释「为什么这条排在前面」
    channels: tuple[str, ...] = field(default_factory=tuple)
    ranks: dict = field(default_factory=dict)


def rrf_fuse(rankings: dict[str, list[str]], *, k: int = 60) -> list[FusedHit]:
    """倒数排名融合。

    单通道无命中不影响另一通道：缺席的通道对该 key 不贡献分值，而不是把整条
    结果判空。
    """
    scores: dict[str, float] = {}
    channels: dict[str, list[str]] = {}
    ranks: dict[str, dict[str, int]] = {}

    for channel, ordered in rankings.items():
        for rank, key in enumerate(ordered, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            channels.setdefault(key, []).append(channel)
            ranks.setdefault(key, {})[channel] = rank

    fused = [
        FusedHit(
            key=key,
            score=score,
            channels=tuple(channels[key]),
            ranks=ranks[key],
        )
        for key, score in scores.items()
    ]
    # 分值降序；同分按 key 排序，保证结果稳定可复现
    fused.sort(key=lambda hit: (-hit.score, hit.key))
    return fused


@dataclass(frozen=True)
class RetrievalOutcome:
    effective: list[FusedHit]
    low_relevance: list[FusedHit]
    top_k: int

    @property
    def empty(self) -> bool:
        return not self.effective

    @property
    def has_any_candidate(self) -> bool:
        """有候选但都不够相关 —— 与「一条都没有」是两种事实。"""
        return bool(self.low_relevance)


def split_by_relevance(
    hits: list[FusedHit],
    *,
    low_relevance_threshold: float,
    top_k: int,
) -> RetrievalOutcome:
    effective = [h for h in hits if h.score >= low_relevance_threshold][:top_k]
    low = [h for h in hits if h.score < low_relevance_threshold]
    # 有效命中不足时不把低相关顶上来充数，否则拒答语义会被稀释
    return RetrievalOutcome(effective=effective, low_relevance=low, top_k=top_k)


def retrieve(
    rankings: dict[str, list[str]],
    *,
    rrf_k: int = 60,
    low_relevance_threshold: float,
    top_k: int,
) -> RetrievalOutcome:
    return split_by_relevance(
        rrf_fuse(rankings, k=rrf_k),
        low_relevance_threshold=low_relevance_threshold,
        top_k=top_k,
    )
