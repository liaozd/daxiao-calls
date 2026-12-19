"""kb 初始迁移里两处无法自动生成、且失败模式很隐蔽的约定。

写这两条断言不是为了覆盖率，而是它们各自对应一次真实损失：
扩展创建操作会被 makemigrations 静默丢弃（本轮实际发生了），
HNSW 缺算子类则会让 migrate 一路跑到最后的建索引步骤才失败。
"""

import importlib
from types import SimpleNamespace

from django.db import migrations
from pgvector.django import HnswIndex

from apps.kb import models as kb_models

# 迁移模块名以数字开头，只能动态导入
initial = importlib.import_module("apps.kb.migrations.0001_initial")


def _operations(migration_module) -> list:
    return migration_module.Migration.operations


class _Recorder:
    """假 schema editor：记录迁移真正发出的 SQL，而不是猜它大概会发什么。

    RunPython 会先读 schema_editor.connection.alias 走迁移路由，所以这个属性必须有。
    """

    def __init__(self):
        self.sql = []
        self.connection = SimpleNamespace(alias="default")

    def execute(self, sql, params=None):
        self.sql.append(sql)


def _extension_ops():
    return [op for op in _operations(initial) if isinstance(op, migrations.RunPython)]


def test_initial_migration_ensures_both_extensions():
    """makemigrations 不知道扩展的存在：重新生成初始迁移时这两步会消失。

    直接调用回调本身，不借道 database_forwards——后者要装配完整的迁移运行时，
    而这里要验的只是「发了什么 SQL」。
    """
    sql = []
    for op in _extension_ops():
        rec = _Recorder()
        op.code(None, rec)
        sql.extend(rec.sql)
    joined = " ".join(sql)
    assert "pg_trgm" in joined
    assert "vector" in joined
    # 幂等：扩展可能已由镜像装好，硬 CREATE 会让 migrate 直接失败
    assert all("IF NOT EXISTS" in statement for statement in sql)


def test_extension_creation_is_forward_only():
    """扩展是实例级能力，本应用无权 DROP：反向必须是空操作。

    用 Django 自带的 TrigramExtension/VectorExtension 会在反向迁移时报
    `must be owner of extension vector`，并把整轮反向连带回滚。
    """
    ops = _extension_ops()
    assert ops, "初始迁移里没有扩展创建步骤"
    for op in ops:
        assert op.reverse_code is migrations.RunPython.noop


def test_extensions_precede_index_creation():
    """顺序错了 migrate 直接失败：pg_trgm 未装时 gin_trgm_ops 无法解析。"""
    kinds = [type(op).__name__ for op in _operations(initial)]
    first_extension = kinds.index("RunPython")
    first_create = next(i for i, kind in enumerate(kinds) if kind == "CreateModel")
    assert first_extension < first_create


def test_hnsw_index_declares_opclass():
    """pgvector 0.8 起 vector 类型没有默认算子类：不指名就建不出索引。"""
    hnsw = next(
        op.index
        for op in _operations(initial)
        if isinstance(op, migrations.AddIndex) and isinstance(op.index, HnswIndex)
    )
    assert list(hnsw.opclasses) == [kb_models.VECTOR_OPCLASS]


def test_model_and_migration_are_in_sync():
    """漏一次 makemigrations 会让部署环境的 schema 与代码不一致，且本地看不出来。

    用 MigrationLoader(None) 直连迁移文件而不是调 `makemigrations` 命令：后者会连库
    校验历史记录一致性，而这个不变量本身与数据库无关——依赖连库会让它在
    「没有库」和「库不可建」两种环境下给出不同的假结果。
    """
    from django.apps import apps as django_apps
    from django.db.migrations.autodetector import MigrationAutodetector
    from django.db.migrations.loader import MigrationLoader
    from django.db.migrations.questioner import NonInteractiveMigrationQuestioner
    from django.db.migrations.state import ProjectState

    loader = MigrationLoader(None, ignore_no_migrations=True)
    autodetector = MigrationAutodetector(
        loader.project_state(),
        ProjectState.from_apps(django_apps),
        NonInteractiveMigrationQuestioner(specified_apps=set(), dry_run=True),
    )
    changes = autodetector.changes(graph=loader.graph, trim_to_apps={"kb", "agent"})
    assert changes == {}, f"存在未生成的迁移变更：{sorted(changes)}"


def test_operator_matches_opclass_family():
    """比较运算符与算子类必须同源：不一致不会报错，只会静默放弃走索引。"""
    assert kb_models.VECTOR_DISTANCE == "cosine"
    assert kb_models.VECTOR_OPERATOR == "<=>"
    assert "cosine" in kb_models.VECTOR_OPCLASS


def test_hnsw_is_only_available_on_new_enough_pgvector():
    """doctor 靠这条门槛提示改用 IVFFlat，而不是让 migrate 莫名失败。"""
    from apps.kb.management.commands.doctor import PGVECTOR_MIN, _version_tuple

    assert _version_tuple("0.8.6") >= PGVECTOR_MIN
    assert _version_tuple("0.4.4") < PGVECTOR_MIN
