"""行情取证：判断链路的确定性核对（specs/evidence-judgment）。

包住 ``kb.services.levels`` 与 ``kb.services.metrics`` 的口径，产出带四态裁定与
口径标签的结果。裁定只由计算给出：模型可以提出断言，但不能改写结论 ——
「已兑现 / 未兑现 / 尚未到期 / 无法验证」之外没有第五种结论。

口径边界：这里沿用问答工具口径（``levels.first_touch``：基准取宣称日当日及之前
的最近交易日，收盘价达到点位即视为触及），与站点点位层（``apps/claims/points.py``，
基准取宣称日当日及之后）是两套并存口径 —— 每条结果都带口径标签，不与站点数字
混用（specs/evidence-judgment「核对留痕」）。

全部是纯函数：输入按日期升序的行情序列与一个断言，输出可核对的结论。
不碰数据库，因此可以在没有 Postgres 的情况下把口径测死。
"""

from datetime import date
from enum import StrEnum
from typing import Protocol

from apps.kb.services.levels import first_touch, is_valid_point_level

# 与 specs/hybrid-retrieval「行情触及计算」一致的窗口
LEVEL_WINDOWS = (30, 90, 365)
DIRECTION_WINDOWS = (30, 90)


class Verdict(StrEnum):
    """断言的四态裁定。四种取值是穷举的，模型的措辞不得超出或改写它们。"""

    FULFILLED = "fulfilled"        # 已兑现
    UNFULFILLED = "unfulfilled"    # 未兑现
    IMMATURE = "immature"          # 尚未到期
    UNVERIFIABLE = "unverifiable"  # 无法验证


VERDICT_DISPLAY = {
    Verdict.FULFILLED: "已兑现",
    Verdict.UNFULFILLED: "未兑现",
    Verdict.IMMATURE: "尚未到期",
    Verdict.UNVERIFIABLE: "无法验证",
}

# 口径标签随每条结果落事件、上页面：读者据此能看出问答数字与站点观点卡的
# 差异来自口径而非数据错误
CALIBER_LEVEL = (
    "问答口径：基准取宣称日当日及之前的最近交易日收盘，按交易日窗口计算，"
    "收盘价达到点位即视为触及"
)
CALIBER_DIRECTION = (
    "问答口径：基准取宣称日当日或其前最近交易日收盘，按交易日窗口计算区间涨跌方向"
)


class Bar(Protocol):
    """行情条的最小形状；Django 的 IndexBar 与测试用的轻量条都满足。"""

    date: date
    close: float


def _point_range() -> tuple[int, int]:
    from django.conf import settings

    cfg = getattr(settings, "RETRIEVAL", {}) or {}
    return int(cfg.get("point_level_min", 1000)), int(cfg.get("point_level_max", 99999))


def _unverifiable(reason: str, *, kind: str, caliber: str, **extra) -> dict:
    return {
        "kind": kind,
        "verdict": Verdict.UNVERIFIABLE.value,
        "reason": reason,
        "caliber": caliber,
        "windows": [],
        **extra,
    }


def _overall(window_results: list[dict]) -> Verdict:
    """窗口结论的合成：任一兑现即兑现；否则任一未到期即未到期；否则未兑现。

    「30 日窗口未触及、365 日窗口还没走完」不能合成成未兑现 —— 短窗口的否定
    压不住长窗口的可能性。
    """
    if any(w["status"] == "fulfilled" for w in window_results):
        return Verdict.FULFILLED
    if any(w["status"] == "immature" for w in window_results):
        return Verdict.IMMATURE
    return Verdict.UNFULFILLED


def level_touch(
    bars: list[Bar],
    *,
    level: int | None,
    claim_date: date | None,
    windows: tuple[int, ...] = LEVEL_WINDOWS,
    min_level: int | None = None,
    max_level: int | None = None,
) -> dict:
    """点位核对：宣称日起每个窗口内收盘价是否达到该点位。"""
    if level is None or claim_date is None:
        return _unverifiable(
            "缺少点位或宣称日期，无法核对", kind="level", caliber=CALIBER_LEVEL,
            level=level, claim_date=claim_date.isoformat() if claim_date else None,
        )
    if min_level is None or max_level is None:
        min_level, max_level = _point_range()
    if not is_valid_point_level(int(level), min_level=min_level, max_level=max_level):
        return _unverifiable(
            f"点位 {level} 不在合理指数区间 [{min_level}, {max_level}] 内，按普通文本处理",
            kind="level", caliber=CALIBER_LEVEL,
            level=int(level), claim_date=claim_date.isoformat(),
        )
    if not bars:
        return _unverifiable("行情数据为空，无法核对", kind="level", caliber=CALIBER_LEVEL,
                             level=int(level), claim_date=claim_date.isoformat())

    window_results: list[dict] = []
    for window in windows:
        result = first_touch(bars, level=float(level), start=claim_date, horizon=window)
        window_results.append(
            {
                "window": window,
                # 窗口状态统一为 fulfilled / unfulfilled / immature：
                # levels.TouchStatus 的 touched/untouched 映射过来，模板与事件
                # 共用同一套词汇，不必按核对种类各认一套
                "status": (
                    "fulfilled"
                    if result.touched is True
                    else "immature"
                    if result.touched is None
                    else "unfulfilled"
                ),
                "first_touch": (
                    result.first_touch_date.isoformat() if result.first_touch_date else None
                ),
                "baseline_close": (
                    round(float(result.baseline_close), 2) if result.baseline_close else None
                ),
            }
        )
    return {
        "kind": "level",
        "level": int(level),
        "claim_date": claim_date.isoformat(),
        "verdict": _overall(window_results).value,
        "reason": "",
        "caliber": CALIBER_LEVEL,
        "windows": window_results,
    }


