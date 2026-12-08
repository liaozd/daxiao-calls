"""预算与上下文控制的测试（tasks 4.5 / 4.6 / 4.7 的纯逻辑部分）。"""

import pytest

from apps.agent.services.budget import Budget, BudgetExceeded, BudgetKind, BudgetSpec
from apps.agent.services.context import (
    CompactionTrigger,
    condense,
    decide_trigger,
    estimate_tokens,
    is_overflow_error,
    pressure_trigger,
    select_region,
    spill_result,
)

SPEC = BudgetSpec(max_requests=3, max_input_tokens=1000, wall_clock_seconds=60)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


# ------------------------------------------------------------ 预算


def test_request_limit_enforced():
    budget = Budget(SPEC)
    for _ in range(3):
        budget.request(10)
    assert budget.exhausted is True
    with pytest.raises(BudgetExceeded) as excinfo:
        budget.request(10)
    assert excinfo.value.kind is BudgetKind.REQUESTS


def test_input_token_limit_counts_resent_context():
    """每轮重发已读内容必须计入，否则只数请求次数约束不了成本。"""
    budget = Budget(SPEC)
    budget.request(400)
    budget.request(400)
    assert budget.remaining_input_tokens == 200
    with pytest.raises(BudgetExceeded) as excinfo:
        budget.request(300)
    assert excinfo.value.kind is BudgetKind.INPUT_TOKENS
    assert budget.requests_used == 2, "被拒的请求不得计入已用"


def test_wall_clock_limit():
    clock = FakeClock()
    budget = Budget(SPEC, clock=clock)
    budget.request(10)
    clock.advance(61)
    assert budget.exhausted is True
    with pytest.raises(BudgetExceeded) as excinfo:
        budget.request(10)
    assert excinfo.value.kind is BudgetKind.WALL_CLOCK


def test_check_and_commit_are_separable():
    """把关在工具流水线前置阶段，记账在调用发起后。"""
    budget = Budget(SPEC)
    budget.check_before_request(500)
    assert budget.requests_used == 0
    budget.commit_request(500)
    assert budget.requests_used == 1
    assert budget.input_tokens_used == 500


def test_snapshot_reports_progress():
    budget = Budget(SPEC)
    budget.request(250)
    snap = budget.snapshot()
    assert snap["requests_used"] == 1
    assert snap["max_requests"] == 3
    assert snap["input_tokens_used"] == 250
    assert snap["exhausted"] is False


def test_exceeded_message_is_explainable():
    budget = Budget(BudgetSpec(max_requests=1, max_input_tokens=10, wall_clock_seconds=60))
    budget.request(5)
    with pytest.raises(BudgetExceeded) as excinfo:
        budget.request(5)
    assert "上限" in excinfo.value.detail


# ------------------------------------------------------------ token 估算


def test_estimate_tokens_weights_cjk_higher():
    assert estimate_tokens("") == 0
    assert estimate_tokens("价投") == 2
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("价投abcd") == 3


# ------------------------------------------------------------ 外置


def test_short_result_not_spilled():
    result = spill_result("短内容", ref="chunk:1", max_inline_chars=100, preview_chars=20)
    assert result.spilled is False
    assert result.inline_text == "短内容"


def test_long_result_spilled_with_head_and_tail():
    text = "甲" * 50 + "乙" * 1000 + "丙" * 50
    result = spill_result(text, ref="chunk:7", max_inline_chars=200, preview_chars=40)
    assert result.spilled is True
    assert result.stored_text == text, "全文必须完整保留，外置不是丢弃"
    assert result.inline_text.startswith("甲" * 40)
    assert result.inline_text.endswith("丙" * 40)
    assert "chunk:7" in result.inline_text
    assert len(result.inline_text) < len(text)
    assert result.original_chars == len(text)


def test_spill_at_exact_boundary_not_spilled():
    text = "x" * 200
    assert spill_result(text, ref="r", max_inline_chars=200, preview_chars=40).spilled is False


def test_spill_event_payload_records_scale():
    result = spill_result("x" * 500, ref="chunk:3", max_inline_chars=100, preview_chars=20)
    payload = result.event_payload()
    assert payload["ref"] == "chunk:3"
    assert payload["original_chars"] == 500
    assert payload["inline_chars"] < 500


