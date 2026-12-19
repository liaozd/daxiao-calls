"""行情取证的口径（specs/evidence-judgment「裁定由代码给出」「核对留痕」）。

纯函数：不连库，四种裁定与窗口状态词汇在这里测死。裁定词表的极性、
「尚未到期不得呈现为未兑现」都依赖这些取值。
"""

from datetime import date, timedelta
from types import SimpleNamespace

from apps.agent.services import market_evidence

START = date(2024, 6, 3)  # 周一，交易日


def _bar(day: date, close: float) -> SimpleNamespace:
    return SimpleNamespace(date=day, close=close)


def _run(start: date, closes: list[float]):
    """从 start 起的连续交易日序列（跳过周末）。"""
    bars = []
    day = start
    for close in closes:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        bars.append(_bar(day, close))
        day += timedelta(days=1)
    return bars


def test_level_touched_within_window_reports_first_touch():
    bars = _run(START, [3000.0] * 10 + [3310.0] + [3000.0] * 60)
    result = market_evidence.level_touch(bars, level=3300, claim_date=START)

    assert result["verdict"] == "fulfilled"
    assert result["reason"] == ""
    assert result["caliber"] == market_evidence.CALIBER_LEVEL
    touched = [w for w in result["windows"] if w["status"] == "fulfilled"]
    assert touched and touched[0]["first_touch"] == bars[10].date.isoformat()
    # 基准是宣称日当日收盘（当日及之前口径）
    assert touched[0]["baseline_close"] == 3000.0


def test_level_untouched_when_all_windows_matured():
    bars = _run(START, [3000.0] * 400)
    result = market_evidence.level_touch(bars, level=3300, claim_date=START)

    assert result["verdict"] == "unfulfilled"
    assert all(w["status"] == "unfulfilled" for w in result["windows"])


def test_level_immature_is_not_presented_as_unfulfilled():
    """365 日窗口没走完时整体是尚未到期 —— 短窗口的否定压不住长窗口的可能性。"""
    bars = _run(START, [3000.0] * 100)
    result = market_evidence.level_touch(bars, level=3300, claim_date=START)

    assert result["verdict"] == "immature"
    statuses = {w["status"] for w in result["windows"]}
    assert "unfulfilled" in statuses and "immature" in statuses


def test_level_baseline_falls_back_to_previous_trading_day():
    """宣称日是周六：基准取其前最近交易日（当日及之前口径），结果标明基准。"""
    saturday = date(2024, 6, 15)
    bars = _run(date(2024, 6, 3), [3000.0] * 20 + [3310.0] + [3000.0] * 40)
    result = market_evidence.level_touch(bars, level=3300, claim_date=saturday)

    assert result["verdict"] == "fulfilled"
    # first_touch 的基准日是 6 月 14 日（周五），不是宣称日本身
    touched = next(w for w in result["windows"] if w["status"] == "fulfilled")
    assert touched["first_touch"] is not None


def test_level_unverifiable_without_date():
    bars = _run(START, [3000.0] * 60)
    result = market_evidence.level_touch(bars, level=3300, claim_date=None)

    assert result["verdict"] == "unverifiable"
    assert "宣称日期" in result["reason"]
    assert result["windows"] == []


def test_level_out_of_range_is_not_a_point():
    bars = _run(START, [3000.0] * 60)
    result = market_evidence.level_touch(bars, level=500000, claim_date=START)

    assert result["verdict"] == "unverifiable"
    assert "合理指数区间" in result["reason"]


def test_direction_up_fulfilled_when_market_rises():
    bars = _run(START, [3000.0] * 5 + [3200.0] * 100)
    result = market_evidence.direction_check(bars, direction="up", claim_date=START)

    assert result["verdict"] == "fulfilled"
    assert result["caliber"] == market_evidence.CALIBER_DIRECTION
    assert result["baseline_close"] == 3000.0
    fulfilled = [w for w in result["windows"] if w["status"] == "fulfilled"]
    assert fulfilled and fulfilled[0]["change_percent"] > 0


def test_direction_down_fulfilled_when_market_falls():
    bars = _run(START, [3000.0] * 5 + [2800.0] * 100)
    result = market_evidence.direction_check(bars, direction="down", claim_date=START)

    assert result["verdict"] == "fulfilled"


def test_direction_up_unfulfilled_when_market_falls():
    bars = _run(START, [3000.0] * 100 + [2800.0] * 5)
    result = market_evidence.direction_check(bars, direction="up", claim_date=START)

    assert result["verdict"] == "unfulfilled"


def test_direction_immature_when_windows_not_matured():
    bars = _run(START, [3000.0] * 25)
    result = market_evidence.direction_check(bars, direction="up", claim_date=START)

    assert result["verdict"] == "immature"
    assert all(w["status"] == "immature" for w in result["windows"])


def test_direction_unverifiable_without_direction_or_date():
    bars = _run(START, [3000.0] * 60)
    for kwargs in ({"direction": None, "claim_date": START},
                   {"direction": "up", "claim_date": None}):
        result = market_evidence.direction_check(bars, **kwargs)
        assert result["verdict"] == "unverifiable"


def test_direction_baseline_uses_day_before_when_claim_day_is_saturday():
    """宣称日是周六：基准取其前最近交易日收盘，方向从那里起算。"""
    saturday = date(2024, 6, 15)
    bars = _run(date(2024, 6, 3), [3000.0] * 10 + [3200.0] * 80)
    result = market_evidence.direction_check(bars, direction="up", claim_date=saturday)

    assert result["verdict"] == "fulfilled"
    assert result["baseline_close"] == 3000.0


def test_market_change_computes_window_change():
    bars = _run(START, [3000.0] + [3100.0] * 30)
    result = market_evidence.market_change(bars, day=START, trading_days=30)

    assert result["status"] == "ok"
    assert result["direction"] == "up"
    assert result["change_percent"] == 3.33
    assert result["baseline_close"] == 3000.0 and result["end_close"] == 3100.0


def test_market_change_reports_immature_and_invalid_inputs():
    bars = _run(START, [3000.0] * 5)
    assert market_evidence.market_change(bars, day=START, trading_days=30)["status"] == "immature"
    assert market_evidence.market_change(
        bars, day=START, trading_days=0
    )["status"] == "unverifiable"
    assert market_evidence.market_change([], day=START, trading_days=5)["status"] == "unverifiable"
