"""匿名提问的每日额度（specs/anonymous-asking）。

额度不另设计数器，由运行表推导：当日、带来源记录（即匿名提问）的运行里，排除
「失败且没有任何模型用量」的那些——图在崩溃路径上也会结清已发生的调用，所以零
用量意味着没花过钱，不占名额；产生过用量后失败仍占名额，否则故意制造失败就能
绕开花费上限。拒答是真实结果，占名额；排队、执行中、中断待续跑都算占用。

占位靠 Postgres 事务级咨询锁：数数与创建在同一个事务里串行化，并发争抢最后一个
名额时不会发出第 N+1 个。
"""

import uuid
from datetime import datetime, timedelta

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.agent.models import AnonymousAsk, Run
from apps.agent.services import llm

# 可用：显示表单与今日剩余
STATE_READY = "ready"
# 今天的额度已经没有了：当日用完，或每日总量本就为 0
STATE_EXHAUSTED = "exhausted"
# 问答暂未开放：对话模型凭据未配置
STATE_UNAVAILABLE = "unavailable"


class QuotaExhausted(Exception):
    """今日的匿名提问额度已经没有了。"""


def daily_quota() -> int:
    return int(settings.ANONYMOUS_ASK["daily_quota"])


def day_window(now=None) -> tuple[datetime, datetime]:
    """站点时区下的自然日 ``[零点, 次日零点)``。"""
    local = timezone.localtime(now or timezone.now())
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def reset_time(window=None) -> datetime:
    """下一次重置的时刻：当日窗口的终点。"""
    return (window or day_window())[1]


def occupied(window: tuple[datetime, datetime] | None = None) -> int:
    """当日已占用的名额（口径见模块文档）。"""
    start, end = window or day_window()
    return (
        Run.objects.filter(
            anonymous__isnull=False,
            origin=Run.Origin.ASK,
            created_at__gte=start,
            created_at__lt=end,
        )
        .exclude(status=Run.Status.FAILED, token_in=0, token_out=0)
        .count()
    )


def remaining(window: tuple[datetime, datetime] | None = None) -> int:
    return max(0, daily_quota() - occupied(window))


def state(window: tuple[datetime, datetime] | None = None) -> str:
    """未登录访客打开提问页时的状态；判定的先后即优先级。"""
    if not llm.chat_configured():
        return STATE_UNAVAILABLE
    if remaining(window) <= 0:
        return STATE_EXHAUSTED
    return STATE_READY


def _lock_key(start: datetime) -> int:
    # 咨询锁的键取当日日期（YYYYMMDD）：同一天的全部匿名提交排同一条队
    return int(start.strftime("%Y%m%d"))


def reserve(question: str, mode: str, *, source: dict) -> Run:
    """占位并创建运行与来源记录；没有名额时抛 ``QuotaExhausted``，什么都不写。

    运行与来源记录在这里一起建立——「``user`` 为空当且仅当有来源记录」由这个
    唯一入口保证。投递任务由调用方在事务提交之后完成。
    """
    start, end = day_window()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_lock_key(start)])
        if occupied((start, end)) >= daily_quota():
            raise QuotaExhausted
        run = Run.objects.create(
            user=None, question=question, mode=mode, thread_id=uuid.uuid4().hex
        )
        AnonymousAsk.objects.create(run=run, **source)
    return run
