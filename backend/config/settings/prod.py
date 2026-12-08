from .base import *
from .base import env

DEBUG = False

if not env("DJANGO_SECRET_KEY"):
    raise RuntimeError("生产环境必须设置 DJANGO_SECRET_KEY")

if not env("DJANGO_ALLOWED_HOSTS"):
    raise RuntimeError("生产环境必须设置 DJANGO_ALLOWED_HOSTS")

CSRF_COOKIE_SECURE = True
SESSION_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31_536_000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_SSL_REDIRECT = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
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
    },
}
