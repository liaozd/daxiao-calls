"""意图路由接线（task 4.3）。

路由是省钱的关卡，所以这里验的是「谁被问了、谁没被问」：带视频编号的问题不许
消耗裁决调用，裁决失败或超时要回退并留痕，未收录的问题不许进检索。
"""

import time
import uuid

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, llm
from tests.agent_fakes import (  # noqa: F401
    ANSWERER_MARK,
    VERIFIER_MARK,
    answer_json,
    source,
)

pytestmark = pytest.mark.db

ROUTER_MARK = "你是路由器"
SPECIALIST_MARK = "你是检索专员"
# 检索角色的终末输出受契约约束（4.8）：不合规会触发一次格式错误而不是被采纳
RETRIEVAL_REPORT = (
    '{"found": true, "notes": "两轮检索都指向三千三百点", "refs": ["chunk:7"]}'
)


def _run(question: str) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


class FakeChat:
    """按角色给不同回复；router 提示词命中时返回裁决 JSON。"""

    def __init__(self, *, route: str = "retrieval", fail: bool = False, hang: float = 0.0):
        self.route = route
        self.fail = fail
        self.hang = hang
        self.calls: list = []
        self.origin = source()

    def __call__(self, messages, **kwargs):
        self.calls.append(messages)
        system = messages[0]["content"]
        is_router = ROUTER_MARK in system
        if self.hang and is_router:
            time.sleep(self.hang)
        if self.fail and is_router:
            raise RuntimeError("模型网关不可用")
        if is_router:
            text = f'{{"route": "{self.route}", "reason": "需要回到原话语境"}}'
        elif SPECIALIST_MARK in system:
            text = RETRIEVAL_REPORT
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
            usage=llm.Usage(input_tokens=13, output_tokens=5, cost_micros=7),
            model="fake-model",
        )

    @property
    def router_calls(self) -> int:
        return sum(1 for messages in self.calls if ROUTER_MARK in messages[0]["content"])


def _stage_end(run: Run, stage: str) -> dict:
    return RunEvent.objects.get(run=run, stage=stage, kind=RunEvent.Kind.STAGE_END).payload


def _stages(run: Run) -> list[str]:
    return [
        event.stage
        for event in RunEvent.objects.filter(run=run, kind=RunEvent.Kind.STAGE_START).order_by(
            "seq"
        )
    ]


@pytest.mark.django_db
def test_bv_question_never_asks_the_model_to_adjudicate():
    run = _run("BV1xx411c7mD 这个视频里他怎么说的")
    chat = FakeChat()

    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert chat.router_calls == 0
    payload = _stage_end(run, "router")
    assert payload["gate"] == "bv"
    assert payload["asked_model"] is False
    assert payload["deterministic"] is True
    assert payload["cost"]["calls"] == 0
    assert payload["bv"] == ["BV1xx411c7mD"]


@pytest.mark.django_db
def test_rules_insufficient_question_is_adjudicated_by_the_model():
    run = _run("他最近对市场怎么看")
    chat = FakeChat(route="retrieval")

    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert chat.router_calls == 1
    payload = _stage_end(run, "router")
    assert payload["gate"] == "model"
    assert payload["asked_model"] is True
    assert payload["deterministic"] is False
    assert payload["degraded"] is False
    # 裁决也花钱，用量必须留在事件里，否则第 6 组的成本归集会漏掉这一笔
    assert payload["cost"]["calls"] == 1
    assert payload["cost"]["token_in"] == 13
    assert payload["cost"]["by_purpose"]["route"]["calls"] == 1

    run.refresh_from_db()
    assert run.route == Run.Route.RETRIEVAL


@pytest.mark.django_db
def test_adjudicator_failure_falls_back_and_records_degradation():
    run = _run("他最近对市场怎么看")
    chat = FakeChat(fail=True)

    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    payload = _stage_end(run, "router")
    assert payload["gate"] == "adjudicator_failed"
    assert payload["degraded"] is True
    assert payload["asked_model"] is True
    # 失败的调用无法计价：记一笔 unknown，而不是当作没花过钱
    assert payload["cost"]["unknown_cost_calls"] == 1
    assert payload["cost"]["cost_is_partial"] is True

    # 回退后整轮照常跑完，而不是以异常收场
    assert state["route"] == Run.Route.RETRIEVAL.value
    assert _stages(run) == ["router", "specialist", "answerer", "gate", "verifier"]
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert run.route_degraded is True


@pytest.mark.django_db
def test_adjudicator_timeout_falls_back_and_records_degradation(settings):
    # 整体替换而不是就地改键：settings 夹具恢复的是对象的引用，
    # 就地改嵌套字典会把 0.05 秒墙钟泄漏给本进程后续所有测试
    settings.HARNESS = {**settings.HARNESS, "stage_wall_clock_seconds": 0.05}
    run = _run("他最近对市场怎么看")
    chat = FakeChat(hang=5)

    started = time.monotonic()
    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())
    elapsed = time.monotonic() - started

    payload = _stage_end(run, "router")
    assert payload["gate"] == "adjudicator_failed"
    assert payload["degraded"] is True
    assert payload["cost"]["by_purpose"]["route_timeout"]["calls"] == 1
    assert state["route"] == Run.Route.RETRIEVAL.value
    # 超时是「不等了」，不是「等完了」：5 秒的挂起不能把这次运行拖住
    assert elapsed < 3


@pytest.mark.django_db
def test_off_domain_question_is_refused_without_retrieval():
    run = _run("今天天气怎么样")
    chat = FakeChat()

    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert chat.router_calls == 0
    assert _stages(run) == ["router"]
    assert state["refusal_kind"] == "not_covered"

    kinds = [
        (event.stage, event.kind)
        for event in RunEvent.objects.filter(run=run).order_by("seq")
    ]
    assert ("router", "refusal") in kinds
    assert kinds[-1] == ("router", "final")

    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.NOT_COVERED
    assert run.refusal_reason
    assert run.answer == ""
    assert run.finished_at is not None


@pytest.mark.django_db
def test_platform_forecast_question_is_refused_as_out_of_scope():
    run = _run("你觉得现在该买吗")

    graph.run_question(run, chat=FakeChat(), checkpointer=MemorySaver())

    assert _stages(run) == ["router"]
    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.OUT_OF_SCOPE


@pytest.mark.django_db
def test_model_adjudicated_none_route_refuses_without_retrieval():
    run = _run("他最近对市场怎么看")
    chat = FakeChat(route="none")

    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert chat.router_calls == 1
    assert _stages(run) == ["router"]
    assert state["refusal_kind"] == "not_covered"
