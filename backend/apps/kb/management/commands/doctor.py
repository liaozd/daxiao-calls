"""环境与前置条件自检。

把「连得上吗、扩展有吗、权限够吗、凭据齐吗」在动手之前一次问清，
而不是等 migrate 跑到建向量索引那一步才失败。

    python manage.py doctor
"""

import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection

PASS, FAIL, WARN, SKIP = "PASS", "FAIL", "WARN", "SKIP"

# HNSW 索引自 pgvector 0.5.0 起提供；低于此版本必须改用 IVFFlat
PGVECTOR_MIN = (0, 5, 0)


def _version_tuple(raw: str) -> tuple[int, ...]:
    """把扩展版本号解析成可比较的元组，补足到三段。

    只取每段开头的数字：后缀（rc/dev）不参与比较。补足三段是因为元组比较下
    ``(0, 5)`` 会小于 ``(0, 5, 0)``，把恰好达标的版本误判为不满足。
    """
    parts: list[int] = []
    for chunk in str(raw).split("."):
        digits = ""
        for char in chunk:
            if not char.isdigit():
                break
            digits += char
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


class Command(BaseCommand):
    help = "检查 Postgres / 扩展 / Redis / LLM 凭据 / 语料目录 / 归属地库是否就绪"

    def add_arguments(self, parser):
        parser.add_argument(
            "--json", action="store_true", help="以 JSON 输出，便于脚本消费"
        )

    def handle(self, *args, **options):
        results: list[tuple[str, str, str]] = []

        results.append(self._check_postgres())
        if results[0][0] == PASS:
            results.append(self._check_extension("vector", required=True))
            results.append(self._check_extension("pg_trgm", required=True))
            results.append(self._check_create_extension_privilege())
        else:
            results.append((SKIP, "扩展 vector", "数据库未连通，跳过"))
            results.append((SKIP, "扩展 pg_trgm", "数据库未连通，跳过"))
            results.append((SKIP, "建扩展权限", "数据库未连通，跳过"))

        results.append(self._check_redis())
        results.append(self._check_llm())
        results.append(self._check_corpus())
        results.append(self._check_geo())
        results.append(self._check_css())
        results.append(self._check_migrations())

        if options["json"]:
            import json

            self.stdout.write(
                json.dumps(
                    [{"status": s, "item": i, "detail": d} for s, i, d in results],
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            width = max(len(item) for _, item, _ in results)
            for status, item, detail in results:
                self.stdout.write(f"[{status:4}] {item:<{width}}  {detail}")

        failures = [r for r in results if r[0] == FAIL]
        warnings = [r for r in results if r[0] == WARN]
        if not options["json"]:
            self.stdout.write("")
            self.stdout.write(
                f"合计：{len(results) - len(failures) - len(warnings)} 通过 / "
                f"{len(warnings)} 警告 / {len(failures)} 失败"
            )
        if failures:
            raise SystemExit(1)

    # ------------------------------------------------------------------ 检查项

    def _check_postgres(self):
        db = settings.DATABASES["default"]
        if not db.get("NAME"):
            return FAIL, "Postgres", "POSTGRES_DB 未设置（见 backend/.env.example）"
        try:
            with connection.cursor() as cursor:
                cursor.execute("show server_version_num")
                server_version = cursor.fetchone()[0]
            return PASS, "Postgres", f"已连通，server_version_num={server_version}"
        except Exception as exc:  # 连接失败的原因很多，逐条列出比猜更有用
            where = f"{db.get('HOST')}:{db.get('PORT')}/{db.get('NAME')}"
            return FAIL, "Postgres", f"{where} 连接失败：{exc}"

    def _check_extension(self, name: str, *, required: bool):
        label = f"扩展 {name}"
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "select extversion from pg_extension where extname = %s", [name]
                )
                installed = cursor.fetchone()
                cursor.execute(
                    "select default_version from pg_available_extensions where name = %s",
                    [name],
                )
                available = cursor.fetchone()
        except Exception as exc:
            return FAIL, label, f"查询失败：{exc}"

        if installed:
            version = installed[0]
            if name == "vector":
                got = _version_tuple(version)
                if got < PGVECTOR_MIN:
                    return (
                        FAIL,
                        label,
                        f"已装 {version}，但 HNSW 索引需要 ≥ {'.'.join(map(str, PGVECTOR_MIN))}；"
                        "升级扩展或把 Chunk 的索引改为 IvfflatIndex",
                    )
                return PASS, label, f"已安装 {version}（HNSW 可用）"
            return PASS, label, f"已安装 {version}"

        if available:
            hint = (
                f"未安装，但服务端可用（default_version={available[0]}）；"
                "migrate 会尝试 CREATE EXTENSION"
            )
            return WARN, label, hint
        if required:
            return FAIL, label, "服务端不可用：需在托管控制台启用，或改用支持该扩展的实例"
        return WARN, label, "未安装且不可用"

    def _check_create_extension_privilege(self):
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "select current_user, usesuper from pg_user where usename = current_user"
                )
                row = cursor.fetchone()
                cursor.execute(
                    "select has_database_privilege(current_user, current_database(), 'CREATE')"
                )
                can_create = cursor.fetchone()[0]
        except Exception as exc:
            return WARN, "建扩展权限", f"查询失败：{exc}"

        user, is_super = row[0], row[1]
        if is_super or can_create:
            return PASS, "建扩展权限", f"{user} 可创建扩展"
        return (
            WARN,
            "建扩展权限",
            f"{user} 无 CREATE 权限：迁移里的 CREATE EXTENSION 会失败，"
            "需先由管理员手工执行，或从迁移中移除扩展创建",
        )

    def _check_redis(self):
        url = settings.REDIS_URL
        if not url:
            return FAIL, "Redis", "REDIS_URL 未设置（Celery broker 与 channel layer 都依赖它）"
        try:
            import redis

            client = redis.Redis.from_url(url, socket_connect_timeout=3)
            pong = client.ping()
            info = client.info("server")
            return PASS, "Redis", f"已连通（{info.get('redis_version', '?')}），ping={pong}"
        except Exception as exc:
            return FAIL, "Redis", f"{url} 连接失败：{exc}"

    def _check_llm(self):
        # 与模型网关、匿名提问的入口状态读同一份判定（apps.agent.services.llm）
        from apps.agent.services import llm

        cfg = settings.LLM
        missing = llm.missing_chat_keys()
        if missing:
            return WARN, "LLM 凭据", "缺少 " + ", ".join(f"LLM_{m.upper()}" for m in missing)
        if not cfg.get("embedding_model"):
            return WARN, "LLM 凭据", "已配置对话模型，但缺 LLM_EMBEDDING_MODEL（语义检索需要）"
        return PASS, "LLM 凭据", f"模型 {cfg['model']}，嵌入 {cfg['embedding_model']}"

    def _check_corpus(self):
        root = Path(settings.TRANSCRIPTS_DIR)
        if not root.is_dir():
            return FAIL, "语料目录", f"不存在：{root}（该路径被爬虫写死，不得移动）"
        months = sorted(p.name for p in root.glob("2*.md"))
        manifest = root / "manifest.jsonl"
        detail = f"{root}，月度文件 {len(months)} 个"
        if not months:
            return FAIL, "语料目录", f"{root} 下没有月度 md 文件"
        if not manifest.exists():
            # manifest 是爬虫断点续跑的事实源，缺失说明目录被动过——但只在爬虫运行的
            # 主机上有意义。部署主机挂的是只读语料卷，爬虫不在那里跑，本就不该有它
            if not os.access(root, os.W_OK):
                return PASS, "语料目录", detail + "；只读挂载（部署主机，不检查爬虫状态文件）"
            return WARN, "语料目录", detail + "；但缺 manifest.jsonl（爬虫状态文件，不应缺失）"
        lines = sum(1 for _ in manifest.open(encoding="utf-8", errors="ignore"))
        return PASS, "语料目录", detail + f"，manifest.jsonl {lines} 行"

    def _check_geo(self):
        """归属地离线库：缺失只是让匿名提问来源记录的归属地记「未知」，不挡提问，所以是警告。"""
        path = Path(settings.IP2REGION_XDB)
        if not path.is_file():
            hint = "来源记录的归属地将记「未知」，放置方法见 docs/runbook.md「匿名提问」"
            return WARN, "归属地库", f"缺失：{path}；{hint}"
        return PASS, "归属地库", f"{path}（{path.stat().st_size // 1024 // 1024} MB）"

    def _check_migrations(self):
        """迁移状态：未应用的迁移会让健康页面跑在旧 schema 上（task 7.8）。"""
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor

        try:
            executor = MigrationExecutor(connection)
            plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
        except Exception as exc:
            return FAIL, "迁移状态", f"无法读取：{type(exc).__name__}: {exc}"
        if plan:
            names = "、".join(sorted({str(migration) for migration, _backwards in plan})[:5])
            return (
                WARN,
                "迁移状态",
                f"有 {len(plan)} 个未应用的迁移：{names}；执行 manage.py migrate",
            )
        return PASS, "迁移状态", "全部迁移已应用"

    def _check_css(self):
        built = Path(settings.BASE_DIR) / "static" / "css" / "app.css"
        source = Path(settings.BASE_DIR) / "assets" / "css" / "app.src.css"
        if not source.exists():
            return FAIL, "样式构建", f"缺少源文件 {source}"
        if not built.exists():
            return WARN, "样式构建", "产物未生成：在 backend/ 下执行 npm run css:build"
        if built.stat().st_mtime < source.stat().st_mtime:
            return WARN, "样式构建", "产物比源文件旧，需重新执行 npm run css:build"
        return PASS, "样式构建", f"{built} 已是最新"
