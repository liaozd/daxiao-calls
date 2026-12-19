"""环境无关的基础配置。

约定：本模块不设 DEBUG，也不为任何外部服务提供可用的默认连接值。
需要连库/连 Redis 的配置一律来自环境变量，缺失即在使用时报错，
避免「静默回退到某个默认目标」。
"""

import os
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
REPO_ROOT = BASE_DIR.parent

# `.env` 在 settings 被导入的那一刻加载，而不是由入口脚本负责。
# 放在 bootstrap 里意味着只有走 manage.py / asgi / celery 的进程才拿到配置，
# 而 pytest-django 会在任何 conftest 执行之前就导入 settings——那时环境变量还是空的，
# 需要数据库的测试于是报「DATABASES is improperly configured」，
# 与真实原因（没加载 .env）毫无关系。任何入口都应看到同一份配置，所以收敛到这里。
for _env_file in (REPO_ROOT / ".env", BASE_DIR / ".env"):
    if _env_file.exists():
        # 后加载的 backend/.env 覆盖仓库根同名键，与既有约定一致
        load_dotenv(_env_file, override=True)

def env(name, default=None):
    value = os.environ.get(name)
    return default if value is None or value == "" else value


def env_int(name, default):
    return int(env(name, default))


def env_bool(name, default=False):
    raw = env(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _repo_path(name: str, default: Path) -> Path:
    """相对路径一律按仓库根解析。

    `.env` 里写 `TRANSCRIPTS_DIR=data/transcripts` 是很自然的用法，但直接 resolve()
    会按当前工作目录展开：从仓库根跑通、从 backend/ 跑就找不到，而同一个 `.env`
    本应在这两种位置下等价。
    """
    raw = env(name)
    path = Path(raw) if raw else default
    return path if path.is_absolute() else (REPO_ROOT / path).resolve()


TRANSCRIPTS_DIR = _repo_path("TRANSCRIPTS_DIR", REPO_ROOT / "data" / "transcripts")
INDEX_JSON = _repo_path("INDEX_JSON", REPO_ROOT / "data" / "index.json")
# 金标标注集（gold 抽样与 eval 评测的数据源；全量重抽的门槛在这里）
GOLD_DIR = _repo_path("GOLD_DIR", REPO_ROOT / "data" / "gold")
# 归属地离线库（匿名提问的来源记录解析省市与运营商）：ip2region 的 IPv4 数据文件，
# 约 11 MB，不入库——本机放在被 gitignore 的 backend/.tools/，部署主机放在仓库目录的
# ip2region/、由编排只读挂载。来源与校验值见 docs/runbook.md「匿名提问」；文件缺失时
# 归属地一律记「未知」，不阻断提问
IP2REGION_XDB = _repo_path("IP2REGION_XDB", REPO_ROOT / "backend" / ".tools" / "ip2region_v4.xdb")

SECRET_KEY = env("DJANGO_SECRET_KEY")

ALLOWED_HOSTS = [h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    # runserver 走 Daphne 才有 WebSocket；不加它 ASGI 入口只在生产服务器上生效。
    # 顺序有硬要求：Daphne 的 runserver 接管静态文件处理，必须排在 staticfiles 之前（daphne.E001）。
    "daphne",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "pgvector.django",
    "channels",
    "apps.kb",
    "apps.claims",
    "apps.agent",
    "apps.site",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.site.context_processors.site_flags",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

def _database_from_url(url: str) -> dict:
    """把托管服务交付的 DSN 拆成 Django 的连接字典。

    托管 Postgres 给的是一整串 URL 而非分项变量，这里解析而不是要求维护者手工
    拆成五个变量：拆分过程本身最容易把密码里的特殊字符弄错。
    """
    parsed = urlsplit(url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ImproperlyConfigured(
            f"DATABASE_URL 的 scheme 应为 postgres/postgresql，实得 {parsed.scheme!r}"
        )
    if not parsed.path.lstrip("/"):
        raise ImproperlyConfigured("DATABASE_URL 缺少数据库名（形如 …/daxiao_calls）")

    config = {
        "ENGINE": "django.db.backends.postgresql",
        # 用户名与密码在 URL 里是百分号编码的，必须还原，否则含 @ 或 % 的密码连不上
        "NAME": parsed.path.lstrip("/"),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "",
        "PORT": str(parsed.port or ""),
    }
    # 查询参数原样交给驱动：sslmode 这类由服务端语义决定，不在这里猜测。
    # connect_timeout 是健康检查「有限时间内返回」的前提：数据库不可达时，
    # 挂起连接不设上限会让 /healthz/ 一起挂住
    options = dict(parse_qsl(parsed.query, keep_blank_values=True))
    options.setdefault(
        "connect_timeout", str(env_int("DB_CONNECT_TIMEOUT", 3))
    )
    dbname = options.pop("dbname", None)
    if dbname:
        config["NAME"] = dbname
    if options:
        config["OPTIONS"] = options
    return config


if env("POSTGRES_DB"):
    _db = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB"),
        "USER": env("POSTGRES_USER"),
        "PASSWORD": env("POSTGRES_PASSWORD"),
        "HOST": env("POSTGRES_HOST", "127.0.0.1"),
        "PORT": env("POSTGRES_PORT", "5432"),
    }
elif env("DATABASE_URL"):
    _db = _database_from_url(env("DATABASE_URL"))
else:
    # 不提供可用的默认目标：连不上就该显式失败，而不是悄悄落到某个本地库
    _db = {}

# 远程库若每条查询都重新握手，代价远高于本机；默认保持连接并做健康检查
_db["CONN_MAX_AGE"] = env_int("DB_CONN_MAX_AGE", 60)
_db["CONN_HEALTH_CHECKS"] = env_bool("DB_CONN_HEALTH_CHECKS", True)

DATABASES = {"default": _db}

def _redis_url() -> str | None:
    """既接受整串 REDIS_URL，也接受 REDIS_HOST/PORT/USER/PASS/DB 分项。

    分项写法里密码可能含 `@` 或 `/`，直接拼进 URL 会让主机名被截断，
    且失败表现是「连不上另一台机器」——所以必须百分号编码后再拼。
    """
    explicit = env("REDIS_URL")
    if explicit:
        return explicit
    host = env("REDIS_HOST")
    if not host:
        return None
    user, password = env("REDIS_USER"), env("REDIS_PASS")
    auth = ""
    if user or password:
        auth = f"{quote(user or '', safe='')}:{quote(password or '', safe='')}@"
    return f"redis://{auth}{host}:{env('REDIS_PORT', '6379')}/{env('REDIS_DB', '0')}"


REDIS_URL = _redis_url()

if not REDIS_URL:
    raise ImproperlyConfigured(
        "未配置 Redis：需要 REDIS_URL，或 REDIS_HOST（可配 REDIS_PORT/USER/PASS/DB）。"
        "Celery broker 与 Channels channel layer 都依赖它；"
        "settings.test 用进程内替身，无需真实 Redis。"
    )

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
        # 实例是公用的：不带前缀的缓存键会与其它应用撞名，
        # 表现是偶发读到别人的值，而不是报错
        "KEY_PREFIX": "daxiao",
    }
}

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [REDIS_URL],
            "prefix": "daxiao:channels:",
            "expiry": 60,
            "group_expiry": 3600,
        },
    }
}

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
# 默认队列名就是 "celery"，公用实例上别的进程投的任务会被我们消费，反之亦然
CELERY_TASK_DEFAULT_QUEUE = "daxiao_calls"
CELERY_TASK_ROUTING = {"agent.*": {"queue": "daxiao_calls"}}
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = env_int("CELERY_TASK_TIME_LIMIT", 900)
CELERY_TASK_SOFT_TIME_LIMIT = env_int("CELERY_TASK_SOFT_TIME_LIMIT", 840)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
# 登录后的默认去向：提问页（公开页不需要登录）
LOGIN_REDIRECT_URL = "site:ask"

