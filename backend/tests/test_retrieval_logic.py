"""检索融合与行情触及的测试（tasks 3.3 / 3.4 / 3.6 的纯逻辑部分）。"""

from datetime import date, timedelta

import pytest

from apps.kb.services.levels import (
    Direction,
    SimpleBar,
    TouchStatus,
    extract_point_mentions,
    first_touch,
    is_valid_point_level,
)
from apps.kb.services.ranking import retrieve, rrf_fuse

MIN_LEVEL, MAX_LEVEL = 1000, 99999


# ------------------------------------------------------------ RRF 融合


def test_single_channel_hit_still_returned():
    """任一路无命中时必须仍返回另一路的结果。"""
    fused = rrf_fuse({"keyword": [], "vector": ["c1", "c2"]})
    assert [h.key for h in fused] == ["c1", "c2"]
    assert all(h.channels == ("vector",) for h in fused)


def test_both_channels_boost_score():
    fused = rrf_fuse({"keyword": ["c1", "c2"], "vector": ["c2", "c3"]})
    top = fused[0]
    assert top.key == "c2", "两路都命中的应排最前"
    assert set(top.channels) == {"keyword", "vector"}
    assert top.ranks == {"keyword": 2, "vector": 1}


def test_ties_are_ordered_deterministically():
    fused = rrf_fuse({"keyword": ["b", "a"], "vector": []})
    scores = [h.score for h in fused]
    assert scores == sorted(scores, reverse=True)
    again = rrf_fuse({"keyword": ["b", "a"], "vector": []})
    assert [h.key for h in again] == [h.key for h in fused]


def test_empty_everywhere_is_empty():
    assert rrf_fuse({"keyword": [], "vector": []}) == []


def test_threshold_separates_low_relevance():
    """全部低于阈值时是「有候选但不够相关」，不得当成有效命中。"""
    outcome = retrieve(
        {"keyword": ["c1"], "vector": []},
        low_relevance_threshold=0.5,
        top_k=8,
    )
    assert outcome.effective == []
    assert outcome.empty is True
    assert outcome.has_any_candidate is True


def test_effective_and_low_relevance_split():
    # c1 双路命中分值最高；c3 单路末位，分值低于阈值
    outcome = retrieve(
        {"keyword": ["c1", "c2", "c3"], "vector": ["c1"]},
        low_relevance_threshold=1 / 62,
        top_k=8,
    )
    keys = [h.key for h in outcome.effective]
    assert keys == ["c1", "c2"], "低于阈值的 c3 不得进入有效命中"
    assert [h.key for h in outcome.low_relevance] == ["c3"]
    assert outcome.has_any_candidate is True


def test_top_k_caps_effective_without_promoting_low():
    outcome = retrieve(
        {"keyword": [f"c{i:02d}" for i in range(10)], "vector": []},
        low_relevance_threshold=0.0,
        top_k=3,
    )
    assert [h.key for h in outcome.effective] == ["c00", "c01", "c02"]
    assert len(outcome.effective) == 3


def test_no_candidates_at_all():
    outcome = retrieve({"keyword": [], "vector": []}, low_relevance_threshold=0.1, top_k=8)
    assert outcome.empty is True
    assert outcome.has_any_candidate is False


# ------------------------------------------------------------ 点位提取


@pytest.mark.parametrize(
    "text,expected",
    [
        ("大盘会到3300点", [3300]),
        ("3200点之下都是机会，4000点是目标", [3200, 4000]),
        ("没有点位的一句话", []),
        ("两点钟开会", []),
        ("第三点很重要", []),
    ],
)
def test_extract_point_mentions(text, expected):
    got = extract_point_mentions(text, min_level=MIN_LEVEL, max_level=MAX_LEVEL)
    assert [m.level for m in got] == expected


def test_out_of_range_level_skipped():
    """境外标的与 ASR 数字流按普通文本处理，不当作点位。"""
    text = "日经到了45000点，印度80000点，A股3300点"
    got = extract_point_mentions(text, min_level=1000, max_level=9999)
    assert [m.level for m in got] == [3300]


