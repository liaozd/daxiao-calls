"""bars 解析：降级规则与 Decimal 精度。

点位触及判定直接读 high/low，所以这里的每条降级规则都对应一种「会不会冤枉一个
预测」的后果，测试锁的是后果而不是实现细节。
"""

from datetime import date, datetime
from decimal import Decimal

import pytest
from django.conf import settings

from apps.kb.ingest.bars import load_index_file, parse_bars


def _row(**over):
    base = {"date": "2026-01-05", "open": 3400.0, "high": 3450.0, "low": 3380.0, "close": 3420.0}
    base.update(over)
    return base


def _one(**over):
    result = parse_bars([_row(**over)])
    assert len(result.rows) == 1, result.issues
    return result.rows[0]


# ------------------------------------------------------------------ 正常解析


def test_clean_row_parses():
    bar = _one()
    assert bar.date == date(2026, 1, 5)
    assert bar.close == Decimal("3420.00")


def test_decimal_is_exact_not_binary():
    """float 直接构造 Decimal 会带进二进制误差，入库前必须是十进制精确值。"""
    noisy = 96.05
    assert Decimal(noisy) != Decimal("96.05")  # 前提：float 构造确实有误差
    assert _one(open=noisy).open == Decimal("96.05")


def test_rounds_to_two_places():
    assert _one(close=3420.005).close == Decimal("3420.01")
    assert _one(close=3420.004).close == Decimal("3420.00")


def test_numeric_strings_accepted():
    """抓取侧偶尔会把数字写成字符串，不该因此丢一整天。"""
    assert _one(close="3421.5").close == Decimal("3421.50")


def test_datetime_and_date_objects_accepted():
    assert _one(date=datetime(2026, 1, 5, 15, 0)).date == date(2026, 1, 5)
    assert _one(date=date(2026, 1, 5)).date == date(2026, 1, 5)


def test_date_with_time_suffix_accepted():
    assert _one(date="2026-01-05T00:00:00").date == date(2026, 1, 5)


# ------------------------------------------------------------------ 整行剔除


def test_unparsable_date_rejects_row():
    result = parse_bars([_row(date="昨天")])
    assert result.rows == ()
    assert result.rejected == 1
    assert "date 无法解析" in result.issues[0].reason


def test_missing_date_rejects_row():
    row = _row()
    del row["date"]
    assert parse_bars([row]).rejected == 1


def test_non_numeric_price_rejects_row():
    result = parse_bars([_row(high="涨停")])
    assert result.rejected == 1
    assert "high" in result.issues[0].reason


def test_missing_price_field_rejects_row():
    row = _row()
    del row["low"]
    result = parse_bars([row])
    assert result.rejected == 1
    assert "low" in result.issues[0].reason


def test_zero_and_negative_prices_reject_row():
    """零价与非正价会让点位判定出现除零式的荒谬结论，必须剔除。"""
    assert parse_bars([_row(close=0)]).rejected == 1
    assert parse_bars([_row(low=-3.5)]).rejected == 1


def test_boolean_is_not_a_price():
    """True 是 int 的子类，不挡住就会被当成价格 1。"""
    assert parse_bars([_row(close=True)]).rejected == 1


def test_non_dict_item_rejected():
    result = parse_bars(["2026-01-05", _row()])
    assert len(result.rows) == 1
    assert result.rejected == 1


def test_non_list_payload_raises():
    """载荷形状错了是致命问题：静默返回空集会被当成「今天没有行情」。"""
    with pytest.raises(TypeError):
        parse_bars({"date": "2026-01-05"})


# ------------------------------------------------------- OHLC 不自洽：保留并修正


def test_high_below_close_is_repaired_not_dropped():
    """剔除整天会让 first_touch 漏掉一次真实触及，把「说中了」误判成「没说中」。"""
    result = parse_bars([_row(high=3300.0, close=3420.0)])
    assert len(result.rows) == 1
    assert result.repaired == 1
    assert result.rejected == 0
    assert result.rows[0].high == Decimal("3420.00")


def test_low_above_open_is_repaired():
    result = parse_bars([_row(low=3500.0, open=3400.0)])
    assert result.repaired == 1
    assert result.rows[0].low == Decimal("3400.00")


def test_consistent_ohlc_is_untouched():
    result = parse_bars([_row()])
    assert result.issues == ()
    assert result.rows[0].high == Decimal("3450.00")
    assert result.rows[0].low == Decimal("3380.00")


def test_repair_keeps_other_fields():
    bar = parse_bars([_row(high=1.0, open=3400.0, low=3380.0, close=3420.0)]).rows[0]
    assert bar.open == Decimal("3400.00")
    assert bar.close == Decimal("3420.00")
    assert bar.high == Decimal("3420.00")


def test_repair_issue_records_both_bounds():
    reason = parse_bars([_row(high=3300.0, low=3500.0)]).issues[0].reason
    assert "high" in reason
    assert "low" in reason


# ------------------------------------------------------------------ 顺序与重复


def test_rows_are_sorted_by_date():
    result = parse_bars([_row(date="2026-01-07"), _row(date="2026-01-05")])
    assert [r.date for r in result.rows] == [date(2026, 1, 5), date(2026, 1, 7)]
    assert any(i.kind == "out_of_order" for i in result.issues)


def test_duplicate_date_keeps_first():
    result = parse_bars([_row(close=3420.0), _row(close=9999.0)])
    assert len(result.rows) == 1
    assert result.rows[0].close == Decimal("3420.00")
    assert result.duplicates == (date(2026, 1, 5),)


def test_largest_gap_ignores_single_row():
    assert parse_bars([_row()]).largest_gap_days == 0


def test_largest_gap_measures_calendar_days():
    result = parse_bars([_row(date="2026-01-05"), _row(date="2026-01-20")])
    assert result.largest_gap_days == 15


def test_empty_payload():
    result = parse_bars([])
    assert result.rows == ()
    assert result.first_date is None
    assert result.last_date is None
    assert result.largest_gap_days == 0


# ------------------------------------------------------------------ 真实语料


def test_real_index_json_is_clean():
    """锁定已提交数据的现状：8773 行、零降级。

    这条测试是回归哨兵——抓取侧哪天改了字段名或写出脏数据，这里会立刻失败，
    而不是等到点位验证给出错误结论。
    """
    result = load_index_file(settings.INDEX_JSON)
    assert len(result.rows) == 8773
    assert result.issues == ()
    assert result.rejected == 0
    assert result.repaired == 0
    assert result.duplicates == ()
    assert result.first_date == date(1990, 12, 19)
    assert result.last_date == date(2026, 11, 27)


def test_real_index_json_ohlc_is_self_consistent():
    for bar in load_index_file(settings.INDEX_JSON).rows:
        assert bar.high >= max(bar.open, bar.close)
        assert bar.low <= min(bar.open, bar.close)
        assert bar.high >= bar.low > 0
