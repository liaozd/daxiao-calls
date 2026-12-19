"""账号由 admin 创建；运行归属到账号，或是没有账号的匿名提问（specs/anonymous-asking）。"""

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.agent.models import AnonymousAsk, Run
from apps.agent.services import anonymous_asking

pytestmark = pytest.mark.db


@pytest.mark.django_db
def test_user_created_in_admin_can_log_in(client):
    root = get_user_model().objects.create_superuser(
        username="root", email="root@example.com", password="root-pass-123"
    )
    client.force_login(root)

    response = client.post(
        reverse("admin:auth_user_add"),
        {
            "username": "analyst",
            "password1": "analyst-pass-456",
            "password2": "analyst-pass-456",
        },
    )

    assert response.status_code == 302, getattr(response, "context", None)
    created = get_user_model().objects.get(username="analyst")
    assert created.check_password("analyst-pass-456")
    # 建号流程的终点是「这个人自己能登录」，不是「admin 里多了一行」
    assert client.login(username="analyst", password="analyst-pass-456") is True


@pytest.mark.django_db
def test_a_run_belongs_to_an_account_or_is_an_anonymous_ask():
    """归属二选一：带账号，或没有账号而以来源记录为标记。

    「user 为空当且仅当有来源记录」不再由数据库的非空约束保证，而由唯一的创建
    入口保证：匿名提交总是一起建立运行与来源记录。
    """
    account_run = Run.objects.create(
        user=get_user_model().objects.create_user(username="analyst"),
        question="3300点是底部吗",
        thread_id=uuid.uuid4().hex,
    )
    assert account_run.user is not None
    assert not AnonymousAsk.objects.exists()

    anonymous = anonymous_asking.reserve("他怎么看3000点", Run.Mode.GROUNDED, source={})
    assert anonymous.user is None
    assert AnonymousAsk.objects.get().run_id == anonymous.pk


@pytest.mark.django_db
def test_admin_cannot_hand_create_a_run(client):
    """运行由提问产生；admin 只读，否则「无归属的运行」会变成一个 500 页面。"""
    root = get_user_model().objects.create_superuser(
        username="root", email="root@example.com", password="root-pass-123"
    )
    client.force_login(root)

    assert client.get(reverse("admin:agent_run_add")).status_code == 403
