"""工具集与三段流水线（task 4.4）。

三段各自的失败都要留痕且不挂死整轮：被许可或预算拒的调用不执行，超时的调用被终止，
超限的结果被外置。原文只按 ref 取回，不进执行状态。
"""

import time
import uuid
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent, SpilledResult
from apps.agent.services import graph, llm, tools
from apps.agent.services.budget import Budget, BudgetSpec
from apps.kb.models import IndexBar
from tests.agent_fakes import (  # noqa: F401
    ANSWERER_MARK,
    SPECIALIST_MARK,
    VERIFIER_MARK,
    answer_json,
    source,
)

pytestmark = pytest.mark.db

LONG_TEXT = "底部" * 800


def _run(question: str = "3300点是底部吗") -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


def _ctx(run: Run, role: str = "specialist") -> tools.ToolContext:
    return tools.ToolContext(run_id=run.pk, role=role, preview_chars=16)


def _spec(name: str, handler) -> tools.ToolSpec:
    return tools.ToolSpec(name=name, description="测试工具", parameters={}, handler=handler)


def _kinds(run: Run) -> list[str]:
    return [event.kind for event in RunEvent.objects.filter(run=run).order_by("seq")]


# ------------------------------------------------------------------ 段一：执行前把关


@pytest.mark.django_db
def test_role_without_permission_never_executes_the_tool():
    run = _run()
    called: list = []

    def spy(args, ctx):
        called.append(args)
        return tools.ToolResult("不该执行")

    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, spy), {"query": "底部"}, run=run, ctx=_ctx(run, role="answerer")
    )

    assert called == []
    assert outcome.denied == "permission"
    assert _kinds(run) == ["tool_call", "tool_denied"]
    denied = RunEvent.objects.get(run=run, kind=RunEvent.Kind.TOOL_DENIED)
    assert denied.payload["gate"] == "permission"
    assert denied.payload["tool"] == tools.TOOL_SEARCH


@pytest.mark.django_db
def test_exhausted_budget_denies_before_execution():
    run = _run()
    called: list = []

    def spy(args, ctx):
        called.append(args)
        return tools.ToolResult("不该执行")

    budget = Budget(BudgetSpec(max_requests=5, max_input_tokens=0, wall_clock_seconds=60))
    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, spy),
        {"query": "底部"},
        run=run,
        ctx=_ctx(run),
        budget=budget,
    )

    assert called == []
    assert outcome.denied == "budget"
    denied = RunEvent.objects.get(run=run, kind=RunEvent.Kind.TOOL_DENIED)
    assert denied.payload["gate"] == "budget"
    assert denied.payload["budget_kind"] == "input_tokens"


@pytest.mark.django_db
def test_request_budget_does_not_block_tool_calls():
    """请求次数用尽只拦下一次模型请求，不拦工具：拦了等于白丢本可拿到的证据。"""
    run = _run()
    called: list = []

    def spy(args, ctx):
        called.append(args)
        return tools.ToolResult("拿到了")

    budget = Budget(BudgetSpec(max_requests=0, max_input_tokens=10_000, wall_clock_seconds=60))
    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, spy),
        {"query": "底部"},
        run=run,
        ctx=_ctx(run),
        budget=budget,
    )

    assert called == [{"query": "底部"}]
    assert outcome.denied == ""


# ------------------------------------------------------------------ 段二：执行与超时


@pytest.mark.django_db
def test_timeout_terminates_the_call_and_the_run_can_continue():
    run = _run()

    def slow(args, ctx):
        time.sleep(5)
        return tools.ToolResult("不该到这里")

    started = time.monotonic()
    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, slow),
        {"query": "底部"},
        run=run,
        ctx=_ctx(run),
        timeout_seconds=0.05,
    )
    elapsed = time.monotonic() - started

    assert outcome.timed_out is True
    assert "超过" in outcome.observation
    assert elapsed < 3
    assert _kinds(run) == ["tool_call", "tool_timeout"]
    timeout = RunEvent.objects.get(run=run, kind=RunEvent.Kind.TOOL_TIMEOUT)
    assert timeout.payload["error_type"] == "TimeoutError"
    assert timeout.payload["timeout_seconds"] == 0.05


