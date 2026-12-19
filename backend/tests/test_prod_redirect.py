"""生产配置下的健康检查与安全跳转（specs/single-app-deployment「健康检查」「生产配置闸门」）。

`BEHIND_REVERSE_PROXY=1` 时安全跳转开启，而健康检查是容器内探针与主机回环端口
**明文直连**应用的，带不上 X-Forwarded-Proto。健康检查若也被跳转，探针永远拿不到
200：容器被判不健康，依赖它的 worker 起不来——2026-12-13 首次真实部署即栽在这里。

这里直接加载生产配置模块来验证，不在测试里手抄一份等价配置。
"""

import importlib.util
from pathlib import Path

import pytest
from django.test import Client, override_settings

PROD_SETTINGS = Path(__file__).resolve().parents[1] / "config" / "settings" / "prod.py"


def _prod_redirect_settings(monkeypatch, *, behind_proxy: str = "1") -> dict:
    """在生产配置要求的变量下加载 config/settings/prod.py，取出与跳转有关的设置。"""
    monkeypatch.setenv("DJANGO_SECRET_KEY", "unit-test-key-not-a-secret")
    monkeypatch.setenv("DJANGO_ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv("BEHIND_REVERSE_PROXY", behind_proxy)
    spec = importlib.util.spec_from_file_location("config.settings._prod_under_test", PROD_SETTINGS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # 这些都只在位于反向代理之后才由 prod.py 显式定义；否则沿用 Django 的默认值（关闭）
    return {
        "SECURE_PROXY_SSL_HEADER": getattr(module, "SECURE_PROXY_SSL_HEADER", None),
        "SECURE_SSL_REDIRECT": getattr(module, "SECURE_SSL_REDIRECT", False),
        "SECURE_REDIRECT_EXEMPT": getattr(module, "SECURE_REDIRECT_EXEMPT", []),
        "SESSION_COOKIE_SECURE": getattr(module, "SESSION_COOKIE_SECURE", False),
    }


def test_health_check_is_not_redirected_behind_proxy(monkeypatch):
    prod = _prod_redirect_settings(monkeypatch)
    assert prod["SECURE_SSL_REDIRECT"] is True  # 前提：跳转确实开着，否则这条用例没有意义
    with override_settings(**prod):
        response = Client().get("/healthz/")
    # 单元层不连库：探测到达了视图，以「数据库不可用」的 503 收尾，而不是被跳转
    assert response.status_code == 503
    assert response.json()["status"] == "db_unavailable"


@pytest.mark.parametrize("path", ["/", "/login/", "/ask/", "/healthz", "/healthz/sub/"])
def test_everything_but_the_health_check_still_redirects_to_https(monkeypatch, path):
    prod = _prod_redirect_settings(monkeypatch)
    with override_settings(**prod):
        response = Client().get(path)
    assert response.status_code == 301
    assert response["Location"].startswith("https://")


def test_no_redirect_when_not_behind_a_proxy(monkeypatch):
    prod = _prod_redirect_settings(monkeypatch, behind_proxy="")
    assert prod["SECURE_SSL_REDIRECT"] is False
    assert prod["SECURE_PROXY_SSL_HEADER"] is None
    with override_settings(**prod):
        assert Client().get("/healthz/").status_code == 503  # 不跳转，直达视图


@pytest.mark.db
@pytest.mark.django_db
def test_health_check_returns_200_behind_proxy(monkeypatch):
    with override_settings(**_prod_redirect_settings(monkeypatch)):
        response = Client().get("/healthz/")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.db
@pytest.mark.django_db
def test_proxied_https_request_reaches_the_view_without_loop(monkeypatch):
    """经代理以 HTTPS 到达：页面正常返回，不出现重定向循环（登录表单所在的页面）。"""
    with override_settings(**_prod_redirect_settings(monkeypatch)):
        response = Client().get("/login/", HTTP_X_FORWARDED_PROTO="https")
    assert response.status_code == 200
    assert "Location" not in response
