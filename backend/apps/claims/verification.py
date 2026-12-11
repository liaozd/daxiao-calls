"""行情验证（task 2.7，specs/insight-presentation「确定性验证口径」）。

与迁移前的 TS 参考实现逐行对应（TS 已退役，黄金样本见 tests/fixtures/parity/）。
涨跌幅用 toFixed 语义舍入（见 rounding）；交易日口径的窗口取值保持 TS 语义：
起点取第一个 ``date >= 宣称日`` 的交易日，窗口走完不足 N 日即「尚未到期」。
"""

import hashlib

from .constants import (
    PUBLISH_CONFIDENCE_THRESHOLD,
    ClaimStatus,
    ClaimSubject,
    ClaimType,
    Direction,
    Speaker,
)
from .rounding import js_to_fixed
from .types import Call, IndexBarData, Verification

__all__ = [
    "call_display_status",
    "call_public_id",
    "close_after_n",
    "is_public_semantic_call",
    "is_verifiable_call",
    "verify_call",
]


def is_public_semantic_call(call: Call) -> bool:
    return (
        (call.schema_version or 0) >= 2
        and call.extraction is not None
        and call.extraction.mode == "llm"
        and call.claim_status is ClaimStatus.CONFIRMED
        and call.speaker is Speaker.SELF
        and call.confidence >= PUBLISH_CONFIDENCE_THRESHOLD
    )


def call_display_status(call: Call) -> str:
    return "confirmed" if is_public_semantic_call(call) else "review"


def is_verifiable_call(call: Call) -> bool:
    return (
        is_public_semantic_call(call)
        and call.subject in (ClaimSubject.SH_INDEX, ClaimSubject.A_SHARE)
        and call.direction is not Direction.NEUTRAL
        and call.type not in (ClaimType.SLOGAN, ClaimType.UNCLASSIFIED)
        and not call.condition
    )


def call_public_id(call: Call) -> str:
    digest = hashlib.sha256(f"{call.bv}|{call.date}|{call.quote}".encode()).hexdigest()
    return f"claim-{digest[:16]}"


def close_after_n(index: list[IndexBarData], date: str, n: int) -> dict | None:
    """宣称日（或其后第一个交易日）起第 n 个交易日收盘；不足 n 日即未成熟。"""
    if not index:
        return None
    first = next((i for i, bar in enumerate(index) if bar.date >= date), -1)
    if first < 0:
        return None
    target = first + n
    if target >= len(index):
        return {"close": index[-1].close, "matured": False}
    return {"close": index[target].close, "matured": True}


def _pct(base: float, now: float) -> float:
    return js_to_fixed((now - base) / base * 100, 1)


def _direction_correct(call: Call, change: float | None) -> bool | None:
    if not is_verifiable_call(call) or change is None:
        return None
    if call.direction is Direction.BULL:
        return change > 0
    if call.direction is Direction.BEAR:
        return change < 0
    return None


def verify_call(call: Call, index: list[IndexBarData]) -> Verification:
    base = close_after_n(index, call.date, 0)
    v30 = close_after_n(index, call.date, 30)
    v90 = close_after_n(index, call.date, 90)
    close_at_call = base["close"] if base else None
    d30 = _pct(base["close"], v30["close"]) if base and v30 and v30["matured"] else None
    d90 = _pct(base["close"], v90["close"]) if base and v90 and v90["matured"] else None
    return Verification(
        close_at_call=close_at_call,
        d30=d30,
        d90=d90,
        matured30=bool(v30 and v30["matured"]),
        matured90=bool(v90 and v90["matured"]),
        direction_correct30=_direction_correct(call, d30),
        direction_correct90=_direction_correct(call, d90),
    )