@pytest.mark.django_db
def test_tool_error_is_reported_back_without_killing_the_run():
    run = _run()

    def boom(args, ctx):
        raise RuntimeError("数据库炸了")

    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, boom), {"query": "底部"}, run=run, ctx=_ctx(run)
    )

    assert outcome.error == "RuntimeError"
    assert "执行失败" in outcome.observation
    assert _kinds(run) == ["tool_call", "tool_result"]


# ------------------------------------------------------------------ 段三：外置与取回


@pytest.mark.django_db
def test_long_result_is_spilled_and_read_back_by_ref():
    run = _run()
    registry = tools.build_registry()

    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, lambda args, ctx: tools.ToolResult(LONG_TEXT)),
        {"query": "底部"},
        run=run,
        ctx=_ctx(run),
        max_inline_chars=100,
        preview_chars=16,
    )

    assert outcome.spilled is True
    assert "[已外置" in outcome.observation
    assert len(outcome.observation) < len(LONG_TEXT)
    assert "spill" in _kinds(run)

    spill = SpilledResult.objects.get(run=run, ref=outcome.ref)
    assert spill.text == LONG_TEXT
    assert spill.chars == len(LONG_TEXT)

    read = registry[tools.TOOL_READ].handler({"ref": outcome.ref}, _ctx(run))
    assert read.text == LONG_TEXT


@pytest.mark.django_db
def test_spill_ref_is_scoped_to_its_run():
    owner = _run()
    other = _run()
    registry = tools.build_registry()

    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, lambda args, ctx: tools.ToolResult(LONG_TEXT)),
        {"query": "底部"},
        run=owner,
        ctx=_ctx(owner),
        max_inline_chars=100,
        preview_chars=16,
    )

    read = registry[tools.TOOL_READ].handler({"ref": outcome.ref}, _ctx(other))
    assert "不属于本次运行" in read.text


@pytest.mark.django_db
def test_short_result_stays_inline():
    run = _run()

    outcome = tools.run_tool(
        _spec(tools.TOOL_SEARCH, lambda args, ctx: tools.ToolResult("短结果")),
        {"query": "底部"},
        run=run,
        ctx=_ctx(run),
        max_inline_chars=100,
        preview_chars=16,
    )

    assert outcome.spilled is False
    assert outcome.observation == "短结果"
    assert SpilledResult.objects.filter(run=run).count() == 0
    assert "spill" not in _kinds(run)


# ------------------------------------------------------------------ 工具本身


@pytest.mark.django_db
def test_market_tool_computes_touch_in_code():
    run = _run()
    registry = tools.build_registry()

    IndexBar.objects.create(
        date=date(2026, 1, 5),
        open=Decimal("3300.00"),
        high=Decimal("3350.00"),
        low=Decimal("3280.00"),
        close=Decimal("3310.00"),
    )
    IndexBar.objects.create(
        date=date(2026, 1, 6),
        open=Decimal("3310.00"),
        high=Decimal("3320.00"),
        low=Decimal("3290.00"),
        close=Decimal("3305.00"),
    )

    touched = registry[tools.TOOL_MARKET].handler(
        {"date_from": "2026-01-01", "date_to": "2026-01-31", "level": 3300}, _ctx(run)
    )
    assert touched.data["touched"] is True
    assert touched.data["first_touch"] == "2026-01-05"
    assert touched.data["high"] == "3350.00"

    missed = registry[tools.TOOL_MARKET].handler(
        {"date_from": "2026-01-01", "date_to": "2026-01-31", "level": 3400}, _ctx(run)
    )
    assert missed.data["touched"] is False

    empty = registry[tools.TOOL_MARKET].handler(
        {"date_from": "2025-01-01", "date_to": "2025-01-31"}, _ctx(run)
    )
    assert "没有行情数据" in empty.text