def direction_check(
    bars: list[Bar],
    *,
    direction: str | None,
    claim_date: date | None,
    windows: tuple[int, ...] = DIRECTION_WINDOWS,
) -> dict:
    """方向核对：宣称日起每个窗口内指数涨跌是否与宣称方向一致。

    基准与 ``metrics.pct_change`` 同一取法（当日或其前最近交易日），终点取
    基准之后第 N 个交易日的收盘。交易日不足即该窗口未到期。
    """
    if direction not in ("up", "down") or claim_date is None:
        return _unverifiable(
            "缺少方向或宣称日期，无法核对", kind="direction", caliber=CALIBER_DIRECTION,
            direction=direction,
            claim_date=claim_date.isoformat() if claim_date else None,
        )
    if not bars:
        return _unverifiable("行情数据为空，无法核对", kind="direction",
                             caliber=CALIBER_DIRECTION, direction=direction,
                             claim_date=claim_date.isoformat())

    base_index = next((i for i, bar in enumerate(bars) if bar.date > claim_date), None)
    # 基准取宣称日当日或其前最近交易日：全部行情都在宣称日之前时取最后一根
    if base_index is None:
        base_index = len(bars) - 1
    else:
        base_index -= 1
    if base_index < 0:
        return _unverifiable("宣称日早于全部行情，无法核对", kind="direction",
                             caliber=CALIBER_DIRECTION, direction=direction,
                             claim_date=claim_date.isoformat())
    baseline = bars[base_index]
    base_close = float(baseline.close)

    window_results: list[dict] = []
    for window in windows:
        target = base_index + window
        if target >= len(bars):
            window_results.append(
                {"window": window, "status": "immature", "change_percent": None,
                 "end_date": None}
            )
            continue
        end = bars[target]
        change = (float(end.close) - base_close) / base_close * 100.0
        window_results.append(
            {
                "window": window,
                "status": (
                    "fulfilled"
                    if (change > 0 if direction == "up" else change < 0)
                    else "unfulfilled"
                ),
                "change_percent": round(change, 2),
                "end_date": end.date.isoformat(),
            }
        )
    return {
        "kind": "direction",
        "direction": direction,
        "claim_date": claim_date.isoformat(),
        "baseline_date": baseline.date.isoformat(),
        "baseline_close": round(base_close, 2),
        "verdict": _overall(window_results).value,
        "reason": "",
        "caliber": CALIBER_DIRECTION,
        "windows": window_results,
    }


def market_change(
    bars: list[Bar],
    *,
    day: date,
    trading_days: int,
) -> dict:
    """区间涨跌（取证工具的底层）：基准取当日或其前最近交易日，N 个交易日后收盘。

    与方向核对共用基准取法，让「后来涨了多少」在作答前就有系统算出的数字。
    """
    if trading_days <= 0:
        return {"status": "unverifiable", "reason": "trading_days 必须为正整数",
                "caliber": CALIBER_DIRECTION}
    if not bars:
        return {"status": "unverifiable", "reason": "行情数据为空",
                "caliber": CALIBER_DIRECTION}
    base_index = next((i for i, bar in enumerate(bars) if bar.date > day), None)
    if base_index is None:
        base_index = len(bars) - 1
    else:
        base_index -= 1
    if base_index < 0:
        return {"status": "unverifiable", "reason": "日期早于全部行情",
                "caliber": CALIBER_DIRECTION}
    baseline = bars[base_index]
    base_close = float(baseline.close)
    target = base_index + trading_days
    if target >= len(bars):
        return {
            "status": "immature",
            "reason": "",
            "caliber": CALIBER_DIRECTION,
            "baseline_date": baseline.date.isoformat(),
            "baseline_close": round(base_close, 2),
            "trading_days": trading_days,
            "available": len(bars) - 1 - base_index,
        }
    end = bars[target]
    change = (float(end.close) - base_close) / base_close * 100.0
    return {
        # 区间涨跌是数据查询而不是断言核对：status 只表达「算出来了 / 未到期 /
        # 无法验证」，涨跌本身由 change_percent 与 direction 表达
        "status": "ok",
        "reason": "",
        "caliber": CALIBER_DIRECTION,
        "baseline_date": baseline.date.isoformat(),
        "baseline_close": round(base_close, 2),
        "end_date": end.date.isoformat(),
        "end_close": round(float(end.close), 2),
        "change_percent": round(change, 2),
        "direction": "up" if change > 0 else "down" if change < 0 else "flat",
        "trading_days": trading_days,
    }
