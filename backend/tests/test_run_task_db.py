"""运行封装为队列任务（task 4.11，单队列）。

任务本身没有新逻辑，它要保证的是三件事：投递即跑至终态、重复投递不会重跑、以及
这条队列是我们自己的那条。第三件事在公用 Redis 实例上尤其要紧 —— 默认队列名
`celery` 上的任务会被任何连上来的 worker 抢走，反之我们的 worker 也会替别人干活。

用例一律经 `delay()` 走 Celery 的消息通路（测试配置是 eager + propagate，等价于
worker 立刻领了这条消息并如实回报结果），而不是直接调函数：绕过 broker 层就验不到
序列化与路由。
"""

import uuid

import pytest
from django.contrib.auth import get_user_model

from apps.agent import tasks
from apps.agent.models import Run, RunEvent
from apps.agent.services import graph
from tests.test_run_fingerprint_db import PlainChat

pytestmark = pytest.mark.db


@pytest.fixture
def llm_model(settings):
    """模型标识来自 LLM 配置：运行要可归因，队列里的运行也一样。"""
    settings.LLM = {**settings.LLM, "model": "configured-model"}
    return settings.LLM["model"]


@pytest.fixture
def fake_llm(monkeypatch, llm_model):
    """把模型出口换成替身。

    任务在调用时才取 ``llm.chat``（而不是靠编排层的 import 期默认参数），所以这里
    换得动 —— 换不动就说明「模型出口」其实是在收集期钉死的，那才是更该测的事。
    """
    from apps.agent.services import llm

    holder: dict = {}

    def chat(messages, **kwargs):
        if "inner" not in holder:
            holder["inner"] = PlainChat()
        return holder["inner"](messages, **kwargs)

    monkeypatch.setattr(llm, "chat", chat)
    return holder


def _run(status=Run.Status.PENDING) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(
        user=user, question="李大霄说过3300点是底部吗", status=status, thread_id=uuid.uuid4().hex
    )


def _consume(run_id: int):
    """投一条消息并取回结果。崩溃路径由用例自己决定是否捕获。"""
    return tasks.run_question_task.delay(run_id).get()


def test_the_project_queue_is_the_only_destination():
    """任务名与路由前缀必须对得上：对不上就悄悄落回公用实例的默认队列。"""
    from config.celery import app

    assert tasks.run_question_task.name == tasks.TASK_NAME == "agent.run-question"
    queue = app.amqp.router.route({}, {"task": tasks.TASK_NAME, "id": "1"})["queue"]
    assert queue.name == "daxiao_calls"
    assert queue.routing_key == "daxiao_calls"


@pytest.mark.django_db(transaction=True)
def test_a_submitted_question_is_consumed_to_a_terminal_state(fake_llm):
    run = _run()

    payload = _consume(run.pk)

    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert payload["status"] == Run.Status.ANSWERED
    assert payload["run_id"] == run.pk

    events = list(RunEvent.objects.filter(run=run).order_by("seq"))
    assert [e.seq for e in events] == list(range(len(events))), "队列里的日志序号照样连续"
    assert [e.kind for e in events][-1] == RunEvent.Kind.FINAL
    assert {e.stage for e in events} >= {"router", "specialist", "answerer"}
    assert run.token_in > 0, "队列里的运行同样要结清成本"
    assert run.fingerprint["model"]["model"], "运行必须可归因，与它跑在哪个进程里无关"


@pytest.mark.django_db(transaction=True)
def test_redelivery_does_not_run_the_question_again(fake_llm):
    """at-least-once：同一条消息进来两遍时，第二遍必须只是看一眼就退出。"""
    run = _run()
    _consume(run.pk)
    run.refresh_from_db()
    first_seqs = list(RunEvent.objects.filter(run=run).values_list("seq", flat=True))
    first_cost = run.cost_micros

    again = _consume(run.pk)

    assert again["skipped"] == f"not_claimable:{Run.Status.ANSWERED}"
    run.refresh_from_db()
    assert list(RunEvent.objects.filter(run=run).values_list("seq", flat=True)) == first_seqs
    assert run.cost_micros == first_cost, "重投不能把已花掉的钱再花一遍"


@pytest.mark.django_db(transaction=True)
def test_a_run_still_in_progress_is_not_stolen_by_a_second_consumer():
    run = _run(status=Run.Status.RUNNING)

    result = _consume(run.pk)

    assert result["skipped"] == f"not_claimable:{Run.Status.RUNNING}"
    assert not RunEvent.objects.filter(run=run).exists()


@pytest.mark.django_db(transaction=True)
def test_missing_run_is_reported_not_raised():
    """运行行都不存在时给出原因，而不是在 worker 里炸出一条与事实无关的堆栈。"""
    assert _consume(999999)["skipped"] == "run_missing"


@pytest.mark.django_db(transaction=True)
def test_an_interrupted_run_goes_through_the_resume_path(monkeypatch):
    """中断待续跑的运行不能从头再跑一遍：阶段级续跑是 4.9 的既有契约。"""
    called: list[str] = []
    run = _run(status=Run.Status.INTERRUPTED)

    def fake_first(target, **kwargs):
        called.append("run_question")

    def fake_resume(target, **kwargs):
        called.append("resume")
        assert target.pk == run.pk

    monkeypatch.setattr(graph, "resume_question", fake_resume)
    monkeypatch.setattr(graph, "run_question", fake_first)

    _consume(run.pk)

    assert called == ["resume"]
    run.refresh_from_db()
    assert run.status == Run.Status.RUNNING, "认领后由编排层收尾；桩不收尾就留在执行中"


@pytest.mark.django_db(transaction=True)
def test_a_crash_inside_the_graph_stays_visible_to_the_worker(monkeypatch, llm_model):
    """Celery 的失败记录与运行的失败状态必须是同一件事，不能只在界面上留一句「失败了」。"""

    def chat(messages, **kwargs):
        raise RuntimeError("网关 502")

    from apps.agent.services import llm

    monkeypatch.setattr(llm, "chat", chat)
    run = _run()

    with pytest.raises(RuntimeError, match="网关 502"):
        _consume(run.pk)

    run.refresh_from_db()
    assert run.status == Run.Status.FAILED
    assert "网关 502" in run.error
    assert RunEvent.objects.filter(run=run, kind=RunEvent.Kind.FINAL).exists()


@pytest.mark.django_db(transaction=True)
def test_a_failed_run_is_not_claimable_for_an_automated_retry():
    """失败的运行要人显式处置：重投同一条消息不该把它捞回来重跑。"""
    run = _run(status=Run.Status.FAILED)

    result = _consume(run.pk)

    assert result["skipped"] == f"not_claimable:{Run.Status.FAILED}"
