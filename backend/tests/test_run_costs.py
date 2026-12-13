"""每运行成本归集与区间聚合（task 6.6）。

成本必须从事件日志算，不能从进程内的账本对象算：续跑是跨进程的，第二个执行者
手里那份账本看不见第一次尝试花掉的钱。另外「无法计价」与「免费」是两件事，
宁可记成未知，也不报一个偏小的数。
"""

import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, llm, observability
from tests.agent_fakes import (
    ANSWERER_MARK,
    SPECIALIST_MARK,
    VERIFIER_MARK,
    answer_json,
    source,
)

pytestmark = pytest.mark.db

ANSWER = "他说过这个位置是钻石底"
GARBAGE = "我给他编一段回答吧，引用什么的我就不写了"


def _user() -> object:
    return get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")


def _run(user) -> Run:
    return Run.objects.create(
        user=user,
        question="李大霄说过3300点是底部吗",
        thread_id=uuid.uuid4().hex,
    )


class ScriptedChat:
    """作答者第一次交不出合契约的输出，第二次才给出引用。"""

    def __init__(self, *, unpriced: bool = False, bad_answer: bool = False):
        self.origin = source()
        self.unpriced = unpriced
        self.bad_answer = bad_answer
        self.answer_turns = 0

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            text = '{"checks": []}'
        elif ANSWERER_MARK in system:
            self.answer_turns += 1
            if self.bad_answer and self.answer_turns == 1:
                text = GARBAGE
            else:
                text = answer_json(
                    ANSWER, quote=self.origin.text, ref=f"chunk:{self.origin.pk}"
                )
        elif SPECIALIST_MARK in system:
            text = '{"found": true, "notes": "一轮即够", "refs": ["chunk:1"]}'
        else:
            text = ANSWER
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(
                input_tokens=20,
                output_tokens=10,
                cost_micros=None if self.unpriced else 100,
            ),
            model="fake-model",
        )


def _ask(user, chat: ScriptedChat) -> Run:
    run = _run(user)
    graph.run_question(
        run, chat=chat, adjudicate=lambda _q: "retrieval", checkpointer=MemorySaver()
    )
    run.refresh_from_db()
    return run


@pytest.mark.django_db
def test_extra_calls_from_self_correction_are_charged_to_the_run():
    clean = _ask(_user(), ScriptedChat())
    retried = _ask(_user(), ScriptedChat(bad_answer=True))

    assert clean.token_in > 0
    assert retried.token_in > clean.token_in
    assert retried.cost_micros > clean.cost_micros
    # 多出来的那次作答调用：每次固定 input 20，自纠不能白跑
    assert retried.token_in - clean.token_in == 20

    # 归集来源确实是阶段事件里的成本块，不是另算一套
    costs = [
        event.payload["cost"]
        for event in RunEvent.objects.filter(
            run=retried, kind=RunEvent.Kind.STAGE_END
        ).order_by("seq")
        if "cost" in event.payload
    ]
    assert sum(c["token_in"] for c in costs) == retried.token_in
    # 每次调用固定 input 20：自纠多出来的那次必须出现在归集调用数里
    assert sum(c["calls"] for c in costs) == retried.token_in // 20


@pytest.mark.django_db
def test_unpriceable_calls_make_the_total_unknown_not_understated():
    run = _ask(_user(), ScriptedChat(unpriced=True))

    assert run.token_in > 0
    assert run.cost_micros is None


@pytest.mark.django_db
def test_a_refused_run_still_carries_what_it_spent():
    """拒答不是没花钱：模型调用已经发生，成本必须留在运行上。"""
    chat = ScriptedChat()
    # 引用指向一个不存在的定位符：闸门只能判「无法定位」，整条结论因此不发布
    chat.origin = type("Ghost", (), {"pk": 999999, "text": "这句根本不在语料里"})()
    run = _ask(_user(), chat)

    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.CITATIONS_DROPPED
    assert run.token_in > 0
    assert run.cost_micros > 0


@pytest.mark.django_db
def test_a_repeated_stage_is_counted_once_not_summed():
    """修订让作答阶段经过多次：账本按角色累计，最后一条 stage_end 已是总额。

    直接把两条相加会把首轮的调用重复计一遍 —— 修订多发的那次请求在第二条里
    已经算过了。
    """
    run = _run(_user())
    first = {
        "token_in": 20, "token_out": 10, "cost_micros": 100, "calls": 1,
        "unknown_cost_calls": 0, "cost_is_partial": False,
        "by_purpose": {"answer": {"calls": 1, "token_in": 20, "token_out": 10, "cost_micros": 100}},
    }
    second = {
        "token_in": 40, "token_out": 20, "cost_micros": 200, "calls": 2,
        "unknown_cost_calls": 0, "cost_is_partial": False,
        "by_purpose": {"answer": {"calls": 2, "token_in": 40, "token_out": 20, "cost_micros": 200}},
    }
    verifier = {
        "token_in": 5, "token_out": 2, "cost_micros": 10, "calls": 1,
        "unknown_cost_calls": 0, "cost_is_partial": False,
        "by_purpose": {"verify": {"calls": 1, "token_in": 5, "token_out": 2, "cost_micros": 10}},
    }
    RunEvent.append(run, RunEvent.Stage.ANSWERER, RunEvent.Kind.STAGE_END,
                    {"stage": "answerer", "attempt": 1, "cost": first})
    RunEvent.append(run, RunEvent.Stage.ANSWERER, RunEvent.Kind.STAGE_END,
                    {"stage": "answerer", "attempt": 2, "cost": second})
    RunEvent.append(run, RunEvent.Stage.VERIFIER, RunEvent.Kind.STAGE_END,
                    {"stage": "verifier", "cost": verifier})

    totals = observability.collect_run_costs(run)
    # answerer 取最后一次（40），verifier 照常并入（5）：合计 45 而不是 20+40+5
    assert totals["token_in"] == 45
    assert totals["token_out"] == 22
    assert totals["cost_micros"] == 210
    assert totals["calls"] == 3


@pytest.mark.django_db
def test_interval_and_owner_totals_equal_the_sum_of_runs_in_range():
    owner = _user()
    other = _user()
    mine = [ _ask(owner, ScriptedChat()) for _ in range(3)]
    theirs = _ask(other, ScriptedChat())

    # 把其中一条挪到区间之外：聚合必须只算落在区间内的那些
    oldest = mine[0]
    Run.objects.filter(pk=oldest.pk).update(created_at=timezone.now() - timedelta(days=30))
    boundary = timezone.now() - timedelta(days=7)

    window = observability.run_costs(user=owner, since=boundary)
    assert window["runs"] == 2
    assert window["cost_micros"] == sum(run.cost_micros for run in mine[1:])
    assert window["token_in"] == sum(run.token_in for run in mine[1:])

    everything = observability.run_costs(user=owner)
    assert everything["runs"] == 3
    assert everything["cost_micros"] == sum(run.cost_micros for run in mine)

    alone = observability.run_costs(user=other)
    assert alone["cost_micros"] == theirs.cost_micros
    assert alone["runs"] == 1

    until = timezone.now() - timedelta(days=7)
    before = observability.run_costs(user=owner, until=until)
    assert before["runs"] == 1
    assert before["cost_micros"] == oldest.cost_micros
