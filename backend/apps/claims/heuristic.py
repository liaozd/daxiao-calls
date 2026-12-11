"""启发式态度与展示方向（task 2.9，specs/heuristic-attitude）。

与 scripts/heuristic.ts 逐行对应。启发式结果 MUST 存于独立来源并标注
「启发式」，确认方向存在时一律以确认方向展示。
"""

from dataclasses import dataclass

from .constants import BEAR_KEYWORDS, BULL_KEYWORDS, Direction
from .types import Call
from .verification import is_public_semantic_call

__all__ = [
    "DisplayDirection",
    "HeuristicAttitude",
    "display_direction",
    "heuristic_attitude",
]


@dataclass(frozen=True)
class HeuristicAttitude:
    direction: Direction
    score: int
    hits: list[str]


def heuristic_attitude(quote: str) -> HeuristicAttitude:
    """关键词计分的启发式态度；仅供展示参考，不进入正式统计。"""
    score = 0
    hits: list[str] = []
    for keyword in BULL_KEYWORDS:
        if keyword in quote:
            score += 1
            hits.append(keyword)
    for keyword in BEAR_KEYWORDS:
        if keyword in quote:
            score -= 1
            hits.append(keyword)
    direction = Direction.BULL if score > 0 else Direction.BEAR if score < 0 else Direction.NEUTRAL
    return HeuristicAttitude(direction=direction, score=score, hits=hits)


@dataclass(frozen=True)
class DisplayDirection:
    direction: Direction
    source: str  # confirmed | heuristic


def display_direction(call: Call, heuristic: Direction) -> DisplayDirection:
    """已确认语义方向优先；否则回退启发式。"""
    if is_public_semantic_call(call) and call.direction is not Direction.NEUTRAL:
        return DisplayDirection(direction=call.direction, source="confirmed")
    return DisplayDirection(direction=heuristic, source="heuristic")
