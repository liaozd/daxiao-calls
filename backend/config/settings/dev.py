from .base import *
from .base import env

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

# 仅 dev：没有显式密钥时用可复现的开发密钥，避免本机起步就被卡住。
SECRET_KEY = env("DJANGO_SECRET_KEY") or "dev-only-insecure-key"

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
