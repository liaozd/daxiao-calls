"""公开示例（specs/execution-visualization「公开示例」「轨迹访问边界」）。

发布须终态且逐次显式；匿名访客可看最近一次发布的示例的完整过程、片段与
节点详情；撤回后全部失效；未发布运行对匿名不可达且不泄露存在性。
"""

import uuid
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from apps.agent.models import Run, RunEvent
from tests.test_answer_page_db import _client, _user

pytestmark = [pytest.mark.db]


def _finished_run(user=None) -> Run:
    user = user or _user()
    run = Run.objects.create(
        user=user,
        question="他对3300点是怎么看的",
        origin=Run.Origin.DEMO,
        status=Run.Status.ANSWERED,
        answer="他说过这个位置附近是底部。",
        thread_id=uuid.uuid4().hex,
    )
    RunEvent.append(run, "verifier", RunEvent.Kind.FINAL, {"outcome": "answered"})
    return run


@pytest.mark.django_db
def test_publish_and_withdraw_cycle():
    run = _finished_run()
    out = StringIO()
    call_command("showcase", str(run.pk), "--on", stdout=out)
    run.refresh_from_db()
    assert run.is_showcase is True
    assert "/demo/" in out.getvalue()

    call_command("showcase", str(run.pk), "--off", stdout=out)
    run.refresh_from_db()
    assert run.is_showcase is False


@pytest.mark.django_db
def test_publish_non_terminal_run_is_rejected():
    run = _finished_run()
    Run.objects.filter(pk=run.pk).update(status=Run.Status.RUNNING)

    with pytest.raises(CommandError) as excinfo:
        call_command("showcase", str(run.pk), "--on", stdout=StringIO())
    assert "终态" in str(excinfo.value)


@pytest.mark.django_db
def test_demo_page_anonymous_flow():
    """匿名可看示例页、片段与节点详情；没有示例时一律未找到。"""
    client = Client()
    assert client.get("/demo/").status_code == 404  # 没有任何示例

    run = _finished_run()
    RunEvent.append(run, "answerer", RunEvent.Kind.MODEL_CALL, {"purpose": "answer"})
    call_command("showcase", str(run.pk), "--on", stdout=StringIO())

    page = client.get("/demo/")
    assert page.status_code == 200
    content = page.content.decode()
    assert run.question in content
    # 不泄露提问者身份与维护者内部信息
    assert run.user.username not in content
    assert "LLM_" not in content and "manage.py" not in content
    # 导航出现示例入口
    assert "示例" in content

    # 匿名可取轨迹片段与节点详情（共享端点只放行示例运行）
    assert client.get(f"/runs/{run.pk}/trace/").status_code == 200
    assert client.get(f"/runs/{run.pk}/steps/0/").status_code == 200

    # 匿名看别人页面时无「我的提问」返回链接
    assert "我的提问" not in content

    # 撤回后全部失效：示例页 404；共享端点对匿名回到登录页（不可用且不泄露存在性）
    call_command("showcase", str(run.pk), "--off", stdout=StringIO())
    assert client.get("/demo/").status_code == 404
    assert client.get(f"/runs/{run.pk}/trace/").status_code == 302
    assert client.get(f"/runs/{run.pk}/steps/0/").status_code == 302


@pytest.mark.django_db
def test_non_showcase_run_unreachable_anonymously():
    """未发布的运行经示例端点与共享端点都不可达（匿名 302 回登录）。"""
    run = _finished_run()
    Run.objects.filter(pk=run.pk).update(question="这条未发布的提问不应出现在示例页")
    RunEvent.append(run, "verifier", RunEvent.Kind.FINAL, {"outcome": "answered"})
    showcase = _finished_run()
    call_command("showcase", str(showcase.pk), "--on", stdout=StringIO())

    client = Client()
    # 示例页永远只渲染最近发布的那个：非示例运行不可寻址
    page = client.get("/demo/")
    assert "不应出现在示例页" not in page.content.decode()
    assert showcase.question in page.content.decode()
    # 匿名访问未发布运行的共享端点：302 去登录，不泄露存在性
    assert client.get(f"/runs/{run.pk}/trace/").status_code == 302


@pytest.mark.django_db
def test_owner_keeps_access_without_showcase():
    run = _finished_run()
    client = _client(run.user)
    assert client.get(f"/runs/{run.pk}/trace/").status_code == 200
    event = RunEvent.objects.filter(run=run).first()
    assert client.get(f"/runs/{run.pk}/steps/{event.seq}/").status_code == 200