# ---------------------------------------------------------------- agent harness
# 预算与阈值属于行为契约（见 specs/agent-harness），故集中在配置而非散在代码里。

HARNESS = {
    "router": {"max_requests": 2, "max_input_tokens": 8_000},
    "specialist": {"max_requests": 10, "max_input_tokens": 50_000},
    # 作答预算跨修订轮共享（specs/answer-grounding「闸门反馈修订」）：
    # max_revisions 是闸门打回的重做上限，超限后按既有剔除与标注策略收尾
    "answerer": {"max_requests": 6, "max_input_tokens": 40_000, "max_revisions": 1},
    "verifier": {"max_requests": 2, "max_input_tokens": 20_000},
    # 分身润色是单次风格迁移，不需要工具循环：两次请求已是格式自纠的充足余量
    "persona": {"max_requests": 2, "max_input_tokens": 12_000},
    "stage_wall_clock_seconds": env_int("HARNESS_STAGE_TIMEOUT", 180),
    "tool_timeout_seconds": env_int("HARNESS_TOOL_TIMEOUT", 30),
    # 工具结果超过此字数即外置，上下文只留预览与定位符
    "spill_max_inline_chars": env_int("HARNESS_SPILL_MAX_CHARS", 1200),
    "spill_preview_chars": env_int("HARNESS_SPILL_PREVIEW_CHARS", 160),
    # 上下文压缩：模型窗口上限与距上限的缓冲量（pressure 触发）
    "context_window_tokens": env_int("HARNESS_CONTEXT_WINDOW", 32_000),
    "compact_buffer_tokens": env_int("HARNESS_COMPACT_BUFFER_TOKENS", 13_000),
    "compact_keep_recent": env_int("HARNESS_COMPACT_KEEP_RECENT", 6),
    # 解析降级：连续格式自纠的上限
    "max_format_retries": env_int("HARNESS_MAX_FORMAT_RETRIES", 2),
}

