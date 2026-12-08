"""让 pytest 与 manage.py 看到完全相同的环境。

此前没有这个夹具：`manage.py` 经 bootstrap 加载了仓库根 `.env`，而 pytest 没有，
于是需要数据库的测试会落到 Django 的 dummy 后端，报一个与真实原因无关的
「settings.DATABASES is improperly configured」。同一份代码在两个入口下行为不同，
比测试失败本身更难查。
"""

import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")

from config import bootstrap  # noqa: E402

bootstrap.setup()


@pytest.fixture(scope="session")
def close_checkpoint_pools(django_db_setup):
    """检查点连接池是进程级单例，不关掉会挡住测试库销毁。

    显式依赖 django_db_setup：收尾顺序按依赖倒序，本夹具先于测试库销毁执行。
    不能设成 autouse —— 那样会把建库拖进默认的免库测试层。
    """
    yield
    from apps.agent.services.graph import close_checkpointers

    close_checkpointers()
