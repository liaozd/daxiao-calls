"""中断后恢复（task 4.9）。

续跑的单位是阶段：已完成的阶段连模型调用都不重放，中断在执行中的阶段整体重做。
用真实 PostgresSaver 而不是内存替身 —— 这条用例要验的正是「换一个执行者」，
检查点必须活在进程之外。
"""

import uuid

import pytest
from django.contrib.auth import get_user_model

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, llm
from tests.agent_fakes import (
    ANSWERER_MARK,
    VERIFIER_MARK,
    answer_json,
    source,
)

pytestmark = pytest.mark.db

QUESTION = "李大霄说过3300点是底部吗"
ANSWER = "他当时明确说三千三百点是底部"


def _reply(messages, model: str, origin) -> llm.ChatResult:
    system = messages[0]["content"]
    if VERIFIER_MARK in system:
        text = '{"checks": []}'
    elif ANSWERER_MARK in system:
        text = answer_json(ANSWER, quote=origin.text, ref=f"chunk:{origin.pk}")
    else:
        text = ANSWER
    return llm.ChatResult(
        text=text, usage=llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42), model=model
    )


class AnswererCrash:
    """路由与检索都正常，作答时进程被杀掉。"""

    def __init__(self):
        self.calls: list = []
        self.origin = source()

    def __call__(self, messages, **kwargs):
        self.calls.append(messages)
        if ANSWERER_MARK in messages[0]["content"]:
            raise RuntimeError("worker killed")
        return _reply(messages, "fake-model", self.origin)


class WorkingChat:
    def __init__(self):
        self.origin = source()

    def __call__(self, messages, **kwargs):
        return _reply(messages, "resumed-model", self.origin)


def _run() -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=QUESTION, thread_id=uuid.uuid4().hex)


def _stage_starts(run: Run) -> list[str]:
    return [
        event.stage
        for event in RunEvent.objects.filter(run=run, kind=RunEvent.Kind.STAGE_START).order_by(
            "seq"
        )
    ]


@pytest.mark.django_db
@pytest.mark.usefixtures("close_checkpoint_pools")
def test_resume_picks_up_after_the_last_completed_stage(settings):
    settings.HARNESS = {
        **settings.HARNESS,
        "answerer": {"max_requests": 3, "max_input_tokens": 20_000},
    }
    saver = graph.make_checkpointer()
    run = _run()

    with pytest.raises(RuntimeError):
        graph.run_question(run, chat=AnswererCrash(), checkpointer=saver)
    run.refresh_from_db()
    assert run.status == Run.Status.FAILED
    assert _stage_starts(run) == ["router", "specialist", "adjudicate", "answerer"]

    # 新执行者接手同一条运行：不重跑已完成阶段，也不重放它们花掉的调用
    state = graph.resume_question(run, chat=WorkingChat(), checkpointer=saver)

    assert _stage_starts(run) == [
        "router",
        "specialist",
        "adjudicate",
        "answerer",  # 中断那次的残留标记
        "answerer",
        "gate",
        "verifier",
    ]
    assert state["answer"] == ANSWER

    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert run.model_name == "resumed-model"
    assert RunEvent.objects.filter(
        run=run, stage="router", kind=RunEvent.Kind.STAGE_END
    ).count() == 1
    assert RunEvent.objects.filter(
        run=run, stage="specialist", kind=RunEvent.Kind.STAGE_END
    ).count() == 1

    # 序号跨执行者接续：界面回放与追踪导出靠的就是这一条
    seqs = list(RunEvent.objects.filter(run=run).order_by("seq").values_list("seq", flat=True))
    assert seqs == list(range(len(seqs)))
    assert len(seqs) > 6


@pytest.mark.django_db
@pytest.mark.usefixtures("close_checkpoint_pools")
def test_resume_without_a_checkpoint_runs_from_the_beginning():
    saver = graph.make_checkpointer()
    run = _run()

    state = graph.resume_question(run, chat=WorkingChat(), checkpointer=saver)

    assert _stage_starts(run) == [
        "router",
        "specialist",
        "adjudicate",
        "answerer",
        "gate",
        "verifier",
    ]
    assert state["answer"] == ANSWER


@pytest.mark.django_db
@pytest.mark.usefixtures("close_checkpoint_pools")
def test_configuration_change_between_attempts_is_left_on_the_record(settings):
    """续跑时配置已变：开跑时的归因不能被覆盖，但差异必须看得见。"""
    saver = graph.make_checkpointer()
    run = _run()

    with pytest.raises(RuntimeError):
        graph.run_question(run, chat=AnswererCrash(), checkpointer=saver)
    run.refresh_from_db()
    before = run.fingerprint

    settings.LLM = {**settings.LLM, "model": "another-model"}
    graph.resume_question(run, chat=WorkingChat(), checkpointer=saver)

    run.refresh_from_db()
    assert run.fingerprint["model"] == before["model"]
    assert run.fingerprint["resumed_with"]["model"]["model"] == "another-model"
