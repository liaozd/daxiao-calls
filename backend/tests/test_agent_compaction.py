"""上下文压缩（task 4.7）。

溢出是控制流的一个分支，不是整轮失败的理由：压一次再试同一步。
压缩只改「下一次请求用的投影」，原始事件日志必须原样留着 —— 否则回放与审计
就失去了事实来源。
"""

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent, SpilledResult
from apps.agent.services import graph, llm, tools
from tests.agent_fakes import ANSWERER_MARK, VERIFIER_MARK, answer_json, source

pytestmark = pytest.mark.db

SPECIALIST_MARK = "你是检索专员"
CONDENSER_MARK = "压缩一段过长的执行历史"
SUMMARY = "已检索两次，取回 chunk:7 与 chunk:8；未做行情核对。"
LONG_TEXT = "[1] ref=chunk:7 bv=BV1aaaa 2026-01-05 channels=keyword\n" + "底部" * 900
OPEN_QUESTION = "他最近对市场怎么看"


def _compact_harness(settings, **overrides) -> None:
    harness = {
        **settings.HARNESS,
        # 窗口压到极小：让 pressure 在第一轮之后就触发
        "context_window_tokens": 200,
        "compact_buffer_tokens": 50,
        "compact_keep_recent": 1,
        **overrides,
    }
    settings.HARNESS = harness


def _run() -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=OPEN_QUESTION, thread_id=uuid.uuid4().hex)


def _registry() -> dict:
    def hits(args, ctx):
        return tools.ToolResult(
            LONG_TEXT,
            {
                "hits": [
                    {
                        "ref": "chunk:7",
                        "chunk_id": 7,
                        "preview": "底部" * 8,
                        "chars": len(LONG_TEXT),
                        "locator": {"corpus": "lidaxiao", "bv": "BV1aaaa"},
                        "external_id": "BV1aaaa",
                        "title": "标题",
                        "published_at": "2026-01-05",
                        "score": 0.2,
                        "channels": ["keyword"],
                    }
                ],
                "vector_available": False,
                "low_relevance": 0,
            },
        )

    registry = tools.build_registry()
    registry[tools.TOOL_SEARCH] = tools.ToolSpec(
        name=tools.TOOL_SEARCH, description="测试检索", parameters={}, handler=hits
    )
    return registry


def _tool_call(round_index: int) -> llm.ChatResult:
    return llm.ChatResult(
        text="",
        tool_calls=[
            llm.ToolCall(
                call_id=f"call-{round_index}",
                name=tools.TOOL_SEARCH,
                arguments=f'{{"query": "底部{round_index}"}}',
            )
        ],
        usage=llm.Usage(input_tokens=20, output_tokens=4, cost_micros=3),
        model="fake-model",
    )


class LoopChat:
    """检索专员跑两轮工具后收工；压缩角色按标记识别。"""

    def __init__(self, *, condenser_fails: bool = False):
        self.specialist_calls: list = []
        self.condenser_calls: list = []
        self.condenser_fails = condenser_fails
        self.origin = source()

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if CONDENSER_MARK in system:
            self.condenser_calls.append(list(messages))
            if self.condenser_fails:
                raise RuntimeError("压缩角色不可用")
            return llm.ChatResult(
                text=json.dumps({"summary": SUMMARY}, ensure_ascii=False),
                usage=llm.Usage(input_tokens=50, output_tokens=20, cost_micros=9),
                model="fake-model",
            )
        if SPECIALIST_MARK in system:
            self.specialist_calls.append(list(messages))
            if len(self.specialist_calls) <= 2:
                return _tool_call(len(self.specialist_calls))
            # 终末输出合契约（4.8）：否则格式自纠会额外造出请求，掩盖压缩本身的行为
            return llm.ChatResult(
                text='{"found": true, "notes": "两轮检索即够", "refs": ["chunk:7"]}',
                usage=llm.Usage(input_tokens=30, output_tokens=9, cost_micros=5),
                model="fake-model",
            )
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            text = '{"checks": []}'
        elif ANSWERER_MARK in system:
            text = answer_json(
                "他反复说三千三百点是钻石底",
                quote=self.origin.text,
                ref=f"chunk:{self.origin.pk}",
            )
        else:
            text = "他反复说三千三百点是钻石底"
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=30, output_tokens=9, cost_micros=5),
            model="fake-model",
        )


