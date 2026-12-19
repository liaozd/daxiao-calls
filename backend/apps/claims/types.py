"""观点域的纯数据类型（unify-django-app task 2.1）。

字段语义与 scripts/types.ts 一致；日期一律保留 ``YYYY-MM-DD`` 字符串，
与 TS 的字符串比较语义逐字对齐（行情窗口按字典序比较即交易日口径）。
序列化为 TS 形态（camelCase）的函数在各模块内提供，供对齐夹具与页面载荷复用。
"""

from dataclasses import dataclass
from typing import Any

from .constants import (
    ClaimCertainty,
    ClaimHorizon,
    ClaimStatus,
    ClaimSubject,
    ClaimType,
    Direction,
    Speaker,
)


@dataclass(frozen=True)
class ExtractionMeta:
    mode: str = "llm"
    model: str | None = None
    prompt_version: str | None = None
    schema_version: int = 0
    validated_at: str | None = None
    rejection_reason: str | None = None

    def to_ts(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "mode": self.mode,
            "model": self.model,
            "promptVersion": self.prompt_version,
            "schemaVersion": self.schema_version,
            "validatedAt": self.validated_at,
        }
        if self.rejection_reason is not None:
            out["rejectionReason"] = self.rejection_reason
        return out


@dataclass
class Call:
    """一条抽取出的市场观点。字段与 TS Call 一一对应（可空字段默认 None）。"""

    bv: str
    date: str
    quote: str
    context: str = ""
    type: ClaimType = ClaimType.UNCLASSIFIED
    index_level: int | None = None
    direction: Direction = Direction.NEUTRAL
    confidence: float = 0.0
    reason: str = ""
    schema_version: int | None = None
    speaker: Speaker = Speaker.UNKNOWN
    claim_status: ClaimStatus = ClaimStatus.NEEDS_REVIEW
    subject: ClaimSubject = ClaimSubject.UNKNOWN
    horizon: ClaimHorizon = ClaimHorizon.UNDECLARED
    condition: str | None = None
    certainty: ClaimCertainty = ClaimCertainty.UNKNOWN
    canonical_claim_key: str | None = None
    corrected: str | None = None
    is_recap: bool = False
    side: str | None = None
    quote_start: int | None = None
    repetition_of: str | None = None
    supersedes_hint: str | None = None
    supersedes: str | None = None
    video_title: str | None = None
    video_duration: str | None = None
    extraction: ExtractionMeta | None = None

    def to_ts(self) -> dict[str, Any]:
        """TS Call 形态。JSON.stringify 会输出值为 null 的键，因此除
        videoTitle/videoDuration/extraction（TS 路径里本来就可缺省）外全部显式产出。"""
        out: dict[str, Any] = {
            "bv": self.bv,
            "date": self.date,
            "quote": self.quote,
            "context": self.context,
            "type": self.type.value,
            "indexLevel": self.index_level,
            "direction": self.direction.value,
            "confidence": self.confidence,
            "reason": self.reason,
        }
        if self.schema_version is not None:
            out["schemaVersion"] = self.schema_version
        out["speaker"] = self.speaker.value
        out["claimStatus"] = self.claim_status.value
        out["subject"] = self.subject.value
        out["horizon"] = self.horizon.value
        out["condition"] = self.condition
        out["certainty"] = self.certainty.value
        out["canonicalClaimKey"] = self.canonical_claim_key
        out["corrected"] = self.corrected
        out["isRecap"] = self.is_recap
        out["side"] = self.side
        out["quoteStart"] = self.quote_start
        out["repetitionOf"] = self.repetition_of
        out["supersedesHint"] = self.supersedes_hint
        out["supersedes"] = self.supersedes
        if self.video_title is not None:
            out["videoTitle"] = self.video_title
        if self.video_duration is not None:
            out["videoDuration"] = self.video_duration
        if self.extraction is not None:
            out["extraction"] = self.extraction.to_ts()
        return out


