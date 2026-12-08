import os

# base 对 Redis 是严格的（缺配置即 raise），但本模块下面就把渠道层与 broker
# 换成了进程内替身，因此这里先给一个占位地址让导入通过。
# 这个占位值不会被真正连接——只用于满足 base 的非空校验。
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from django.core.exceptions import ImproperlyConfigured

from .base import *
from .base import _database_from_url

DEBUG = False

SECRET_KEY = "tests-only-key"
ALLOWED_HOSTS = ["testserver"]

# 测试库 MUST 显式指定：base 的 DATABASES 来自 `.env` 的 DATABASE_URL，那是维护者的
# 远程实例，而 pytest-django 会 `CREATE DATABASE test_<NAME>`。此前撞到的
# `rolcreatedb=false` 只是恰好挡住了这条路——角色一旦有建库权限，测试就会在共享
# 实例上建库、跑迁移、删库。默认落到 compose.yaml 起的本机容器。
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgres://postgres@127.0.0.1:55432/daxiao_test"
)
DATABASES = {"default": _database_from_url(TEST_DATABASE_URL)}

# 闸门：测试 MUST NOT 连非本机库。空 HOST 走 Unix socket，同样是本机。
_LOOPBACK_HOSTS = {"", "localhost", "127.0.0.1", "::1"}
_test_host = DATABASES["default"].get("HOST", "")
if _test_host not in _LOOPBACK_HOSTS:
    raise ImproperlyConfigured(
        f"测试库主机必须是本机环回地址，实得 {_test_host!r}。"
        "pytest 会在目标实例上 CREATE DATABASE，绝不允许指向共享的远程实例。"
    )

# 测试替身：通道层与任务执行都在进程内，不要求本机有 Redis。
# Postgres 仍是真实依赖 —— jsonb / pgvector / pg_trgm 的行为无法在别处验证。
CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
}

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"

CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
