"""可观测性映射与成本归集的测试（tasks 6.4 / 6.5 / 6.6）。"""

from apps.agent.services.observability import (
    ALWAYS_REDACT,
    OMITTED,
    REDACTED,
    CaptureMode,
    CostLedger,
    aggregate_costs,
    evaluation_attributes,
    event_attributes,
    redact_payload,
)

PAYLOAD = {
    "tool": "search_corpus",
    "call_id": "call_1",
    "quote": "所以加投的人是收不到学费的",
    "input_tokens": 1200,
    "output_tokens": 80,
    "locator": {"bv": "BV1aaa1111", "date": "2026-11-30"},
    "api_key": "sk-secret",
}


# ------------------------------------------------------------ 内容门控


def test_default_mode_is_no_content():
    assert CaptureMode.parse(None) is CaptureMode.NO_CONTENT
    assert CaptureMode.parse("") is CaptureMode.NO_CONTENT


def test_unknown_capture_value_fails_closed():
    """无法识别的取值按最保守处理，宁可少采集也不泄漏。"""
    assert CaptureMode.parse("EVERYTHING") is CaptureMode.NO_CONTENT
    assert CaptureMode.parse("span_and_event") is CaptureMode.SPAN_AND_EVENT


def test_content_omitted_by_default_but_key_preserved():
    """保留键名，让追踪里看得出「这里本来有内容」而非字段不存在。"""
    out = redact_payload(PAYLOAD, mode=CaptureMode.NO_CONTENT)
    assert out["quote"] == OMITTED
    assert "所以加投" not in str(out)


def test_secrets_redacted_even_when_capture_enabled():
    out = redact_payload(PAYLOAD, mode=CaptureMode.SPAN_AND_EVENT)
    assert out["api_key"] == REDACTED
    assert out["quote"] == PAYLOAD["quote"]
    assert ALWAYS_REDACT


def test_span_only_includes_content():
    out = redact_payload({"quote": "原文"}, mode=CaptureMode.SPAN_ONLY)
    assert out["quote"] == "原文"


def test_event_only_does_not_include_span_content():
    out = redact_payload({"quote": "原文"}, mode=CaptureMode.EVENT_ONLY)
    assert out["quote"] == OMITTED


def test_nested_payload_is_recursed():
    out = redact_payload(
        {"nested": {"text": "语料原文", "count": 3}}, mode=CaptureMode.NO_CONTENT
    )
    assert out["nested"]["text"] == OMITTED
    assert out["nested"]["count"] == 3


def test_extra_sensitive_keys():
    payload = {"my_secret_field": "x"}
    out = redact_payload(
        payload, mode=CaptureMode.SPAN_AND_EVENT, extra_sensitive=frozenset({"my_secret_field"})
    )
    assert out["my_secret_field"] == REDACTED


# ------------------------------------------------------------ span 属性


def test_standard_and_custom_namespaces_are_separated():
    attrs = event_attributes(
        "tool_call",
        PAYLOAD,
        run_id=7,
        seq=3,
        stage="specialist",
        conversation_id="conv-1",
        provider="dashscope",
        model="qwen-max",
    )
    assert attrs["gen_ai.operation.name"] == "execute_tool"
    assert attrs["gen_ai.provider.name"] == "dashscope"
    assert attrs["gen_ai.request.model"] == "qwen-max"
    assert attrs["gen_ai.conversation.id"] == "conv-1"
    assert attrs["gen_ai.agent.name"] == "specialist"
    assert attrs["gen_ai.tool.name"] == "search_corpus"
    assert attrs["gen_ai.tool.call.id"] == "call_1"
    assert attrs["gen_ai.usage.input_tokens"] == 1200
    assert attrs["gen_ai.usage.output_tokens"] == 80
    # 业务字段一律在自定义命名空间下
    assert attrs["daxiao.run_id"] == 7
    assert attrs["daxiao.event_seq"] == 3
    assert attrs["daxiao.locator"] == {"bv": "BV1aaa1111", "date": "2026-11-30"}


