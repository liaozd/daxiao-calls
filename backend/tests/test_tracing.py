"""追踪导出与内容采集门控（task 6.4 / 6.5）。

追踪只是事件日志的第二个消费者，所以这里验的是投影：层级对不对、标准字段有没有
被业务字段占用、默认是否真的不采集正文、开关状态能不能从运行记录查回来。

本文件用 ``django_db(transaction=True)``：工具在独立线程与独立连接里执行，看不见
外层测试事务里未提交的行情行与语料行。
"""

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run
from apps.agent.services import graph, llm, observability, tools, tracing
from apps.kb.models import IndexBar
from tests.agent_fakes import (
    ANSWERER_MARK,
    QUOTE,
    SPECIALIST_MARK,
    VERIFIER_MARK,
    answer_json,
    source,
)

pytestmark = pytest.mark.db

NAMESPACE = "daxiao"
# 语料正文里的探针：只要它出现在任何 span 属性里，就说明正文被采集走了
MARKER = "反复强调"
LONG_SOURCE = f"{QUOTE}。{MARKER * 1200}"


class LoopChat:
    """检索角色先调一次检索工具，再交契约输出；作答与校验各一次。"""

    def __init__(self):
        self.origin = source(LONG_SOURCE)
        self.specialist_calls: list = []

    def _tool_call(self) -> llm.ChatResult:
        return llm.ChatResult(
            text="",
            tool_calls=[
                llm.ToolCall(
                    call_id="call-1",
                    name=tools.TOOL_SEARCH,
                    arguments='{"query": "钻石底"}',
                )
            ],
            usage=llm.Usage(input_tokens=20, output_tokens=4, cost_micros=6),
            model="fake-model",
        )

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if SPECIALIST_MARK in system:
            self.specialist_calls.append(list(messages))
            if len(self.specialist_calls) == 1:
                return self._tool_call()
            text = '{"found": true, "notes": "一轮即够", "refs": ["chunk:1"]}'
        elif VERIFIER_MARK in system:
            text = '{"checks": []}'
        elif ANSWERER_MARK in system:
            text = answer_json(
                "他说过这个位置是钻石底",
                quote=QUOTE,
                ref=f"chunk:{self.origin.pk}",
            )
        else:
            text = "他说过这个位置是钻石底"
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=20, output_tokens=10, cost_micros=100),
            model="fake-model",
        )


@pytest.fixture
def index_bar(db):
    from datetime import date
    from decimal import Decimal

    return IndexBar.objects.create(
        date=date(2026, 1, 5),
        open=Decimal("3300.00"),
        high=Decimal("3350.00"),
        low=Decimal("3280.00"),
        close=Decimal("3310.00"),
    )


def _completed_run() -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    run = Run.objects.create(
        user=user, question="他最近对市场怎么看", thread_id=uuid.uuid4().hex
    )
    graph.run_question(
        run,
        chat=LoopChat(),
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=tools.build_registry(),
    )
    run.refresh_from_db()
    return run


@pytest.mark.django_db(transaction=True)
def test_a_run_projects_a_layered_trace(index_bar):
    run = _completed_run()
    spans = tracing.plan_spans(run)
    by_key = {span.key: span for span in spans}

    root = next(span for span in spans if span.parent is None)
    assert root.name.startswith("invoke_agent")
    assert root.attributes[f"{NAMESPACE}.run_id"] == run.pk

    stage_keys = [key for key, span in by_key.items() if key.startswith("stage:")]
    assert {"router", "specialist", "answerer", "gate", "verifier"} <= {
        key.split(":")[1] for key in stage_keys
    }
    for key in stage_keys:
        assert by_key[key].parent == root.key
        assert by_key[key].finished_at > by_key[key].started_at

    tool_spans = [span for span in spans if span.name.startswith("execute_tool")]
    assert [span.name for span in tool_spans] == [f"execute_tool {tools.TOOL_SEARCH}"]
    specialist = by_key[next(k for k in by_key if k.startswith("stage:specialist:"))]
    assert tool_spans[0].parent == specialist.key
    assert specialist.started_at <= tool_spans[0].started_at < tool_spans[0].finished_at

    calls = [
        span for span in spans if span.attributes.get(f"{NAMESPACE}.event_kind") == "model_call"
    ]
    assert len(calls) >= 4, "检索两次、作答一次、校验一次，每次调用都要有自己的 span"
    for span in calls:
        assert span.attributes["gen_ai.usage.input_tokens"] == 20
        assert span.attributes[f"{NAMESPACE}.event_seq"] >= 0
        assert span.finished_at >= span.started_at


@pytest.mark.django_db(transaction=True)
def test_standard_semantic_fields_are_not_occupied_by_business_data(index_bar):
    run = _completed_run()
    for span in tracing.plan_spans(run):
        for key in span.attributes:
            if key.startswith(f"{NAMESPACE}."):
                continue
            assert key.split(".")[0] in {"gen_ai", "error"}, f"业务字段占了标准名：{key}"

    root = next(span for span in tracing.plan_spans(run) if span.parent is None)
    assert root.attributes[f"{NAMESPACE}.semconv_version"] == "genai-0.1.0"