# 追踪导出：后端与采集策略都是配置项，换后端不该动埋点代码（task 6.4 / 6.5）
TRACING = {
    "enabled": env("TRACING_ENABLED", "").lower() in {"1", "true", "yes"},
    "otlp_endpoint": env("OTEL_EXPORTER_OTLP_ENDPOINT"),
    "service_name": env("TRACING_SERVICE_NAME", "daxiao-agent"),
    # 默认不采集正文：语料原文与提示词都可能带用户输入
    "capture_mode": env("TRACING_CAPTURE_MODE", "NO_CONTENT"),
    "redact_keys": tuple(
        key.strip()
        for key in env("TRACING_REDACT_KEYS", "preview,quote,answer").split(",")
        if key.strip()
    ),
    "semconv_version": env("TRACING_SEMCONV_VERSION", "genai-0.1.0"),
    "namespace": env("TRACING_NAMESPACE", "daxiao"),
    "provider": env("TRACING_PROVIDER", ""),
}

LLM = {
    "base_url": env("LLM_BASE_URL"),
    "api_key": env("LLM_API_KEY"),
    "model": env("LLM_MODEL"),
    "embedding_model": env("LLM_EMBEDDING_MODEL"),
    "embedding_dimensions": env_int("LLM_EMBEDDING_DIMENSIONS", 1024),
    # 确定性解码：可归因与可比对的前提
    "temperature": 0.0,
    "seed": env_int("LLM_SEED", 42),
}

RETRIEVAL = {
    "chunk_target_chars": env_int("RETRIEVAL_CHUNK_CHARS", 400),
    "keyword_top_k": env_int("RETRIEVAL_KEYWORD_K", 24),
    "vector_top_k": env_int("RETRIEVAL_VECTOR_K", 24),
    "fused_top_k": env_int("RETRIEVAL_FUSED_K", 8),
    "rrf_k": 60,
    "low_relevance_threshold": float(env("RETRIEVAL_LOW_SCORE", "0.012")),
    "point_level_min": 1000,
    "point_level_max": 99999,
}

INGEST = {
    "parser_version": env("INGEST_PARSER_VERSION", "md_transcript-1"),
}

# ---------------------------------------------------------------- 匿名提问
# 未登录访客共用的每日提问总量（specs/anonymous-asking）。按站点时区的自然日计，
# 先到先得，用完即止；为 0 时页面与当日用完同形。是代码里的常量：调整即一次发布。
ANONYMOUS_ASK = {
    "daily_quota": 10,
}
