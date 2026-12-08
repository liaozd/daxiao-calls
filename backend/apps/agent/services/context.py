"""上下文管理三件套中的两件：外置（spill）与压缩（compaction）。

「注入什么」由各角色的 prompt 组装负责，不在这里。

外置：工具结果超过内联上限时，全文留在存储里，上下文只带首尾预览与一个引用键。
这样执行状态的增长量级与定位符相当，而不是与召回全文相当 —— 检查点每个 superstep
都要存一份完整状态，把原文塞进去会让检查点变成隐形存储账单。

压缩：两个触发条件 —— pressure（估算 token 逼近窗口）与 overflow（服务端已经报错）。
把溢出当作正常控制流的一个分支而不是异常，是「压缩兼作错误恢复」的关键。
压缩只影响后续请求所用的投影，原始事件日志 MUST NOT 被改写或删除。
"""

import re
from dataclasses import dataclass
from enum import StrEnum

_CJK_RE = re.compile(r"[一-鿿]")

# 服务端窗口溢出的常见措辞。命中即触发一次压缩后重试，而不是让整轮失败。
_OVERFLOW_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "context length",
    "too many tokens",
    "token limit",
    "input is too long",
    "上下文长度",
    "超出上下文",
    "超出长度",
)


def estimate_tokens(text: str) -> int:
    """粗略 token 估算。

    汉字按 1 token 计，其余字符按 4 字符 1 token 计。这是保守估算：宁可提前触发
    压缩，也不要撞窗口后被服务端拒绝。
    """
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return cjk + (other + 3) // 4


@dataclass(frozen=True)
class SpillResult:
    inline_text: str
    spilled: bool
    stored_text: str
    ref: str
    original_chars: int

    def event_payload(self) -> dict:
        """供事件日志记录：压缩/外置必须可回放、可解释。"""
        return {
            "ref": self.ref,
            "spilled": self.spilled,
            "original_chars": self.original_chars,
            "inline_chars": len(self.inline_text),
        }


def spill_result(
    text: str,
    *,
    ref: str,
    max_inline_chars: int,
    preview_chars: int,
) -> SpillResult:
    """把超限结果换成预览 + 引用键。未超限的原样内联，不做任何改写。"""
    text = text or ""
    if len(text) <= max_inline_chars:
        return SpillResult(
            inline_text=text,
            spilled=False,
            stored_text=text,
            ref=ref,
            original_chars=len(text),
        )

    preview_chars = max(1, min(preview_chars, max_inline_chars // 2))
    head = text[:preview_chars]
    tail = text[-preview_chars:]
    omitted = len(text) - len(head) - len(tail)
    inline_text = f"{head}\n…[已外置 {omitted} 字，需原文时按 {ref} 取回]…\n{tail}"
    return SpillResult(
        inline_text=inline_text,
        spilled=True,
        stored_text=text,
        ref=ref,
        original_chars=len(text),
    )


class CompactionTrigger(StrEnum):
    NONE = "none"
    PRESSURE = "pressure"
    OVERFLOW = "context_overflow"


def is_overflow_error(error: BaseException | str) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _OVERFLOW_MARKERS)


def pressure_trigger(*, estimated_tokens: int, window_limit: int, buffer_tokens: int) -> bool:
    """估算 token 进入窗口下方的缓冲区即触发。"""
    if window_limit <= 0:
        return False
    return estimated_tokens >= window_limit - buffer_tokens


def decide_trigger(
    *,
    estimated_tokens: int,
    window_limit: int,
    buffer_tokens: int,
    overflow: bool = False,
) -> CompactionTrigger:
    """溢出优先于压力：服务端已经拒绝了，说明压力判定低估了实际用量。"""
    if overflow:
        return CompactionTrigger.OVERFLOW
    if pressure_trigger(
        estimated_tokens=estimated_tokens,
        window_limit=window_limit,
        buffer_tokens=buffer_tokens,
    ):
        return CompactionTrigger.PRESSURE
    return CompactionTrigger.NONE


def select_region(items: list, *, keep_recent: int) -> tuple[list, list]:
    """把历史切成 (待摘要的较早部分, 原样保留的近期部分)。

    近期部分必须原样保留 —— 摘要会丢失定位符与逐字引用，而准入阶段还要用它们。
    """
    if keep_recent <= 0:
        return list(items), []
    if len(items) <= keep_recent:
        return [], list(items)
    split = len(items) - keep_recent
    return list(items[:split]), list(items[split:])


@dataclass(frozen=True)
class CompactionResult:
    trigger: CompactionTrigger
    summary: str
    summarized_count: int
    kept_count: int
    tokens_before: int
    tokens_after: int

    def event_payload(self) -> dict:
        return {
            "trigger": self.trigger.value,
            "summarized_count": self.summarized_count,
            "kept_count": self.kept_count,
            "tokens_before": self.tokens_before,
            "tokens_after": self.tokens_after,
        }
