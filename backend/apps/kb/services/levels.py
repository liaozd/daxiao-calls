"""点位提及与行情触及计算
（specs/hybrid-retrieval「数值与标识符精确匹配」「行情触及计算」）。

全部是纯函数：输入一段有序行情与一个起点，输出可核对的结论。
不碰数据库，因此可以在没有 Postgres 的情况下把口径测死。
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol

# 「3–5 位数字 + 点」。只认这个形态，避免把「两点」「第三点」这类中文序数误当点位。
POINT_RE = re.compile(r"(?<![\d.])(\d{3,5})\s*点")


class TouchStatus(StrEnum):
    TOUCHED = "touched"
    UNTOUCHED = "untouched"
    IMMATURE = "immature"


class Direction(StrEnum):
    UP = "up"        # 点位高于起点收盘：向上触及
    DOWN = "down"    # 点位低于起点收盘：向下告破
    FLAT = "flat"    # 与起点收盘相同，方向无意义


class Bar(Protocol):
    date: date
    close: float


@dataclass(frozen=True)
class SimpleBar:
    """测试与离线计算用的轻量行情条。"""

    date: date
    close: float


@dataclass(frozen=True)
class PointMention:
    level: int
    offset: int
    verbatim: str


def is_valid_point_level(level: int, *, min_level: int, max_level: int) -> bool:
    """落在合理指数区间内才算点位。

    越界数字（日经 4 万 5、印度 8 万、或 ASR 数字流）按普通文本处理，
    不当作点位 —— 这是既有实现里混入境外标的与噪声的直接教训。
    """
    return min_level <= level <= max_level


def extract_point_mentions(
    text: str, *, min_level: int, max_level: int
) -> list[PointMention]:
    """按出现顺序提取点位提及。越界的数字被跳过，不改写原文。"""
    mentions = []
    for match in POINT_RE.finditer(text):
        level = int(match.group(1))
        if not is_valid_point_level(level, min_level=min_level, max_level=max_level):
            continue
        mentions.append(
            PointMention(level=level, offset=match.start(), verbatim=match.group(0))
        )
    return mentions


@dataclass(frozen=True)
class TouchResult:
    status: TouchStatus
    direction: Direction
    first_touch_date: date | None
    baseline_close: float | None
    trading_days_available: int
    horizon: int

    @property
    def touched(self) -> bool | None:
        """None 表示尚未到期 —— 与「已确认未触及」是两种事实，不得混用。"""
        if self.status is TouchStatus.IMMATURE:
            return None
        return self.status is TouchStatus.TOUCHED


def _baseline(bars: Sequence[Bar], start: date) -> tuple[float | None, int]:
    """起点收盘与起点之后的第一个交易日下标。

    起点非交易日时，窗口从其后的第一个交易日起算。
    """
    baseline_close = None
    first_after = None
    for index, bar in enumerate(bars):
        if bar.date <= start:
            baseline_close = bar.close
            first_after = index + 1
        else:
            break
    if baseline_close is None:
        # 起点早于全部行情：从第一根开始算
        first_after = 0
    return baseline_close, first_after or 0


def first_touch(
    bars: Sequence[Bar],
    *,
    level: float,
    start: date,
    horizon: int,
) -> TouchResult:
    """按交易日口径判断起点之后 horizon 个交易日内是否首次触及该点位。

    bars MUST 按日期升序。窗口内首次触及即返回，不看之后。
    """
    if horizon <= 0:
        raise ValueError("horizon 必须为正整数")

    baseline_close, first_after = _baseline(bars, start)
    window = list(bars[first_after : first_after + horizon])

    if baseline_close is None:
        direction = Direction.FLAT
    elif level > baseline_close:
        direction = Direction.UP
    elif level < baseline_close:
        direction = Direction.DOWN
    else:
        direction = Direction.FLAT

    available = len(window)
    if available < horizon:
        return TouchResult(
            status=TouchStatus.IMMATURE,
            direction=direction,
            first_touch_date=None,
            baseline_close=baseline_close,
            trading_days_available=available,
            horizon=horizon,
        )

    for bar in window:
        close = float(bar.close)
        if direction is Direction.UP and close >= level:
            return TouchResult(
                TouchStatus.TOUCHED, direction, bar.date, baseline_close, available, horizon
            )
        if direction is Direction.DOWN and close <= level:
            return TouchResult(
                TouchStatus.TOUCHED, direction, bar.date, baseline_close, available, horizon
            )
        if direction is Direction.FLAT and close == level:
            return TouchResult(
                TouchStatus.TOUCHED, direction, bar.date, baseline_close, available, horizon
            )

    return TouchResult(
        TouchStatus.UNTOUCHED, direction, None, baseline_close, available, horizon
    )