@pytest.mark.django_db(transaction=True)
def test_no_corpus_text_leaves_the_process_by_default(index_bar):
    run = _completed_run()
    spans = tracing.plan_spans(run)

    leaked = [
        f"{span.name}:{key}"
        for span in spans
        for key, value in span.attributes.items()
        if isinstance(value, str) and (MARKER in value or QUOTE in value)
    ]
    assert leaked == [], "NO_CONTENT 之下语料原文不能进 span"

    tool_span = next(span for span in spans if span.name.startswith("execute_tool"))
    citation = next(span for span in spans if span.name.startswith("chat citation"))
    assert tool_span.attributes[f"{NAMESPACE}.args"] == observability.OMITTED
    assert citation.attributes[f"{NAMESPACE}.verbatim"] == observability.OMITTED

    root = next(span for span in spans if span.parent is None)
    assert "市场怎么看" not in root.name


@pytest.mark.django_db(transaction=True)
def test_enabled_capture_still_honours_the_redaction_list(index_bar, settings):
    settings.TRACING = {
        **settings.TRACING,
        "capture_mode": "SPAN_ONLY",
        "redact_keys": ("tool", "args"),
    }
    run = _completed_run()
    spans = tracing.plan_spans(run)

    tool_span = next(span for span in spans if span.name.startswith("execute_tool"))
    assert tool_span.attributes[f"{NAMESPACE}.args"] == observability.REDACTED
    assert tool_span.attributes["gen_ai.tool.name"] == observability.REDACTED
    # 没被点名的内容字段在开启采集后原样出现
    citation = next(span for span in spans if span.name.startswith("chat citation"))
    assert citation.attributes[f"{NAMESPACE}.verbatim"] == QUOTE


@pytest.mark.django_db(transaction=True)
def test_capture_switch_state_is_answerable_from_the_run_record(index_bar, settings):
    settings.TRACING = {**settings.TRACING, "enabled": False, "capture_mode": "SPAN_ONLY"}
    run = _completed_run()

    recorded = run.fingerprint["extra"]["tracing"]
    assert recorded["enabled"] is False
    assert recorded["capture_mode"] == "SPAN_ONLY"
    assert recorded["redact_keys"] == sorted(settings.TRACING["redact_keys"])
    assert recorded["endpoint_configured"] is bool(settings.TRACING["otlp_endpoint"])


@pytest.mark.django_db(transaction=True)
def test_export_target_lives_in_configuration_only(index_bar):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    run = _completed_run()
    exporter = InMemorySpanExporter()

    summary = tracing.export_run(run, exporter=exporter)

    assert summary["exported"] == summary["spans"] > 0
    finished = exporter.get_finished_spans()
    assert len(finished) == summary["spans"]
    names = {span.name for span in finished}
    assert any(name.startswith("invoke_agent") for name in names)
    assert any(name.startswith("execute_tool") for name in names)
    # 导出的属性与投影一致：门控在投影阶段就已完成，换后端不会把正文带出去
    tool_span = next(span for span in finished if span.name.startswith("execute_tool"))
    assert tool_span.attributes[f"{NAMESPACE}.args"] == observability.OMITTED


@pytest.mark.django_db(transaction=True)
def test_disabled_export_reports_why_nothing_was_shipped(index_bar, settings):
    settings.TRACING = {**settings.TRACING, "enabled": False, "otlp_endpoint": ""}
    run = _completed_run()

    summary = tracing.export_run(run)

    assert summary["exported"] == 0
    assert summary["spans"] > 0
    assert summary["reason"] == "追踪导出未开启"


@pytest.mark.django_db(transaction=True)
def test_judgment_events_do_not_leak_source_text_by_default():
    """成帧与核对事件的正文沿用既有内容键名：NO_CONTENT 下一律占位。

    判断链路往 payload 里写了原话（quote / claim）—— 漏掉任何一个键，
    它就成了绕过采集门控的新出口。非正文的口径事实（裁定、窗口）照常导出。
    """
    payload = {
        "quote": MARKER * 50,
        "claim": MARKER * 50,
        "verdict": "fulfilled",
        "windows": [30, 90, 365],
    }
    for kind in ("claim_frame", "check", "revision"):
        attrs = observability.event_attributes(
            kind,
            payload,
            run_id=1,
            seq=3,
            stage="adjudicate",
            conversation_id="c",
            capture_mode=observability.CaptureMode.NO_CONTENT,
        )
        assert MARKER not in json.dumps(attrs, ensure_ascii=False)
        # 占位保留键名：看得出「这里本来有内容」
        assert attrs[f"{NAMESPACE}.quote"] == observability.OMITTED
        assert attrs[f"{NAMESPACE}.claim"] == observability.OMITTED
        assert attrs[f"{NAMESPACE}.verdict"] == "fulfilled"
        # 单点判定事件按既有约定归为 chat 操作，与 citation / refusal 同类
        assert attrs["gen_ai.operation.name"] == observability.OPERATION_CHAT