def test_mention_keeps_verbatim_and_offset():
    text = "大盘会到3300点"
    mention = extract_point_mentions(text, min_level=MIN_LEVEL, max_level=MAX_LEVEL)[0]
    assert mention.verbatim == "3300点"
    assert text[mention.offset :].startswith("3300点")


def test_is_valid_point_level_bounds():
    assert is_valid_point_level(3300, min_level=1000, max_level=9999) is True
    assert is_valid_point_level(999, min_level=1000, max_level=9999) is False
    assert is_valid_point_level(45000, min_level=1000, max_level=9999) is False


# ------------------------------------------------------------ 触及计算


def _bars(closes, start=date(2026, 1, 5)):
    """从 start 起逐个交易日生成行情（简化为逐日递增，够覆盖口径判定）。"""
    return [SimpleBar(date=start + timedelta(days=i), close=c) for i, c in enumerate(closes)]


def test_upward_touch_within_window():
    bars = _bars([3000, 3100, 3200, 3300])
    result = first_touch(bars, level=3200, start=bars[0].date, horizon=3)
    assert result.status is TouchStatus.TOUCHED
    assert result.direction is Direction.UP
    assert result.first_touch_date == bars[2].date
    assert result.touched is True


def test_downward_breach():
    bars = _bars([3000, 2950, 2900, 2800])
    result = first_touch(bars, level=2900, start=bars[0].date, horizon=3)
    assert result.status is TouchStatus.TOUCHED
    assert result.direction is Direction.DOWN
    assert result.first_touch_date == bars[2].date


def test_untouched_after_full_window():
    bars = _bars([3000, 3100, 3200, 3300])
    result = first_touch(bars, level=2900, start=bars[0].date, horizon=3)
    assert result.status is TouchStatus.UNTOUCHED
    assert result.first_touch_date is None
    assert result.touched is False


def test_immature_window_is_not_untouched():
    """窗口未走完 MUST NOT 报未触及 —— 那是把「还不知道」说成「没有」。"""
    bars = _bars([3000, 3100])
    result = first_touch(bars, level=3500, start=bars[0].date, horizon=90)
    assert result.status is TouchStatus.IMMATURE
    assert result.touched is None
    assert result.trading_days_available == 1


def test_first_touch_not_last():
    bars = _bars([3000, 3400, 3100, 3500])
    result = first_touch(bars, level=3300, start=bars[0].date, horizon=3)
    assert result.first_touch_date == bars[1].date


def test_start_on_non_trading_day_uses_next_bar():
    """起点非交易日时，窗口从其后的第一个交易日起算。"""
    bars = _bars([3000, 3100, 3200], start=date(2026, 1, 5))
    saturday = date(2026, 1, 3)  # 早于首根行情
    result = first_touch(bars, level=3200, start=saturday, horizon=3)
    assert result.status is TouchStatus.TOUCHED
    assert result.trading_days_available == 3


def test_start_between_bars():
    bars = _bars([3000, 3100, 3200, 3300], start=date(2026, 1, 5))
    # 起点取第二根行情日：基准收盘是 3100，窗口从第三根起算
    result = first_touch(bars, level=3300, start=date(2026, 1, 6), horizon=2)
    assert result.baseline_close == 3100
    assert result.status is TouchStatus.TOUCHED
    assert result.first_touch_date == bars[3].date


def test_start_after_all_bars_is_immature():
    bars = _bars([3000, 3100])
    result = first_touch(bars, level=3200, start=date(2030, 1, 1), horizon=30)
    assert result.status is TouchStatus.IMMATURE
    assert result.trading_days_available == 0


def test_equal_level_direction_is_flat():
    bars = _bars([3000, 3000, 3100])
    result = first_touch(bars, level=3000, start=bars[0].date, horizon=2)
    assert result.direction is Direction.FLAT
    assert result.status is TouchStatus.TOUCHED


def test_invalid_horizon_rejected():
    with pytest.raises(ValueError):
        first_touch(_bars([3000]), level=3100, start=date(2026, 1, 5), horizon=0)
