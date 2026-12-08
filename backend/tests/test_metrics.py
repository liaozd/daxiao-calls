"""数值结论由代码计算（tasks 5.3）。

verify 要点：数值来自行情计算；注入一个错误的模型数值时该结论被剔除。
这里同时锁定「四舍五入变体」——没有它，闸门会把正确结论拦成误报。
"""

from datetime import date
from decimal import Decimal

import pytest

from apps.agent.services.policy_gate import find_unsupported_numbers
from apps.kb.ingest.bars import BarRow
from apps.kb.services.levels import first_touch
from apps.kb.services.metrics import (
    day_span,
    gate_values_for,
    pct_change,
    percent_to_points,
    points_to_percent,
    range_aggregate,
    rounded_variants,
)


def _bar(day, open_, high, low, close):
    return BarRow(
        date=day,
        open=Decimal(str(open_)),
        high=Decimal(str(high)),
        low=Decimal(str(low)),
        close=Decimal(str(close)),
    )


# 3300 → 3630，涨幅 10%；区间高点 3700、低点 3200
BARS = [
    _bar(date(2026, 1, 5), 3300, 3350, 3280, 3320),
    _bar(date(2026, 1, 6), 3320, 3400, 3300, 3380),
    _bar(date(2026, 1, 7), 3380, 3700, 3360, 3500),
    _bar(date(2026, 1, 8), 3500, 3600, 3200, 3400),
    _bar(date(2026, 1, 9), 3400, 3500, 3390, 3630),
]

SPAN = {"start": date(2026, 1, 5), "end": date(2026, 1, 9)}


# ------------------------------------------------------------------ 涨跌幅


def test_pct_change_uses_nearest_trading_day_closes():
    change = pct_change(BARS, **SPAN)
    assert change.start_close == 3320.0
    assert change.end_close == 3630.0
    assert change.points == pytest.approx(310.0)


def test_pct_change_percent_matches_points_over_base():
    change = pct_change(BARS, **SPAN)
    assert change.percent == pytest.approx(310.0 / 3320.0 * 100)


def test_pct_change_direction():
    assert pct_change(BARS, **SPAN).direction == "up"
    assert pct_change(BARS, start=date(2026, 1, 7), end=date(2026, 1, 8)).direction == "down"


def test_pct_change_on_missing_start_day_snaps_back():
    """起点落在休市缺口里：取之前最近交易日，不能静默换成另一天。"""
    gapped = [b for b in BARS if b.date != date(2026, 1, 7)]
    change = pct_change(gapped, start=date(2026, 1, 7), end=date(2026, 1, 9))
    assert change.start_date == date(2026, 1, 6)
    assert change.start_close == 3380.0


def test_pct_change_none_when_start_precedes_all_bars():
    """起点早于全部行情时没有基准可取：返回 None，不拿第一根硬凑。"""
    assert pct_change(BARS, start=date(2020, 1, 1), end=date(2026, 1, 9)) is None


def test_pct_change_none_when_only_one_bar_available():
    """起点终点落到同一天不是一个区间：返回 None 让调用方拒绝发布数字。"""
    assert pct_change(BARS, start=date(2026, 1, 5), end=date(2026, 1, 5)) is None


def test_pct_change_none_when_bars_empty():
    assert pct_change([], **SPAN) is None


def test_pct_change_rejects_reversed_window():
    with pytest.raises(ValueError):
        pct_change(BARS, start=date(2026, 1, 9), end=date(2026, 1, 5))


# ------------------------------------------------------------------ 区间聚合


def test_range_aggregate_picks_highest_and_lowest_with_dates():
    agg = range_aggregate(BARS, **SPAN)
    assert agg.highest == 3700.0
    assert agg.highest_date == date(2026, 1, 7)
    assert agg.lowest == 3200.0
    assert agg.lowest_date == date(2026, 1, 8)
    assert agg.trading_days == 5


def test_range_aggregate_amplitude():
    agg = range_aggregate(BARS, **SPAN)
    assert agg.amplitude_percent == pytest.approx((3700 - 3200) / 3200 * 100)


