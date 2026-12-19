"""语义类型标注与命中率口径（tasks 5.6）。

5.6 的验收点逐条对应：「大盘成功站上了3300点」→ 行情描述、境外指数点位 → 境外标的、
无确认记录时命中率呈现为「无数据」而非 0%。
"""

from apps.agent.services.semantic_label import (
    LabelVerdict,
    SemanticLabel,
    classify,
    coerce,
    countable,
    detect_market_description,
    detect_overseas,
    extract_levels,
    hit_rate,
    split_by_label,
)

ASSERTION = "self_assertion"


# ------------------------------------------------------- 验收点一：行情描述


def test_completed_market_statement_is_description():
    """验收样例：这是在讲已经发生的事，不是一次可判对错的预测。"""
    verdict = classify("大盘成功站上了3300点", model_label=ASSERTION)
    assert verdict.label is SemanticLabel.MARKET_DESCRIPTION
    assert verdict.counted is False


def test_description_signals_are_recorded():
    verdict = classify("大盘成功站上了3300点")
    assert "站上了" in verdict.signals
    assert "成功" in verdict.signals


def test_forward_marker_vetoes_description_downgrade():
    """「会成功站上」是预测：前瞻标记必须压过完成体标记。"""
    assert detect_market_description("大盘会成功站上3300点") == ()
    verdict = classify("我认为大盘会成功站上3300点", model_label=ASSERTION)
    assert verdict.label is SemanticLabel.SELF_ASSERTION
    assert verdict.counted is True


def test_plain_forward_statement_is_not_description():
    assert detect_market_description("明天大盘将挑战3500点") == ()


def test_current_state_without_forward_marker_is_description():
    assert classify("目前大盘在3300点上方运行").label is SemanticLabel.MARKET_DESCRIPTION


# ------------------------------------------------------- 验收点二：境外标的


def test_overseas_index_point_is_overseas_target():
    """验收样例：本项目行情只有上证综指，日经点位无法验证。"""
    verdict = classify("日经指数站上45000点", model_label=ASSERTION)
    assert verdict.label is SemanticLabel.OVERSEAS_TARGET
    assert verdict.counted is False
    assert "无法验证" in verdict.reason


def test_overseas_beats_description_in_precedence():
    """境外优先于行情描述：不可验证是更硬的排除理由。"""
    assert detect_market_description("日经指数站上了45000点") != ()
    assert classify("日经指数站上了45000点").label is SemanticLabel.OVERSEAS_TARGET


def test_overseas_beats_model_assertion():
    assert classify("纳斯达克会到两万点", model_label=ASSERTION).counted is False


def test_domestic_index_vetoes_overseas():
    """「美股涨了，A股会跟上」讲的是 A 股，不能按境外排除。"""
    assert detect_overseas("美股涨了，大盘会跟上") == ()
    assert classify("美股涨了，我认为大盘会跟上", model_label=ASSERTION).counted is True


def test_overseas_without_domestic_context_detected():
    assert detect_overseas("恒生指数跌破了关键位") != ()


# ------------------------------------------------------- 验收点三：无数据 ≠ 0%


def test_hit_rate_is_none_without_verified_claims():
    """验收样例：一次都没验证过时，命中率是「无数据」，不是 0%。"""
    result = hit_rate(hits=0, verified=0, unverified=5, excluded=2)
    assert result.rate is None
    assert result.has_data is False
    assert result.display == "无数据"


def test_zero_percent_is_distinct_from_no_data():
    """验证过但全错 —— 这是 0%，必须与「无数据」区分开。"""
    result = hit_rate(hits=0, verified=3)
    assert result.rate == 0.0
    assert result.has_data is True
    assert result.display == "0.0%"


def test_hit_rate_computes_ratio():
    result = hit_rate(hits=7, verified=10)
    assert result.rate == 0.7
    assert result.display == "70.0%"


