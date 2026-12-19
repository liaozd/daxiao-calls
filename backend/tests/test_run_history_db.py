"""历史入口（specs/execution-visualization「历史入口」）。

「我的提问」只列当前用户的提问运行：评测与演示记录不混进用户的历史，
别人的运行照旧以未找到处理。
"""

import uuid

import pytest
from django.test import Client

from apps.agent.models import Run
from tests.test_answer_page_db import _client, _user

pytestmark = [pytest.mark.db]


def _run(user, *, origin="ask", question="他最近对市场怎么看", status="answered"):
    return Run.objects.create(
        user=user,
        question=question,
        origin=origin,
        status=status,
        thread_id=uuid.uuid4().hex,
    )


@pytest.mark.django_db
def test_history_lists_only_the_user_ask_runs():
    mine = _user()
    ask_one = _run(mine, question="他说过3300点吗")
    _run(mine, origin=Run.Origin.DEMO, question="演示运行")
    _run(mine, origin=Run.Origin.EVAL, question="评测运行")
    other = _run(_user(), question="别人的提问")

    page = _client(mine).get("/runs/")
    content = page.content.decode()

    assert page.status_code == 200
    assert "他说过3300点吗" in content
    assert "演示运行" not in content
    assert "评测运行" not in content
    assert "别人的提问" not in content
    assert f'href="/runs/{other.pk}/"' not in content
    assert f"/runs/{ask_one.pk}/" in content


@pytest.mark.django_db
def test_history_shows_status_and_refusal_kind():
    mine = _user()
    _run(mine, status="refused", question="明天会涨吗")
    content = _client(mine).get("/runs/").content.decode()
    assert "已拒答" in content


@pytest.mark.django_db
def test_history_requires_login():
    assert Client().get("/runs/").status_code == 302


@pytest.mark.django_db
def test_run_page_links_back_to_history():
    mine = _user()
    run = _run(mine)
    content = _client(mine).get(f"/runs/{run.pk}/").content.decode()
    assert "我的提问" in content
    assert 'href="/runs/"' in content