@dataclass(frozen=True)
class VideoRecord:
    bv: str
    date: str
    title: str
    duration: str
    subtitle: str
    source_file: str
    text: str


@dataclass(frozen=True)
class IndexBarData:
    """日线行情。TS IndexBar 的 Python 形态；日期保留字符串以便逐字对齐比较。"""

    date: str
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Verification:
    close_at_call: float | None
    d30: float | None
    d90: float | None
    matured30: bool
    matured90: bool
    direction_correct30: bool | None
    direction_correct90: bool | None

    def to_ts(self) -> dict[str, Any]:
        return {
            "closeAtCall": self.close_at_call,
            "d30": self.d30,
            "d90": self.d90,
            "matured30": self.matured30,
            "matured90": self.matured90,
            "directionCorrect30": self.direction_correct30,
            "directionCorrect90": self.direction_correct90,
        }


@dataclass(frozen=True)
class PointVerification:
    level: int
    close_at_call: float | None
    side: str | None
    touched30: bool | None
    touched90: bool | None
    touched365: bool | None
    touch_date: str | None
    touch_trading_days: int | None

    def to_ts(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "closeAtCall": self.close_at_call,
            "side": self.side,
            "touched30": self.touched30,
            "touched90": self.touched90,
            "touched365": self.touched365,
            "touchDate": self.touch_date,
            "touchTradingDays": self.touch_trading_days,
        }


@dataclass(frozen=True)
class TranscriptChunk:
    text: str
    offset: int


@dataclass(frozen=True)
class QuoteAlignment:
    start: int
    end: int
    distance: int


@dataclass(frozen=True)
class RejectedLlmCall:
    index: int | None
    bv: str | None
    date: str | None
    reason: str
    raw: Any

    def to_ts(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "bv": self.bv,
            "date": self.date,
            "reason": self.reason,
            "raw": self.raw,
        }


def _level_or_none(value: Any) -> int | None:
    if value is None:
        return None
    number = float(value)
    return int(number) if number.is_integer() else None


def call_from_ts(data: dict[str, Any]) -> Call:
    """TS Call 形态 → Python Call（对齐夹具与历史数据导入用）。"""
    extraction = data.get("extraction")
    return Call(
        bv=data["bv"],
        date=data["date"],
        video_title=data.get("videoTitle"),
        video_duration=data.get("videoDuration"),
        quote=data["quote"],
        context=data.get("context", ""),
        type=ClaimType(data.get("type", "未分类")),
        index_level=_level_or_none(data.get("indexLevel")),
        direction=Direction(data.get("direction", "中性")),
        confidence=float(data.get("confidence", 0.0)),
        reason=data.get("reason", ""),
        schema_version=data.get("schemaVersion"),
        speaker=Speaker(data.get("speaker", "未知")),
        claim_status=ClaimStatus(data.get("claimStatus", "needs_review")),
        subject=ClaimSubject(data.get("subject", "未知")),
        horizon=ClaimHorizon(data.get("horizon", "未声明")),
        condition=data.get("condition"),
        certainty=ClaimCertainty(data.get("certainty", "未知")),
        canonical_claim_key=data.get("canonicalClaimKey"),
        corrected=data.get("corrected"),
        is_recap=bool(data.get("isRecap", False)),
        side=data.get("side"),
        quote_start=data.get("quoteStart"),
        repetition_of=data.get("repetitionOf"),
        supersedes_hint=data.get("supersedesHint"),
        supersedes=data.get("supersedes"),
        extraction=(
            ExtractionMeta(
                mode=extraction.get("mode", "llm"),
                model=extraction.get("model"),
                prompt_version=extraction.get("promptVersion"),
                schema_version=int(extraction.get("schemaVersion") or 0),
                validated_at=extraction.get("validatedAt"),
                rejection_reason=extraction.get("rejectionReason"),
            )
            if extraction
            else None
        ),
    )
