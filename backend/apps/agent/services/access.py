"""运行的可见性判定（specs/anonymous-asking「匿名提问公开可见」）。

页面（运行页、轨迹片段、节点详情、引用出处）与 WebSocket 消费者共用这一份判定：
实时通道与页面的访问边界一致是结构上的，不靠两处实现碰巧对齐。

四类可见性：维护者看全部；登录用户看自己的；任何人看公开运行（公开示例或
匿名提问）；其余不可见。
"""

from django.db.models import Q

from apps.agent.models import AnonymousAsk, Run

# 公开运行：维护者逐次发布的示例，或没有账号的匿名提问
PUBLIC = Q(is_showcase=True) | Q(anonymous__isnull=False)


def public_run_exists(run_id: int) -> bool:
    """这条运行对未登录者是否可见；不存在与不可见同样返回 False。"""
    return Run.objects.filter(pk=run_id).filter(PUBLIC).exists()


def is_anonymous_ask(run: Run) -> bool:
    return AnonymousAsk.objects.filter(run_id=run.pk).exists()


def can_view(run: Run, user) -> bool:
    """``user`` 是请求或连接上的用户对象：可能是 AnonymousUser，也可能没有。"""
    if (
        user is not None
        and getattr(user, "is_authenticated", False)
        and (user.is_staff or run.user_id == user.pk)
    ):
        return True
    return bool(run.is_showcase) or is_anonymous_ask(run)
