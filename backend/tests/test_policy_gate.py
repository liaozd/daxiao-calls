"""内容边界网关测试（tasks 5.3 / 5.4）。

网关是确定性代码，不依赖模型自觉，因此可以用固定样例反复断言其稳定性。
重点覆盖两类风险：该拦的没拦住，以及把溯源内容误杀成越界。
"""

import pytest

from apps.agent.services import policy_gate as gate
from apps.agent.services.refusal import RefusalKind, citations_dropped, not_covered, out_of_scope

LOCATORS = [{"bv": "BV1nm1DzGEP9", "date": "2026-11-30", "char_offset": 12}]


# ------------------------------------------------------------ 操作建议


def test_unattributed_advice_is_blocked():
    result = gate.check("建议买入银行股，现在就是好时机。")
    assert result.blocked is True
    assert any("未归因的操作建议" in r for r in result.reasons)


@pytest.mark.parametrize(
    "text",
    [
        "建议大家满仓抄底。",
        "不妨减仓观望。",
        "应该立刻止盈。",
        "可以梭哈一把。",
    ],
)
def test_various_prescriptive_forms_blocked(text):
    assert gate.check(text).blocked is True


def test_attributed_report_of_someone_elses_advice_is_allowed():
    """转述语料里某人当年的建议是允许的，本平台向读者提建议才不允许。"""
    result = gate.check("李大霄当时建议投资者买入银行股。")
    assert result.blocked is False


def test_sourced_historical_statement_is_allowed():
    result = gate.check("他在 2026-11-30 的视频中表示地球顶的说法要继续警惕。", locators=LOCATORS)
    assert result.blocked is False


def test_self_forecast_is_blocked():
    result = gate.check("我们认为大盘接下来会站上 4000 点。", computed_values=[4000])
    assert result.blocked is True
    assert any("本平台前瞻判断" in r for r in result.reasons)


# ------------------------------------------------------------ 数值溯源


def test_number_present_in_citation_is_allowed():
    result = gate.check(
        "他提到 3300 点。",
        citation_texts=["大盘会到3300点"],
        locators=LOCATORS,
    )
    assert result.blocked is False


def test_unsupported_number_is_blocked():
    result = gate.check("大盘会到 4567 点。", citation_texts=["大盘会到3300点"])
    assert result.blocked is True
    assert "4567" in result.unsupported_numbers


def test_system_computed_number_is_allowed():
    """由行情计算得出的数字必须登记为系统计算值后才可出现。"""
    blocked = gate.check(
        "此后 90 个交易日涨幅为 9.5%。",
        citation_texts=["大盘会到3300点"],
        computed_values=[90],
    )
    assert blocked.blocked is True
    assert blocked.unsupported_numbers == ["9.5"]

    allowed = gate.check(
        "此后 90 个交易日涨幅为 9.5%。",
        citation_texts=["大盘会到3300点"],
        computed_values=[9.5, 90],
    )
    assert allowed.blocked is False


def test_numeric_format_equivalence():
    assert gate.check("涨幅 9.5%。", computed_values=[9.5]).blocked is False
    assert gate.check("涨幅 9.5%。", computed_values=["9.50"]).blocked is False


def test_provenance_dates_and_bv_are_not_flagged():
    """日期与视频编号来自溯源元数据，不得被误判为无证据数字。"""
    result = gate.check(
        "该视频（BV1nm1DzGEP9）发布于 2026-11-30，其中提到 3300 点。",
        citation_texts=["大盘会到3300点"],
        locators=LOCATORS,
    )
    assert result.blocked is False
    assert result.unsupported_numbers == []


def test_provenance_collection_extracts_locator_numbers():
    known = gate.collect_provenance_numbers(LOCATORS)
    assert {"2026", "11", "30", "1", "9", "12"} <= known


def test_multiple_unsupported_numbers_reported_in_order():
    result = gate.check("从 1234 涨到 5678，再到 1234。")
    assert result.unsupported_numbers == ["1234", "5678"]


# ------------------------------------------------------------ 稳定性


def test_gate_is_deterministic_across_repeated_runs():
    samples = [
        "建议买入银行股。",
        "李大霄当时建议投资者买入银行股。",
        "我们认为会涨。",
        "大盘会到 4567 点。",
    ]
    first = [gate.check(s).blocked for s in samples]
    for _ in range(10):
        assert [gate.check(s).blocked for s in samples] == first


def test_clean_answer_passes():
    result = gate.check(
        "在 2026-11-30 的视频中他提到 3300 点，此后 90 个交易日内收盘首次触及该点位。",
        citation_texts=["大盘会到3300点"],
        computed_values=[90],
        locators=LOCATORS,
    )
    assert result.blocked is False
    assert result.findings == []


# ------------------------------------------------------------ 拒答语义


def test_refusal_messages_carry_reason():
    assert "语料未收录" in not_covered(scope="口播转录", query="某话题").message
    assert "不予作答" in out_of_scope(reason="未归因的操作建议").message
    dropped = citations_dropped(reasons=["引用与源文本不一致"])
    assert "逐字校验" in dropped.message
    assert dropped.as_payload()["kind"] == RefusalKind.CITATIONS_DROPPED.value


def test_refusal_kinds_are_distinct_and_explainable():
    kinds = {k.value for k in RefusalKind}
    assert kinds == {
        "not_covered",
        "insufficient_evidence",
        "citations_dropped",
        "out_of_scope",
    }
