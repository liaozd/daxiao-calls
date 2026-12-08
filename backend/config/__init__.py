"""让 `celery -A config worker` 找得到应用。

Django 项目侧的标准做法：在包导入时把 Celery app 挂上，worker 与 web 进程因此
共用同一个实例名与同一份配置（配置来自 settings 的 CELERY_* 命名空间）。
"""

from .celery import app as celery_app

__all__ = ("celery_app",)
