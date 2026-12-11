"""模型输出校验（task 2.4，specs/claim-extraction）。

与 scripts/claim-validation.ts 的 ``validateLlmClaims`` 逐行对应：字段归一、
逐字对齐、枚举白名单、置信度阈值、归属降级。被拒绝的条目带原因与原始输出
进入复核队列，绝不静默丢弃 —— 「为什么没发」与「发了什么」同等重要。
"""

from dataclasses import dataclass, field
from typing import Any

from .alignment import align_quote
from .constants import (
    CLAIM_SCHEMA_VERSION,
    EXTRACTION_PROMPT_VERSION,
    PUBLISH_CONFIDENCE_THRESHOLD,
    QUOTE_MAX_CHARS,
    ClaimCertainty,
    ClaimHorizon,
    ClaimStatus,
    ClaimSubject,
    ClaimType,
    Direction,
    Speaker,
)
from .relations import canonical_key
from .types import Call, ExtractionMeta, RejectedLlmCall, VideoRecord

__all__ = ["LlmValidationResult", "validate_llm_claims"]

_TYPES = {t.value for t in ClaimType}
_DIRECTIONS = {d.value for d in Direction}
_STATUSES = {s.value for s in ClaimStatus}

# 「未定义」哨兵：TS 的 undefined 与 null 是两种事实（condition 超长 = undefined = 拒绝）
_UNDEFINED = object()


@dataclass
class LlmValidationResult:
    calls: list[Call] = field(default_factory=list)
    rejected: list[RejectedLlmCall] = field(default_factory=list)


def _as_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _as_number(value: Any) -> float | None:
    """TS ``Number(x)`` 的近似：null → 0，布尔 → 0/1，可解析字符串 → 浮点，其余 NaN（None）。

    「键缺失」（undefined）由调用方用 _UNDEFINED 哨兵表示 —— Number(undefined)
    是 NaN，会被置信度校验拒绝；显式 null 是 0，能通过。JSON 里两者可区分。
    """
    if value is _UNDEFINED:
        return None
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return 0.0
        try:
            return float(stripped)
        except ValueError:
            return None
    return None


def _normalize_speaker(value: Any) -> str | None:
    raw = _as_string(value)
    if not raw:
        return Speaker.UNKNOWN.value
    if raw in ("李大霄", "本人", "李老师", "大霄"):
        return Speaker.SELF.value
    if raw in ("主持人", "采访者", "提问者"):
        return Speaker.HOST.value
    if raw in ("嘉宾", "嘉宾本人"):
        return Speaker.GUEST.value
    if raw in ("第三方", "他人", "转述"):
        return Speaker.THIRD.value
    if raw == "未知":
        return Speaker.UNKNOWN.value
    return None


def _normalize_subject(value: Any) -> str | None:
    raw = _as_string(value)
    if not raw:
        return ClaimSubject.UNKNOWN.value
    if raw in ("上证指数", "上证", "沪指", "大盘"):
        return ClaimSubject.SH_INDEX.value
    if raw in ("A股大盘", "A股", "A 股"):
        return ClaimSubject.A_SHARE.value
    if raw == "港股":
        return ClaimSubject.HK.value
    if raw in (
        ClaimSubject.SECTOR.value,
        ClaimSubject.STOCK.value,
        ClaimSubject.OTHER.value,
        ClaimSubject.UNKNOWN.value,
    ):
        return raw
    return None


def _normalize_horizon(value: Any) -> str | None:
    raw = _as_string(value)
    if not raw:
        return ClaimHorizon.UNDECLARED.value
    if raw in ("短期", "短线", "几天", "数日"):
        return ClaimHorizon.SHORT.value
    if raw in ("中期", "中线", "数月"):
        return ClaimHorizon.MID.value
    if raw in ("长期", "长线", "数年"):
        return ClaimHorizon.LONG.value
    if raw in ("未声明", "未知", "无"):
        return ClaimHorizon.UNDECLARED.value
    return None


def _normalize_certainty(value: Any) -> str | None:
    raw = _as_string(value)
    if not raw:
        return ClaimCertainty.UNKNOWN.value
    if raw in ("高", "明确", "坚定"):
        return ClaimCertainty.HIGH.value
    if raw in ("中", "中等", "较明确"):
        return ClaimCertainty.MID.value
    if raw in ("低", "不确定", "模糊"):
        return ClaimCertainty.LOW.value
    if raw in ("未知", "未声明"):
        return ClaimCertainty.UNKNOWN.value
    return None


def _normalize_condition(value: Any) -> object | str | None:
    if value is None:
        return None
    raw = _as_string(value)
    if not raw or raw in ("无", "无条件", "不适用"):
        return None
    if len(raw) > 120:
        return _UNDEFINED
    return raw


def _normalize_side(value: Any) -> object | str | None:
    if value is None or value == "":
        return None
    raw = _as_string(value)
    if raw == "向上" or raw == "up":
        return "up"
    if raw == "向下" or raw == "down":
        return "down"
    return _UNDEFINED