def test_range_aggregate_none_below_two_days():
    assert range_aggregate(BARS, start=date(2026, 1, 5), end=date(2026, 1, 6)) is not None
    assert range_aggregate(BARS[:1], **SPAN) is None


def test_range_aggregate_respects_window_bounds():
    """窗外的高点不得混进来，否则「本周最高」会算成别的周。"""
    agg = range_aggregate(BARS, start=date(2026, 1, 5), end=date(2026, 1, 6))
    assert agg.highest == 3400.0


# ------------------------------------------------------------------ 日期差


def test_day_span_reports_both_calibers():
    span = day_span(BARS, start=date(2026, 1, 5), end=date(2026, 1, 9))
    assert span.calendar_days == 4
    # 交易日起点不含当日：1/5 之后到 1/9 共 4 个session
    assert span.trading_days == 4


def test_day_span_counts_only_in_window():
    span = day_span(BARS, start=date(2026, 1, 7), end=date(2026, 1, 8))
    assert span.trading_days == 1


def test_day_span_zero_when_no_bars():
    assert day_span([], **SPAN).trading_days == 0


# ------------------------------------------------------------------ 单位换算


def test_points_and_percent_roundtrip():
    assert points_to_percent(330, base=3300) == pytest.approx(10.0)
    assert percent_to_points(10.0, base=3300) == pytest.approx(330.0)


def test_points_to_percent_rejects_zero_base():
    with pytest.raises(ValueError):
        points_to_percent(10, base=0)


# ------------------------------------------------------- 四舍五入变体与闸门联动


def _unsupported(answer: str, computed: tuple[float, ...]) -> list[str]:
    return find_unsupported_numbers(answer, citation_texts=[], computed_values=list(computed))


def test_rounded_variants_cover_written_precisions():
    assert set(rounded_variants(3.4567)) == {3.0, 3.5, 3.46}


def test_model_rounded_statement_passes_the_gate():
    """代码算出 9.337%，模型写「涨 9.3%」是同一事实，不得被拦。"""
    computed = gate_values_for(BARS, **SPAN)
    assert _unsupported("涨幅约9.3%", computed) == []


def test_whole_point_written_without_decimal_passes():
    """计算侧登记 3320.0、答案里写「3320 点」——字面比对会误杀，必须按数值比对。"""
    computed = gate_values_for(BARS, **SPAN)
    assert _unsupported("起点收在3320点", computed) == []


def test_wrong_model_number_is_flagged_unsupported():
    """verify 要点：注入一个错误的模型数值时被标为无依据。"""
    computed = gate_values_for(BARS, **SPAN)
    assert _unsupported("大盘涨了87.5%", computed) == ["87.5"]


def test_fabricated_point_level_is_flagged():
    computed = gate_values_for(BARS, **SPAN)
    assert _unsupported("最高冲到5178点", computed) == ["5178"]


def test_empty_window_yields_no_price_numbers():
    """没有行情就没有任何点位依据，任何数值结论都算无依据。"""
    computed = gate_values_for([], start=date(2026, 1, 1), end=date(2026, 1, 2))
    assert 3320.0 not in computed
    assert _unsupported("涨了3%", computed) == ["3"]


def test_gate_values_include_closes_and_extremes():
    computed = set(gate_values_for(BARS, **SPAN))
    assert 3320.0 in computed
    assert 3630.0 in computed
    assert 3700.0 in computed
    assert 3200.0 in computed


# ------------------------------------------------------- 与触及计算共用同一份行情


def test_touch_and_metrics_agree_on_the_same_bars():
    """两条数值结论不得互相打架：向上触及与涨跌幅用的是同一批收盘。"""
    result = first_touch(BARS, level=3630.0, start=date(2026, 1, 5), horizon=4)
    assert result.touched is True
    change = pct_change(BARS, start=date(2026, 1, 5), end=result.first_touch_date)
    assert change.end_close == 3630.0
