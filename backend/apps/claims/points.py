"""站点点位层的触及/告破验证（task 2.8，specs/point-claim-tracking「触及与告破验证」）。

与迁移前的 TS 参考实现（``verifyPointLevel``）逐行对应（TS 已退役，黄金样本见
fixtures/parity/）。**不要**与问答工具的
``apps.kb.services.levels.first_touch`` 混淆 —— 两者的口径不同且各自受不同规格
约束，替换会让已发布数字变化：

- 本模块（站点层）：基准收盘取宣称日**当日或其后第一个交易日**；点位与基准
  相等时按 ``向上`` 处理（side 缺省时由 level >= close 推导）。
- levels.first_touch（问答工具）：基准取宣称日**当日或之前**的最近交易日；
  相等时判 ``flat``（方向无意义）。

统一两者口径是另一个变更的事，不在 unify-django-app 范围内。
"""

from .types import IndexBarData, PointVerification

__all__ = ["verify_point_level"]


def _empty(level: int) -> PointVerification:
    return PointVerification(
        level=level,
        close_at_call=None,
        side=None,
        touched30=None,
        touched90=None,
        touched365=None,
        touch_date=None,
        touch_trading_days=None,
    )


def verify_point_level(
    date: str,
    level: int,
    index: list[IndexBarData],
    side_hint: str | None = None,
) -> PointVerification:
    """宣称后 N 个交易日内收盘是否首次触及点位；窗口不足为 None（尚未到期）。"""
    start = next((i for i, bar in enumerate(index) if bar.date >= date), -1)
    if start < 0:
        return _empty(level)
    close_at_call = index[start].close
    side = (
        side_hint if side_hint in ("up", "down") else ("up" if level >= close_at_call else "down")
    )
    touch_idx: int | None = None
    for i in range(start + 1, len(index)):
        hit = index[i].close >= level if side == "up" else index[i].close <= level
        if hit:
            touch_idx = i
            break

    def touched_within(n: int) -> bool | None:
        if touch_idx is not None:
            return touch_idx - start <= n
        return False if len(index) - 1 - start >= n else None

    return PointVerification(
        level=level,
        close_at_call=close_at_call,
        side=side,
        touched30=touched_within(30),
        touched90=touched_within(90),
        touched365=touched_within(365),
        touch_date=index[touch_idx].date if touch_idx is not None else None,
        touch_trading_days=touch_idx - start if touch_idx is not None else None,
    )
