"""用户反馈（specs/agent-evaluation「用户反馈」）。

追加保存、以最新一条为准呈现、事件日志不变、他人运行不可提交。
"""

import uuid

import pytest
from django.test import Client

from apps.agent.models import Run, RunEvent, RunFeedback
from tests.test_answer_page_db import _client, _user

pytestmark = [pytest.mark.db]


def _own_run(user=None) -> Run:
    user = user or _user()
    return Run.objects.create(
        user=user, question="q", thread_id=uuid.uuid4().hex, status=Run.Status.ANSWERED,
        answer="他说过这个位置附近是底部。",
    )


def _feedback(client, run, verdict="useful", note=""):
    return client.post(
        f"/runs/{run.pk}/feedback/", {"verdict": verdict, "note": note}, follow=True
    )


@pytest.mark.django_db
def test_feedback_is_saved_and_shown_as_latest():
    run = _own_run()
    client = _client(run.user)
    _feedback(client, run, "useful", "引用清楚")
    _feedback(client, run, "issue", "没有给出核对结果")

    feedback = RunFeedback.objects.filter(run=run).order_by("-created_at")
    assert feedback.count() == 2  # 追加保存，不覆盖
    page = _client(run.user).get(f"/runs/{run.pk}/")
    content = page.content.decode()
    assert "有问题" in content  # 以最新一条为准
    assert "没有给出核对结果" in content
    assert "共 2 条" in content  # 历史保留可查


@pytest.mark.django_db
def test_feedback_does_not_touch_events_or_answer():
    run = _own_run()
    RunEvent.append(run, "verifier", RunEvent.Kind.FINAL, {"outcome": "answered"})
    events_before = list(RunEvent.objects.filter(run=run).values_list("seq", "kind"))

    _feedback(_client(run.user), run, "issue", "说错了")

    run.refresh_from_db()
    assert run.answer == "他说过这个位置附近是底部。"
    assert list(RunEvent.objects.filter(run=run).values_list("seq", "kind")) == events_before


@pytest.mark.django_db
def test_feedback_requires_ownership():
    run = _own_run()
    stranger = Client(); stranger.force_login(_user())
    response = stranger.post(f"/runs/{run.pk}/feedback/", {"verdict": "useful"})
    assert response.status_code == 404  # 与运行详情同一边界：未找到而非禁止
    assert RunFeedback.objects.count() == 0


@pytest.mark.django_db
def test_feedback_requires_login_and_valid_verdict():
    run = _own_run()
    assert Client().post(f"/runs/{run.pk}/feedback/", {"verdict": "useful"}).status_code == 302

    response = _feedback(_client(run.user), run, "excellent")
    assert RunFeedback.objects.count() == 0  # 非法类型被拒

    # GET 不允许：反馈只走 POST
    client = _client(run.user)
    assert client.get(f"/runs/{run.pk}/feedback/").status_code == 405
