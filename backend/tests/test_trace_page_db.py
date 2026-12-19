"""轨迹页与节点详情（specs/execution-visualization）。

用真实图跑出的运行渲染页面：流水线、时间线、决策卡片在片段端点与运行页上
都可见；``until`` 截断呈现进行中状态；越界序号与他人的运行一律未找到。

全部 transaction=True：检索工具在自己的线程与连接里读语料，看不见外层
测试事务里未提交的行（与 test_tracing.py 同一约束）。
"""

import uuid

import pytest
from django.test import Client
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, tools
from tests.test_answer_page_db import _client, _user
from tests.test_run_fingerprint_db import PlainChat

pytestmark = [pytest.mark.db, pytest.mark.django_db(transaction=True)]


def _answered_run(user=None) -> Run:
    user = user or _user()
    run = Run.objects.create(
        user=user, question="李大霄说过3300点是底部吗", thread_id=uuid.uuid4().hex
    )
    graph.run_question(
        run,
        chat=PlainChat(),
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=tools.build_registry(),
    )
    run.refresh_from_db()
    return run


def test_trace_fragment_renders_pipeline_timeline_and_cards():
    run = _answered_run()
    page = _client(run.user).get(f"/runs/{run.pk}/trace/")

    assert page.status_code == 200
    content = page.content.decode()
    assert "执行过程" in content
    # 聚合视图：六阶段全在，状态可辨
    for label in (">路由<", ">检索<", ">核对<", ">作答<", ">准入<", ">校验<"):
        assert label in content
    assert "完成" in content
    # 决策卡片：路由卡带「确定性规则」
    assert "路由" in content and "确定性规则" in content
    # 时间线：引用判定与最终结论都在
    assert "引用判定" in content and "最终结论" in content
    # 开销表：合计行在
    assert "合计" in content


def test_run_page_embeds_the_trace():
    run = _answered_run()
    page = _client(run.user).get(f"/runs/{run.pk}/")
    content = page.content.decode()
    assert "执行过程" in content
    assert 'id="trace"' in content


def test_running_run_shows_active_and_pending_stages():
    """开着没关的阶段显示运行中，其后未开始的是排队中（实时观看的核心形态）。"""
    user = _user()
    run = Run.objects.create(
        user=user, question="q", thread_id=uuid.uuid4().hex, status=Run.Status.RUNNING
    )
    RunEvent.append(run, "router", RunEvent.Kind.STAGE_START, {"stage": "router", "attempt": 1})

    page = _client(run.user).get(f"/runs/{run.pk}/trace/")
    content = page.content.decode()
    assert "运行中" in content
    assert "排队中" in content


def test_until_cuts_the_timeline_and_marks_rest_skipped():
    """until 截断：截点之后的阶段显示未执行，其后的事件不出现。"""
    run = _answered_run()
    start = (
        RunEvent.objects.filter(run=run, stage="answerer", kind="stage_start")
        .order_by("seq")
        .first()
    )
    page = _client(run.user).get(f"/runs/{run.pk}/trace/?until={start.seq}")
    content = page.content.decode()
    assert "未执行" in content
    assert "引用判定" not in content


def test_until_out_of_range_is_404():
    run = _answered_run()
    last = RunEvent.objects.filter(run=run).order_by("-seq").first()
    client = _client(run.user)
    assert client.get(f"/runs/{run.pk}/trace/?until={last.seq + 1}").status_code == 404
    assert client.get(f"/runs/{run.pk}/trace/?until=-1").status_code == 404
    assert client.get(f"/runs/{run.pk}/trace/?until=abc").status_code == 404


def test_step_detail_shows_messages_output_and_usage():
    run = _answered_run()
    call = RunEvent.objects.filter(run=run, kind="model_call").order_by("seq").first()
    page = _client(run.user).get(f"/runs/{run.pk}/steps/{call.seq}/")

    assert page.status_code == 200
    content = page.content.decode()
    # 输入层带实际发送的消息（系统提示的片段）
    assert "你是" in content
    # 处理层带原始输出；输出层带 token 与模型
    assert "处理（模型原始输出）" in content
    # PlainChat 的模型标识：输出层带模型与 token 用量
    assert "token" in content and "configured-model" in content


def test_tool_call_step_pairs_its_result():
    run = _answered_run()
    call = RunEvent.objects.filter(run=run, stage="specialist", kind="tool_call").first()
    if call is None:
        pytest.skip("该运行没有工具调用")
    page = _client(run.user).get(f"/runs/{run.pk}/steps/{call.seq}/")
    content = page.content.decode()
    assert "输入（参数）" in content


def test_step_without_record_says_so_instead_of_erroring():
    """早于留痕功能的运行：model_call 事件在、记录不在 —— 说明情况而非报错。"""

    user = _user()
    run = Run.objects.create(user=user, question="q", thread_id=uuid.uuid4().hex)
    RunEvent.append(run, "answerer", RunEvent.Kind.MODEL_CALL, {"purpose": "answer"})

    page = _client(user).get(f"/runs/{run.pk}/steps/0/")
    assert page.status_code == 200
    assert "早于调用留痕" in page.content.decode()


def test_other_users_trace_and_steps_are_not_found():
    run = _answered_run()
    stranger = _user()
    client = _client(stranger)
    assert client.get(f"/runs/{run.pk}/trace/").status_code == 404
    assert client.get(f"/runs/{run.pk}/steps/0/").status_code == 404


def test_anonymous_is_sent_to_login():
    run = _answered_run()
    client = Client()
    assert client.get(f"/runs/{run.pk}/trace/").status_code == 302
    assert client.get(f"/runs/{run.pk}/steps/0/").status_code == 302


@pytest.mark.django_db(transaction=True)
def test_running_run_page_has_refresh_fallback_and_script():
    """无脚本降级（specs/execution-visualization「降级不丢信息」）：运行中的页面
    带定时刷新兜底标签与 trace.js；终态页面没有刷新标签。"""
    user = _user()
    run = Run.objects.create(
        user=user, question="q", thread_id=uuid.uuid4().hex, status=Run.Status.RUNNING
    )
    RunEvent.append(run, "router", RunEvent.Kind.STAGE_START, {"stage": "router", "attempt": 1})

    content = _client(user).get(f"/runs/{run.pk}/").content.decode()
    assert 'id="trace-refresh"' in content
    assert "/static/js/trace.js" in content

    Run.objects.filter(pk=run.pk).update(status=Run.Status.ANSWERED)
    finished = _client(user).get(f"/runs/{run.pk}/").content.decode()
    assert 'id="trace-refresh"' not in finished
    assert "/static/js/trace.js" in finished
