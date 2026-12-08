"""每角色预算（task 4.5）。

预算在 harness 层强制：超限的角色以现有证据结束并留下超限事件，不静默继续；
每次请求按整段提示词记账，因此工具结果的重发也计入输入预算。
"""

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import context, graph, llm, tools
from tests.agent_fakes import ANSWERER_MARK, VERIFIER_MARK, answer_json, source

pytestmark = pytest.mark.db

SPECIALIST_MARK = "你是检索专员"


def _run(question: str = "他最近对市场怎么看") -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


def _hits_registry() -> dict:
    registry = tools.build_registry()

    def hits(args, ctx):
        return tools.ToolResult(
            "底部" * 50,
            {
                "hits": [
                    {
                        "ref": "chunk:1",
                        "chunk_id": 1,
                        "preview": "底部",
                        "chars": 100,
                        "locator": {},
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

    registry[tools.TOOL_SEARCH] = tools.ToolSpec(
        name=tools.TOOL_SEARCH, description="测试检索", parameters={}, handler=hits
    )
    return registry


class EndlessToolChat:
    """检索角色每次都要工具：用来把请求预算耗尽。"""

    def __init__(self):
        self.specialist_calls: list = []
        self.origin = source()

    def __call__(self, messages, **kwargs):
        if SPECIALIST_MARK in messages[0]["content"]:
            # 记快照：messages 之后还会被追加工具结果，存引用会拿到最终状态
            self.specialist_calls.append(list(messages))
            return llm.ChatResult(
                text="",
                tool_calls=[
                    llm.ToolCall(
                        call_id=f"call-{len(self.specialist_calls)}",
                        name=tools.TOOL_SEARCH,
                        arguments='{"query": "底部"}',
                    )
                ],
                usage=llm.Usage(input_tokens=20, output_tokens=4, cost_micros=3),
                model="fake-model",
            )
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            text = '{"checks": []}'
        elif ANSWERER_MARK in system:
            text = answer_json(
                "他当时说的是三千三百点",
                quote=self.origin.text,
                ref=f"chunk:{self.origin.pk}",
            )
        else:
            text = "他当时说的是三千三百点"
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=30, output_tokens=9, cost_micros=5),
            model="fake-model",
        )


def _limit(settings, role: str, *, max_requests: int, max_input_tokens: int) -> None:
    settings.HARNESS = {
        **settings.HARNESS,
        role: {"max_requests": max_requests, "max_input_tokens": max_input_tokens},
    }


def _specialist_end(run: Run) -> dict:
    return RunEvent.objects.get(
        run=run, stage="specialist", kind=RunEvent.Kind.STAGE_END
    ).payload


@pytest.mark.django_db
def test_specialist_stops_at_request_limit_and_keeps_existing_evidence(settings):
    _limit(settings, "specialist", max_requests=1, max_input_tokens=100_000)
    run = _run()
    chat = EndlessToolChat()

    state = graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_hits_registry(),
    )

    # 只发了一次请求就停：不是「继续到没完没了」
    assert len(chat.specialist_calls) == 1
    exceeded = RunEvent.objects.get(run=run, kind=RunEvent.Kind.BUDGET_EXCEEDED)
    assert exceeded.stage == "specialist"
    assert exceeded.payload["kind"] == "requests"
    assert exceeded.payload["budget"]["requests_used"] == 1

    # 以现有证据结束，后续阶段照常作答
    assert state["hits"]
    assert _specialist_end(run)["budget_exceeded"]
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert run.answer


@pytest.mark.django_db
def test_input_budget_counts_the_whole_prompt_on_every_request(settings):
    _limit(settings, "specialist", max_requests=5, max_input_tokens=100_000)
    run = _run()
    chat = EndlessToolChat()

    graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_hits_registry(),
    )

    # 工具结果在下一轮整段重发：记账必须是每次请求的整段提示词之和，
    # 只数新增量等于把「重发的已读内容」从预算里漏掉
    expected = sum(
        context.estimate_tokens(json.dumps(messages, ensure_ascii=False))
        for messages in chat.specialist_calls
    )
    budget = _specialist_end(run)["budget"]
    assert len(chat.specialist_calls) >= 2
    assert budget["input_tokens_used"] == expected
    assert budget["requests_used"] == len(chat.specialist_calls)


@pytest.mark.django_db
def test_input_token_limit_ends_the_role_before_the_next_request(settings):
    _limit(settings, "specialist", max_requests=10, max_input_tokens=1)
    run = _run()
    chat = EndlessToolChat()

    state = graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_hits_registry(),
    )

    assert chat.specialist_calls == []
    exceeded = RunEvent.objects.get(run=run, kind=RunEvent.Kind.BUDGET_EXCEEDED)
    assert exceeded.payload["kind"] == "input_tokens"
    # 一次请求都没发出去就没有证据；后续是否发布由准入角色（5.8）判定
    assert state["hits"] == []
    assert _specialist_end(run)["budget_exceeded"]


@pytest.mark.django_db
def test_answerer_budget_exhaustion_refuses_instead_of_publishing_an_empty_answer(settings):
    _limit(settings, "answerer", max_requests=1, max_input_tokens=1)
    run = _run("李大霄说过3300点是底部吗")

    state = graph.run_question(
        run,
        chat=EndlessToolChat(),
        adjudicate=lambda _q: "structured",
        checkpointer=MemorySaver(),
        registry=_hits_registry(),
    )

    exceeded = RunEvent.objects.get(run=run, kind=RunEvent.Kind.BUDGET_EXCEEDED)
    assert exceeded.stage == "answerer"
    assert state["answer"] == ""

    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.INSUFFICIENT
    assert run.refusal_reason
    assert run.answer == ""

    final = RunEvent.objects.filter(run=run).order_by("seq").last()
    assert final.kind == RunEvent.Kind.FINAL
    assert final.payload["outcome"] == "refused"


@pytest.mark.django_db
def test_budget_for_roles_without_configuration_is_none():
    # 准入是纯代码角色，没有模型调用，因此不设预算
    assert tools.budget_for("gate") is None
    assert tools.budget_for("specialist") is not None