class OverflowChat(LoopChat):
    """服务端在第二轮把请求弹回来：窗口不够。"""

    def __call__(self, messages, **kwargs):
        if SPECIALIST_MARK in messages[0]["content"] and len(self.specialist_calls) == 2:
            self.specialist_calls.append(list(messages))
            raise RuntimeError(
                "Error code: 400 - This model's maximum context length is 8192 tokens"
            )
        return super().__call__(messages, **kwargs)


def _events(run: Run, kind: str) -> list[RunEvent]:
    return list(RunEvent.objects.filter(run=run, kind=kind).order_by("seq"))


@pytest.mark.django_db
def test_pressure_compacts_history_before_the_next_request(settings):
    _compact_harness(settings)
    run = _run()
    chat = LoopChat()

    graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_registry(),
    )

    condensations = _events(run, RunEvent.Kind.CONDENSATION)
    assert condensations, "逼近窗口就必须压缩，而不是等服务端报错"
    assert all(event.stage == "condenser" for event in condensations)
    first = condensations[0].payload
    assert first["trigger"] == "pressure"
    assert first["tokens_after"] < first["tokens_before"]
    assert first["summarized_count"] >= 1

    # 压缩真的进了下一次请求：摘要在，较早的原文复述不在
    later = chat.specialist_calls[2]
    dumped = json.dumps(later, ensure_ascii=False)
    assert SUMMARY in dumped
    assert "底部" * 900 not in dumped
    assert chat.condenser_calls, "摘要由压缩角色产出"


@pytest.mark.django_db
def test_server_overflow_compacts_and_retries_the_step_not_the_run(settings):
    # 窗口给足，让 pressure 不触发：这条用例要验的是「服务端已经弹回来了」这条路
    _compact_harness(settings, context_window_tokens=200_000, compact_buffer_tokens=0)
    run = _run()
    chat = OverflowChat()

    graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_registry(),
    )

    retries = _events(run, RunEvent.Kind.OVERFLOW_RETRY)
    assert len(retries) == 1
    assert retries[0].payload["error_type"] == "RuntimeError"
    assert retries[0].payload["tokens_after"] < retries[0].payload["tokens_before"]
    overflow = _events(run, RunEvent.Kind.CONDENSATION)[0]
    assert overflow.payload["trigger"] == "context_overflow"

    # 重试的是这一步，不是整轮：运行照常走到终态
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert run.answer
    specialist = _events(run, RunEvent.Kind.STAGE_END)[1].payload
    assert specialist["model_calls"] == 4  # 含被弹回的那一次
    assert specialist["compactions"] >= 1


@pytest.mark.django_db
def test_compaction_leaves_the_original_event_log_intact(settings):
    _compact_harness(settings)
    run = _run()

    graph.run_question(
        run,
        chat=LoopChat(),
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_registry(),
    )

    events = list(RunEvent.objects.filter(run=run).order_by("seq"))
    assert [event.seq for event in events] == list(range(len(events)))

    # 被压缩「省略」的历史仍在日志里：压缩改的是投影，不是事实来源
    results = _events(run, RunEvent.Kind.TOOL_RESULT)
    assert len(results) == 2
    for event in results:
        assert event.payload["chars"] == len(LONG_TEXT)
        assert event.payload["spilled"] is True
    assert results[0].seq < _events(run, RunEvent.Kind.CONDENSATION)[0].seq
    assert SpilledResult.objects.filter(run=run).count() == 2


@pytest.mark.django_db
def test_unavailable_condenser_falls_back_to_a_deterministic_digest(settings):
    """压缩角色不可用时仍要压得下来，且定位符不能丢。"""
    _compact_harness(settings)
    run = _run()
    chat = LoopChat(condenser_fails=True)

    graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_registry(),
    )

    assert _events(run, RunEvent.Kind.CONDENSATION)
    dumped = json.dumps(chat.specialist_calls[2], ensure_ascii=False)
    assert "（确定性压缩）" in dumped
    assert "chunk:7" in dumped
    assert "底部" * 900 not in dumped

    specialist = _events(run, RunEvent.Kind.STAGE_END)[1].payload
    assert specialist["cost"]["by_purpose"]["condense_failed"]["calls"] >= 1