def test_hit_rate_tracks_excluded_and_unverified():
    """分母之外的数量要单独可见，否则「无数据」看起来像统计出错。"""
    result = hit_rate(hits=1, verified=2, unverified=9, excluded=4)
    assert result.unverified == 9
    assert result.excluded == 4


# ------------------------------------------------------- 其余类型与优先级


def test_historical_review_is_not_counted():
    verdict = classify("我在2015年说过大盘会到5178点", model_label=ASSERTION)
    assert verdict.label is SemanticLabel.HISTORICAL_REVIEW
    assert verdict.counted is False


def test_third_party_relay_is_not_counted():
    verdict = classify("有人说我会预测到4000点", model_label=ASSERTION)
    assert verdict.label is SemanticLabel.THIRD_PARTY_RELAY
    assert verdict.counted is False


def test_assertion_requires_first_person_support():
    """模型说是本人宣称，但文本里没有第一人称：不予采信。"""
    verdict = classify("明年会站上4000点", model_label=ASSERTION)
    assert verdict.label is SemanticLabel.UNCLASSIFIED
    assert verdict.overridden is True
    assert verdict.counted is False


def test_genuine_assertion_is_counted():
    verdict = classify("我判断上证会到3800点", model_label=ASSERTION)
    assert verdict.label is SemanticLabel.SELF_ASSERTION
    assert verdict.overridden is False
    assert verdict.counted is True


def test_non_assertion_model_labels_pass_through():
    verdict = classify("大盘今天涨了", model_label="market_description")
    assert verdict.label is SemanticLabel.MARKET_DESCRIPTION
    assert verdict.overridden is False


# ------------------------------------------------------- 模型标签收敛


def test_unknown_model_label_becomes_unclassified():
    """模型可能编造标签名：既不崩，也不默认成「本人宣称」。"""
    verdict = classify("大盘会到4000点", model_label="strong_prediction")
    assert verdict.label is SemanticLabel.UNCLASSIFIED
    assert verdict.counted is False


def test_missing_model_label_is_unclassified():
    assert classify("大盘会到4000点").label is SemanticLabel.UNCLASSIFIED
    assert classify("大盘会到4000点", model_label=None).model_label is None


def test_coerce_accepts_enum_and_string():
    assert coerce("self_assertion") is SemanticLabel.SELF_ASSERTION
    assert coerce(SemanticLabel.OVERSEAS_TARGET) is SemanticLabel.OVERSEAS_TARGET
    assert coerce("nonsense") is None
    assert coerce(None) is None


def test_label_display_names_are_chinese():
    assert SemanticLabel.SELF_ASSERTION.display == "本人明确宣称"
    assert SemanticLabel.OVERSEAS_TARGET.display == "境外标的"
    assert SemanticLabel.UNCLASSIFIED.display == "未分类"


def test_only_assertion_is_counted():
    counted = [label for label in SemanticLabel if label.counted]
    assert counted == [SemanticLabel.SELF_ASSERTION]


# ------------------------------------------------------- 聚合与点位


def test_split_by_label_covers_every_label():
    verdicts = [
        classify("大盘成功站上了3300点"),
        classify("日经站上45000点"),
        classify("我判断上证会到3800点", model_label=ASSERTION),
    ]
    counts = split_by_label(verdicts)
    assert set(counts) == set(SemanticLabel)
    assert counts[SemanticLabel.MARKET_DESCRIPTION] == 1
    assert counts[SemanticLabel.OVERSEAS_TARGET] == 1
    assert counts[SemanticLabel.SELF_ASSERTION] == 1
    assert countable(verdicts) == 1


def test_countable_excludes_everything_else():
    assert countable([LabelVerdict(SemanticLabel.UNCLASSIFIED, "x")]) == 0


def test_extract_levels():
    assert extract_levels("大盘会站上3300点，然后到3500点") == (3300, 3500)
    assert extract_levels("没有点位") == ()


def test_empty_text_is_unclassified():
    assert classify("").label is SemanticLabel.UNCLASSIFIED
