"""DATABASE_URL 解析。

托管 Postgres 交付的是一整串 DSN，密码里的特殊字符在拆分时最容易出错——
这类错误的表现是「密码不对」，而不是「解析不对」，所以必须用测试把拆分歧义钉死。
"""

import pytest
from django.core.exceptions import ImproperlyConfigured

from config.settings.base import _database_from_url


def test_basic_form():
    cfg = _database_from_url("postgresql://u1:secret@db.example.com:5432/mydb")
    assert cfg["ENGINE"] == "django.db.backends.postgresql"
    assert cfg["NAME"] == "mydb"
    assert cfg["USER"] == "u1"
    assert cfg["PASSWORD"] == "secret"
    assert cfg["HOST"] == "db.example.com"
    assert cfg["PORT"] == "5432"
    # unify-django-app 7.2：connect_timeout 是健康检查「有限时间返回」的前提，
    # 默认注入（URL 查询参数可覆盖）
    assert cfg["OPTIONS"] == {"connect_timeout": "3"}


def test_legacy_postgres_scheme_accepted():
    assert _database_from_url("postgres://u:p@h/d")["NAME"] == "d"


def test_percent_encoded_password_is_decoded():
    """`p%40ss%3A1` 还原成 `p@ss:1`：不还原就会拿字面量去认证，报「密码错误」。"""
    cfg = _database_from_url("postgresql://u:p%40ss%3A1@h:5432/d")
    assert cfg["PASSWORD"] == "p@ss:1"


def test_percent_encoded_user_is_decoded():
    assert _database_from_url("postgresql://a%40b:pw@h/d")["USER"] == "a@b"


def test_unencoded_at_in_password_splits_at_last_at():
    """密码里直接写了 @：必须按最后一个 @ 切分主机，否则主机名会被吃掉一截。"""
    cfg = _database_from_url("postgresql://u:pa@ss@h.example:5432/d")
    assert cfg["USER"] == "u"
    assert cfg["PASSWORD"] == "pa@ss"
    assert cfg["HOST"] == "h.example"
    assert cfg["PORT"] == "5432"


def test_query_params_passed_through_as_driver_options():
    """sslmode 这类只能由服务端语义决定，原样交给驱动而不是在这里猜测。"""
    cfg = _database_from_url("postgresql://u:p@h:5432/d?sslmode=require&application_name=x")
    assert cfg["OPTIONS"] == {
        "sslmode": "require",
        "application_name": "x",
        "connect_timeout": "3",
    }
    assert cfg["NAME"] == "d"


def test_url_connect_timeout_overrides_default():
    """URL 里显式写了 connect_timeout 时以 URL 为准（setdefault 语义）。"""
    cfg = _database_from_url("postgresql://u:p@h:5432/d?connect_timeout=10")
    assert cfg["OPTIONS"] == {"connect_timeout": "10"}


def test_dbname_in_query_wins_over_path():
    cfg = _database_from_url("postgresql://u:p@h/d?dbname=real")
    assert cfg["NAME"] == "real"


def test_default_port_left_to_driver():
    """不写端口时留空，让驱动按服务端默认处理，而不是硬编码 5432 打错地方。"""
    assert _database_from_url("postgresql://u:p@h/d")["PORT"] == ""


def test_wrong_scheme_raises():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        _database_from_url("mysql://u:p@h/d")
    assert "mysql" in str(excinfo.value)


def test_missing_database_name_raises():
    """少了库名最容易被误当成密码错误，必须在解析阶段就点名。"""
    with pytest.raises(ImproperlyConfigured) as excinfo:
        _database_from_url("postgresql://u:p@h:5432")
    assert "数据库名" in str(excinfo.value)


def test_missing_password_is_allowed():
    """本机 trust/peer 认证下 DSN 可以不带密码，不该报错。"""
    assert _database_from_url("postgresql://u@h/d")["PASSWORD"] == ""


def test_no_credentials_still_yields_host():
    cfg = _database_from_url("postgresql://h:5432/d")
    assert cfg["HOST"] == "h"
    assert cfg["USER"] == ""