def test_business_fields_never_occupy_standard_names():
    attrs = event_attributes(
        "tool_result",
        PAYLOAD,
        run_id=1,
        seq=0,
        stage="specialist",
        conversation_id="c",
    )
    custom = [k for k in attrs if k.startswith("daxiao.")]
    standard = [k for k in attrs if k.startswith("gen_ai.")]
    assert custom and standard
    assert not (set(custom) & set(standard))


def test_seq_always_exported():
    """seq 是三路消费共用的顺序基准，缺了它追踪无法与回放对齐。"""
    for kind in ("stage_start", "tool_call", "tool_result", "refusal", "final"):
        attrs = event_attributes(
            kind, {}, run_id=2, seq=9, stage="gate", conversation_id="c"
        )
        assert attrs["daxiao.event_seq"] == 9


def test_error_type_exported_when_present():
    attrs = event_attributes(
        "tool_timeout",
        {"error_type": "timeout"},
        run_id=1,
        seq=2,
        stage="specialist",
        conversation_id="c",
    )
    assert attrs["error.type"] == "timeout"


def test_evaluation_attributes():
    attrs = evaluation_attributes(
        name="citation_accuracy", score_value=0.93, score_label="pass", explanation="47/51"
    )
    assert attrs["gen_ai.evaluation.name"] == "citation_accuracy"
    assert attrs["gen_ai.evaluation.score.value"] == 0.93
    assert attrs["gen_ai.evaluation.score.label"] == "pass"
    assert attrs["gen_ai.evaluation.explanation"] == "47/51"


def test_evaluation_omits_absent_fields():
    attrs = evaluation_attributes(name="routing_accuracy", score_value=1.0)
    assert "gen_ai.evaluation.score.label" not in attrs


# ------------------------------------------------------------ 成本归集


def test_ledger_accumulates_all_calls():
    ledger = CostLedger()
    ledger.record(tokens_in=100, tokens_out=10, cost_micros=500, purpose="answer")
    ledger.record(tokens_in=50, tokens_out=5, cost_micros=200, purpose="format_retry")
    ledger.record(tokens_in=80, tokens_out=40, cost_micros=300, purpose="compaction")
    assert ledger.calls == 3
    assert ledger.token_in == 230
    assert ledger.token_out == 55
    assert ledger.cost_micros == 1000
    assert ledger.cost_is_partial is False
    assert set(ledger.by_purpose) == {"answer", "format_retry", "compaction"}


def test_unknown_cost_does_not_zero_the_total():
    """无法计价与免费是两种事实：标记出来，但不清零已知部分。"""
    ledger = CostLedger()
    ledger.record(tokens_in=100, tokens_out=10, cost_micros=500)
    ledger.record(tokens_in=100, tokens_out=10, cost_micros=None)
    assert ledger.cost_micros == 500
    assert ledger.cost_is_partial is True
    assert ledger.unknown_cost_calls == 1


def test_ledger_dict_roundtrip():
    ledger = CostLedger()
    ledger.record(tokens_in=1, tokens_out=1, cost_micros=2)
    as_dict = ledger.as_dict()
    assert as_dict["cost_micros"] == 2
    assert as_dict["cost_is_partial"] is False


def test_aggregate_counts_unpriced_runs():
    rows = [
        {"cost_micros": 100},
        {"cost_micros": None},
        {"cost_micros": 250},
    ]
    agg = aggregate_costs(rows)
    assert agg == {
        "runs": 3,
        "cost_micros": 350,
        "priced_runs": 2,
        "unpriced_runs": 1,
    }


def test_aggregate_empty():
    assert aggregate_costs([]) == {
        "runs": 0,
        "cost_micros": 0,
        "priced_runs": 0,
        "unpriced_runs": 0,
    }