@pytest.mark.django_db
def test_read_context_rejects_unknown_ref_shapes():
    run = _run()
    registry = tools.build_registry()

    assert "无法识别" in registry[tools.TOOL_READ].handler({"ref": "随便写的"}, _ctx(run)).text
    assert "不存在" in registry[tools.TOOL_READ].handler({"ref": "chunk:999999"}, _ctx(run)).text


# ------------------------------------------------------------------ 接到角色图


class LoopChat:
    """检索角色第一轮要工具，第二轮收尾；路由裁决由注入的 adjudicate 旁路。"""

    def __init__(self):
        self.specialist_calls: list = []
        self.origin = source()

    def __call__(self, messages, **kwargs):
        if "你是检索专员" in messages[0]["content"]:
            self.specialist_calls.append(messages)
            if len(self.specialist_calls) == 1:
                return llm.ChatResult(
                    text="",
                    tool_calls=[
                        llm.ToolCall(
                            call_id="call-1",
                            name=tools.TOOL_SEARCH,
                            arguments='{"query": "底部"}',
                        )
                    ],
                    usage=llm.Usage(input_tokens=20, output_tokens=4, cost_micros=3),
                    model="fake-model",
                )
        system = messages[0]["content"]
        if SPECIALIST_MARK in system:
            # 检索角色的终末输出必须合契约（4.8）
            text = '{"found": true, "notes": "一轮检索即够", "refs": ["chunk:1"]}'
        elif VERIFIER_MARK in system:
            text = '{"checks": []}'
        else:
            text = answer_json(
                "他当时说的是三千三百点",
                quote=self.origin.text,
                ref=f"chunk:{self.origin.pk}",
            )
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=30, output_tokens=9, cost_micros=5),
            model="fake-model",
        )


def _hits_registry() -> dict:
    registry = tools.build_registry()

    def hits(args, ctx):
        return tools.ToolResult(
            LONG_TEXT,
            {
                "hits": [
                    {
                        "ref": "chunk:1",
                        "chunk_id": 1,
                        "preview": "底部" * 8,
                        "chars": len(LONG_TEXT),
                        "locator": {"corpus": "daxiao", "bv": "BV1"},
                        "external_id": "BV1",
                        "title": "标题",
                        "published_at": None,
                        "score": 0.1,
                        "channels": ["keyword"],
                    }
                ],
                "vector_available": False,
                "low_relevance": 0,
            },
        )

    registry[tools.TOOL_SEARCH] = _spec(tools.TOOL_SEARCH, hits)
    return registry


@pytest.mark.django_db
def test_structured_question_does_not_start_a_tool_loop():
    """简单问题不升级：一次确定性检索就够，不为此多花一次模型调用。"""
    run = _run("李大霄说过3300点是底部吗")
    chat = LoopChat()

    graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_hits_registry(),
    )

    specialist = RunEvent.objects.get(
        run=run, stage="specialist", kind=RunEvent.Kind.STAGE_END
    ).payload
    assert specialist["tool_loop"] is False
    assert specialist["model_calls"] == 0
    assert specialist["tool_calls"] == 1
    assert chat.specialist_calls == []


@pytest.mark.django_db
def test_tool_loop_keeps_previews_in_state_and_full_text_in_storage():
    run = _run("他最近对市场怎么看")
    chat = LoopChat()

    state = graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_hits_registry(),
    )

    specialist = RunEvent.objects.get(
        run=run, stage="specialist", kind=RunEvent.Kind.STAGE_END
    ).payload
    assert specialist["tool_loop"] is True
    assert specialist["tool_calls"] == 1
    assert specialist["model_calls"] == 2

    kinds = _kinds(run)
    assert "tool_call" in kinds and "tool_result" in kinds and "spill" in kinds

    # 状态里只有预览与 ref，全文在 SpilledResult 里
    hit = state["hits"][0]
    assert "text" not in hit
    assert hit["ref"] == "chunk:1"
    assert len(hit["preview"]) < len(LONG_TEXT)
    assert SpilledResult.objects.filter(run=run).count() == 1