# ------------------------------------------------------------ 压缩


def test_pressure_trigger_boundary():
    """阈值是 window - buffer；等于阈值即触发。"""
    assert pressure_trigger(estimated_tokens=6999, window_limit=20000, buffer_tokens=13000) is False
    assert pressure_trigger(estimated_tokens=7000, window_limit=20000, buffer_tokens=13000) is True
    assert pressure_trigger(estimated_tokens=9000, window_limit=20000, buffer_tokens=13000) is True
    assert pressure_trigger(estimated_tokens=7000, window_limit=0, buffer_tokens=100) is False


def test_overflow_detection():
    assert is_overflow_error("Error code: 400 - context_length_exceeded") is True
    assert is_overflow_error("This model's maximum context length is 8192 tokens") is True
    assert is_overflow_error("输入超出上下文长度限制") is True
    assert is_overflow_error("connection reset by peer") is False


def test_overflow_takes_priority_over_pressure():
    trigger = decide_trigger(
        estimated_tokens=100, window_limit=20000, buffer_tokens=13000, overflow=True
    )
    assert trigger is CompactionTrigger.OVERFLOW


def test_no_trigger_below_threshold():
    assert (
        decide_trigger(estimated_tokens=1000, window_limit=20000, buffer_tokens=13000)
        is CompactionTrigger.NONE
    )


def test_select_region_keeps_recent_verbatim():
    """近期部分必须原样保留：摘要会丢失定位符，而准入阶段还要用它逐字校验。"""
    items = list(range(10))
    older, recent = select_region(items, keep_recent=3)
    assert older == [0, 1, 2, 3, 4, 5, 6]
    assert recent == [7, 8, 9]


def test_select_region_when_shorter_than_keep():
    older, recent = select_region([1, 2], keep_recent=5)
    assert older == []
    assert recent == [1, 2]


def test_select_region_keep_zero_summarizes_all():
    older, recent = select_region([1, 2, 3], keep_recent=0)
    assert older == [1, 2, 3]
    assert recent == []


# ------------------------------------------------------------ 压缩投影


HISTORY = [
    {"role": "system", "content": "逐字校验契约"},
    {"role": "user", "content": "他最近怎么看"},
    {"role": "assistant", "content": "先查语料", "tool_calls": [{"id": "c1"}]},
    {"role": "tool", "tool_call_id": "c1", "content": "原文" * 600},
    {"role": "assistant", "content": "再查行情"},
]


def test_condense_keeps_contract_and_recent_verbatim():
    projected, result = condense(
        HISTORY,
        trigger=CompactionTrigger.PRESSURE,
        keep_recent=1,
        summarize=lambda region: "已检索一次，未做行情核对",
    )

    # system 契约是提示词本身，不是历史：原样留在首位
    assert projected[0] is HISTORY[0]
    assert projected[1]["content"].startswith("【较早执行历史的压缩摘要")
    assert "已检索一次" in projected[1]["content"]
    assert projected[-1] is HISTORY[-1]
    assert result.summarized_count == 3
    assert result.tokens_after < result.tokens_before
    assert result.shrunk is True


def test_condense_never_leaves_an_orphan_tool_response():
    """切点落在工具调用组中间时，请求体本身就非法：整组必须留在同一侧。"""
    projected, result = condense(
        HISTORY,
        trigger=CompactionTrigger.OVERFLOW,
        keep_recent=2,  # 裸切会把 tool 响应留在近期侧开头
        summarize=lambda region: "摘要",
    )

    assert [m["role"] for m in projected[2:]] == ["assistant"]
    assert result.summarized_count == 3
    assert result.trigger is CompactionTrigger.OVERFLOW


def test_condense_reports_when_there_is_nothing_to_compact():
    """压不动要能被看出来：否则溢出重试会在同一份历史上原地打转。"""
    projected, result = condense(
        HISTORY,
        trigger=CompactionTrigger.PRESSURE,
        keep_recent=99,
        summarize=lambda region: "不该被调用",
    )

    assert projected == HISTORY
    assert result.summarized_count == 0
    assert result.tokens_after == result.tokens_before
    assert result.shrunk is False
