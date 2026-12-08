"""由代码计算的数值结论。

模型负责说结论，代码负责算结论。任何出现在答案里的数字，都必须能在本模块
算出的集合里找到（含四舍五入变体）——找不到就是无依据数字，由 policy_gate 剔除。

四舍五入变体是这套比对能否落地的关键：代码算出 3.4567%，模型写「涨 3.5%」
是同一事实的两种表述，若只比严格相等，闸门会把正确答案拦成误报。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol


def _require_order(start: date, end: date) -> None:
    """倒序窗口是调用方的错误，不是「数据不足」。

    返回 None 会让它和「行情还没覆盖到这个区间」混成同一个状态，
    而这两者该做的事完全不同：前者该改代码，后者该拒答。
    """
    if end < start:
        raise ValueError(f"end({end}) 不得早于 start({start})")


class OhlcBar(Protocol):
    """区间聚合需要高低点；first_touch 只看收盘，故与 levels.Bar 分开定义。

    Django 的 IndexBar 与 ingest.bars.BarRow 都满足这个形状。
    """

    date: date
    open: float
    high: float
    low: float
    close: float


def rounded_variants(value: float, *, places: tuple[int, ...] = (0, 1, 2)) -> tuple[float, ...]:
    """一个数值的多种精度写法，供无依据数字比对使用。"""
    return tuple(round(float(value), p) for p in places)


@dataclass(frozen=True)
class PctChange:
    start_date: date
    end_date: date
    start_close: float
    end_close: float

    @property
    def points(self) -> float:
        return self.end_close - self.start_close

    @property
    def percent(self) -> float:
        if not self.start_close:
            raise ValueError("起点收盘为 0，无法计算涨跌幅")
        return (self.end_close - self.start_close) / self.start_close * 100.0

    @property
    def direction(self) -> str:
        if self.points > 0:
            return "up"
        if self.points < 0:
            return "down"
        return "flat"

    def gate_values(self) -> tuple[float, ...]:
        """这个结论允许出现在答案里的数字形态。"""
        values = [self.start_close, self.end_close, self.points, self.percent]
        out: list[float] = []
        for value in values:
            out.extend(rounded_variants(abs(value)))
        return tuple(sorted(set(out)))


@dataclass(frozen=True)
class RangeAggregate:
    start_date: date
    end_date: date
    trading_days: int
    highest: float
    highest_date: date
    lowest: float
    lowest_date: date
    first_close: float
    last_close: float

    @property
    def amplitude_percent(self) -> float:
        if not self.lowest:
            raise ValueError("区间低点为 0，无法计算振幅")
        return (self.highest - self.lowest) / self.lowest * 100.0

    def gate_values(self) -> tuple[float, ...]:
        values = [
            self.highest,
            self.lowest,
            self.first_close,
            self.last_close,
            self.highest - self.lowest,
            self.amplitude_percent,
            float(self.trading_days),
        ]
        out: list[float] = []
        for value in values:
            out.extend(rounded_variants(abs(value)))
        return tuple(sorted(set(out)))


@dataclass(frozen=True)
class DaySpan:
    start_date: date
    end_date: date
    calendar_days: int
    trading_days: int

    def gate_values(self) -> tuple[float, ...]:
        return rounded_variants(float(abs(self.calendar_days))) + rounded_variants(
            float(self.trading_days)
        )


def _window(bars: Sequence[OhlcBar], start: date, end: date) -> list[OhlcBar]:
    """闭区间 [start, end] 内的行情，按日期升序。"""
    _require_order(start, end)
    return [b for b in sorted(bars, key=lambda b: b.date) if start <= b.date <= end]


def _nearest(bars: Sequence[OhlcBar], day: date, *, before: bool) -> OhlcBar | None:
    """取最接近某日的行情。

    起点落在非交易日时必须有明确取法，否则「自 10 月 1 日以来涨了多少」会静默
    变成另一天的结论。
    """
    if not bars:
        return None
    ordered = sorted(bars, key=lambda b: b.date)
    if before:
        candidates = [b for b in ordered if b.date <= day]
        return candidates[-1] if candidates else None
    candidates = [b for b in ordered if b.date >= day]
    return candidates[0] if candidates else None


def pct_change(
    bars: Sequence[OhlcBar],
    *,
    start: date,
    end: date,
) -> PctChange | None:
    """区间涨跌幅。起点取 start 当日或其之前最近交易日，终点取 end 或其之前最近交易日。

    返回 None 表示行情不足以构成一个区间（缺起点或终点），调用方据此拒绝发布数字，
    而不是拿 0 顶上。
    """
    _require_order(start, end)
    start_bar = _nearest(bars, start, before=True)
    end_bar = _nearest(bars, end, before=True)
    if start_bar is None or end_bar is None or end_bar.date < start_bar.date:
        return None
    if start_bar.date == end_bar.date:
        return None
    return PctChange(
        start_date=start_bar.date,
        end_date=end_bar.date,
        start_close=float(start_bar.close),
        end_close=float(end_bar.close),
    )


def range_aggregate(
    bars: Sequence[OhlcBar],
    *,
    start: date,
    end: date,
) -> RangeAggregate | None:
    """区间内的最高/最低/振幅/交易日数聚合。少于 2 天不构成区间。"""
    window = _window(bars, start, end)
    if len(window) < 2:
        return None
    high_bar = max(window, key=lambda b: (float(b.high), b.date))
    low_bar = min(window, key=lambda b: (float(b.low), b.date))
    return RangeAggregate(
        start_date=window[0].date,
        end_date=window[-1].date,
        trading_days=len(window),
        highest=float(high_bar.high),
        highest_date=high_bar.date,
        lowest=float(low_bar.low),
        lowest_date=low_bar.date,
        first_close=float(window[0].close),
        last_close=float(window[-1].close),
    )


def day_span(
    bars: Sequence[OhlcBar],
    *,
    start: date,
    end: date,
) -> DaySpan:
    """自然日与交易日两个口径都给。

    只给自然日会让「三个交易日后」这类说法无法核验；只给交易日又会让
    「一年来」读起来失真。
    """
    _require_order(start, end)
    return DaySpan(
        start_date=start,
        end_date=end,
        calendar_days=(end - start).days,
        trading_days=sum(1 for b in bars if start < b.date <= end),
    )


def points_to_percent(points: float, base: float) -> float:
    """点位换算成涨幅。"""
    if not base:
        raise ValueError("基准为 0，无法换算")
    return points / base * 100.0


def percent_to_points(percent: float, base: float) -> float:
    """涨幅换算成点位。"""
    return base * percent / 100.0


def gate_values_for(
    bars: Sequence[OhlcBar],
    *,
    start: date,
    end: date,
) -> tuple[float, ...]:
    """一次区间问答允许出现的全部数字。

    这是给 policy_gate 的 ``computed_values``：答案里的数字只要落在这里，
    就有可能来自行情计算而非模型编造。空区间返回空集，
    于是任何数字都会被视为无依据 —— 这比放行编造数字更符合本项目的取向。
    """
    values: list[float] = []
    for result in (
        pct_change(bars, start=start, end=end),
        range_aggregate(bars, start=start, end=end),
        day_span(bars, start=start, end=end),
    ):
        if result is not None:
            values.extend(result.gate_values())
    return tuple(sorted(set(values)))
