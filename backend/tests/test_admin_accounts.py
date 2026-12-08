"""账号由 admin 创建，运行必须归属到人（task 1.4）。"""

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse

from apps.agent.models import Run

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
def test_run_cannot_exist_without_owner():
    """归属是必填：不给 user 就写不进去，而不是先落一行再补。"""
    with pytest.raises(IntegrityError), transaction.atomic():
        Run.objects.create(question="3300点是底部吗", thread_id=uuid.uuid4().hex)

    assert Run.objects.count() == 0


@pytest.mark.django_db
def test_admin_cannot_hand_create_a_run(client):
    """运行由提问产生；admin 只读，否则「无归属的运行」会变成一个 500 页面。"""
    root = get_user_model().objects.create_superuser(
        username="root", email="root@example.com", password="root-pass-123"
    )
    client.force_login(root)

    assert client.get(reverse("admin:agent_run_add")).status_code == 403
