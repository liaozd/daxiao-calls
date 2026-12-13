"""生产配置（unify-django-app task 7.1）。

两处与旧版的差别（design D12）：

- **静态资源走 WhiteNoise**：collectstatic 产物（含哈希文件名）由应用进程
  直接服务，单机部署不需要独立的静态服务器。
- **TLS 开关只对反代生效**：SECURE_SSL_REDIRECT / HSTS / 安全 Cookie 与
  SECURE_PROXY_SSL_HEADER 全部由 `BEHIND_REVERSE_PROXY` 环境变量统一驱动 ——
  旧版无条件开跳转却不信任 X-Forwarded-Proto，在代理后面会无限重定向。
  直连（无反代）时由 Caddy 等 TLS 终止方处理，应用不开跳转。
"""

from .base import *
from .base import env

DEBUG = False

if not env("DJANGO_SECRET_KEY"):
    raise RuntimeError("生产环境必须设置 DJANGO_SECRET_KEY")

if not env("DJANGO_ALLOWED_HOSTS"):
    raise RuntimeError("生产环境必须设置 DJANGO_ALLOWED_HOSTS")

# 允许的主机与 CSRF 信任来源一起配：表单提交的 Origin 校验需要显式列出站点地址
# （形如 https://example.com，不带结尾斜杠）
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in env("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

BEHIND_REVERSE_PROXY = env("BEHIND_REVERSE_PROXY", "").lower() in {"1", "true", "yes"}

if BEHIND_REVERSE_PROXY:
    # 代理终止 TLS 时，只有信任这个头才能正确生成 https 链接；
    # SECURE_SSL_REDIRECT 与之绑定 —— 不信任代理头时开跳转 = 无限重定向
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    # 健康检查是容器内探针与主机回环端口**明文直连**应用的，带不上 X-Forwarded-Proto。
    # 它若也被跳转，探针永远拿不到 200：容器被判不健康，依赖它的 worker 起不来。
    # 端点只回一个状态码，明文应答不暴露任何内容
    SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31_536_000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True

SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# 静态资源由 WhiteNoise 从 collectstatic 产物直接服务；
# Manifest 存储的哈希文件名 + WhiteNoise 压缩 = 长缓存且即时失效
# MIDDLEWARE 来自 base 的星号导入（settings 分层的既有结构，见 pyproject 的 F405 豁免）
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *MIDDLEWARE[1:],
]

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"kv": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "kv"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {
        "apps.agent": {"handlers": ["console"], "level": "DEBUG", "propagate": False},
        "apps.kb": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "apps.claims": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "apps.site": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