def validate_llm_claims(
    raw_calls: list[Any],
    video: VideoRecord,
    text: str,
    model: str,
    now: str,
) -> LlmValidationResult:
    """校验一批模型原始输出；text 必须是去换行后的规范转录。"""
    calls: list[Call] = []
    rejected: list[RejectedLlmCall] = []

    for position, raw in enumerate(raw_calls):
        item = raw if isinstance(raw, dict) else {}

        def reject(reason: str, _position=position, _raw=raw) -> None:
            rejected.append(
                RejectedLlmCall(
                    index=_position, bv=video.bv, date=video.date, reason=reason, raw=_raw
                )
            )

        quote = _as_string(item.get("quote"))
        if not quote:
            reject("quote 缺失")
            continue
        if len(quote) > QUOTE_MAX_CHARS:
            reject("quote 超过 120 字")
            continue
        alignment = align_quote(text, quote)
        if alignment is None:
            reject("quote 无法对齐到原文（编辑距离超过 3）")
            continue
        verbatim = text[alignment.start : alignment.end]

        if not isinstance(item.get("isRecap"), bool):
            reject("isRecap 缺失或非法")
            continue
        call_type = _as_string(item.get("type"))
        direction = _as_string(item.get("direction"))
        # Number(undefined)（键缺失）= NaN → 拒绝；Number(null) = 0 → 通过
        # TS 的 Number(undefined)（键缺失）= NaN；item.get 会把「缺失」与 null 混淆
        confidence = _as_number(item.get("confidence", _UNDEFINED))
        raw_level = item.get("indexLevel")
        level_invalid = False
        index_level: float | None
        if raw_level is None or raw_level == "":
            index_level = None
        else:
            index_level = _as_number(raw_level)
            if index_level is None:
                level_invalid = True
            else:
                level_invalid = index_level <= 0 or index_level > 100000
        speaker = _normalize_speaker(item.get("speaker"))
        subject = _normalize_subject(item.get("subject"))
        horizon = _normalize_horizon(item.get("horizon"))
        certainty = _normalize_certainty(item.get("certainty"))
        condition = _normalize_condition(item.get("condition"))
        side = _normalize_side(item.get("side"))
        supersedes_hint = _as_string(item.get("supersedes"))
        requested_status = _as_string(item.get("claimStatus")) or "needs_review"

        if not call_type or call_type not in _TYPES:
            reject("type 非法")
            continue
        if not direction or direction not in _DIRECTIONS:
            reject("direction 非法")
            continue
        if confidence is None or confidence < 0 or confidence > 1:
            reject("confidence 非法")
            continue
        if level_invalid:
            reject("indexLevel 非法")
            continue
        if (
            speaker is None
            or subject is None
            or horizon is None
            or certainty is None
            or condition is _UNDEFINED
            or side is _UNDEFINED
        ):
            reject("说话人、标的、时间窗口、确定性、条件或点位方向字段非法")
            continue
        if requested_status not in _STATUSES:
            reject("claimStatus 非法")
            continue
        if supersedes_hint and len(supersedes_hint) > 80:
            reject("supersedes 描述超过 80 字")
            continue

        claim_status = ClaimStatus(requested_status)
        rejection_reason: str | None = None
        if claim_status is ClaimStatus.CONFIRMED and speaker != Speaker.SELF.value:
            claim_status = ClaimStatus.NEEDS_REVIEW
            rejection_reason = "确认观点必须归属于李大霄本人"
        if claim_status is ClaimStatus.CONFIRMED and confidence < PUBLISH_CONFIDENCE_THRESHOLD:
            claim_status = ClaimStatus.NEEDS_REVIEW
            rejection_reason = "置信度低于发布阈值"

        calls.append(
            Call(
                bv=video.bv,
                date=video.date,
                quote=verbatim,
                corrected=quote if alignment.distance > 0 else None,
                context=text[max(0, alignment.start - 80) : alignment.end + 80],
                type=ClaimType(call_type),
                index_level=None if index_level is None else int(index_level),
                side=side if isinstance(side, str) else None,
                direction=Direction(direction),
                confidence=confidence,
                reason=(_as_string(item.get("reason")) or "")[:300],
                schema_version=CLAIM_SCHEMA_VERSION,
                speaker=Speaker(speaker),
                claim_status=claim_status,
                subject=ClaimSubject(subject),
                horizon=ClaimHorizon(horizon),
                condition=condition if isinstance(condition, str) else None,
                certainty=ClaimCertainty(certainty),
                is_recap=item["isRecap"],
                quote_start=alignment.start,
                canonical_claim_key=canonical_key(
                    subject=subject, index_level=index_level, direction=direction
                ),
                repetition_of=None,
                supersedes_hint=supersedes_hint,
                supersedes=None,
                extraction=ExtractionMeta(
                    mode="llm",
                    model=model,
                    prompt_version=EXTRACTION_PROMPT_VERSION,
                    schema_version=CLAIM_SCHEMA_VERSION,
                    validated_at=now,
                    rejection_reason=rejection_reason,
                ),
            )
        )

    return LlmValidationResult(calls=calls, rejected=rejected)
