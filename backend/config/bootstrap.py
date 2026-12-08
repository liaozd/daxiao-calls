"""进程启动公共准备：路径与默认 settings 模块。

manage.py / asgi.py / wsgi.py / celery worker 都走这里，避免四处各写一份而行为漂移。

`.env` 的加载不在这里——它发生在 settings 被导入的那一刻（见 settings/base.py）。
放在这里会导致不经过本函数的入口（典型如 pytest-django）读不到环境变量。
"""

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


def setup():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
