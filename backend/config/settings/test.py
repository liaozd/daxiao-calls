import os

# base 对 Redis 是严格的（缺配置即 raise），但本模块下面就把渠道层与 broker
# 换成了进程内替身，因此这里先给一个占位地址让导入通过。
# 这个占位值不会被真正连接——只用于满足 base 的非空校验。
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from .base import *

DEBUG = False

SECRET_KEY = "tests-only-key"
ALLOWED_HOSTS = ["testserver"]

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
