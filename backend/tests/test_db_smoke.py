"""测试库隔离的冒烟：证明 DB 层跑在本机容器上，且迁移真的把两个扩展装上了。

这层默认不跑（见 pyproject 的 addopts），必须 `pytest -m db` 显式开启。
容器没起时它会失败而不是被跳过——「没跑」不能被读成「通过了」。
"""

import pytest
from django.db import connection

pytestmark = pytest.mark.db


@pytest.mark.django_db
def test_test_database_is_loopback():
    """settings 层的闸门之外再确认一次实际连接目标，避免闸门被绕过。"""
    assert connection.settings_dict["HOST"] in {"", "localhost", "127.0.0.1", "::1"}


@pytest.mark.django_db
def test_both_extensions_installed_by_migration():
    """0001 的建扩展操作是手写且只前滚的，在容器这种我们拥有实例的环境上必须真的装上。"""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT extname FROM pg_extension WHERE extname IN ('vector', 'pg_trgm')"
        )
        assert {row[0] for row in cursor.fetchall()} == {"vector", "pg_trgm"}


@pytest.mark.django_db
def test_hnsw_index_declares_cosine_opclass():
    """pgvector 0.8 起 vector 没有默认算子类，索引建得出来才算环境与远程同代。"""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'chunk_embedding_hnsw'"
        )
        row = cursor.fetchone()
    assert row is not None
    assert "vector_cosine_ops" in row[0]
