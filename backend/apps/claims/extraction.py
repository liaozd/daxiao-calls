"""模型全文抽取（task 3.2，specs/claim-extraction「全文直抽」「失败与未配置语义」）。

Prompt 与调用流程逐字迁自 scripts/llm-extract.ts：每个视频整篇转录（超长按块
重叠切分）发给模型，宽松解析第一个 `[` 到最后一个 `]`；不是合法数组时带纠正
提示重发一次；仍失败则该视频不写缓存，下次运行自动重试。确定性解码与成本
归集复用 apps.agent.services.llm 的模型网关，不另起第二套客户端。
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field

from apps.agent.services import llm

from .types import TranscriptChunk, VideoRecord
from .validation import validate_llm_claims

__all__ = [
    "SYSTEM_PROMPT",
    "ExtractedVideo",
    "extract_video_claims",
    "parse_json_array",
    "user_prompt",
]

# 与 scripts/llm-extract.ts 的 SYSTEM_PROMPT 逐字一致（含标点与换行）；
# 升级 Prompt 必须同时更新 EXTRACTION_PROMPT_VERSION
SYSTEM_PROMPT = """你是证券市场内容分析器。输入是一条李大霄视频的口播转录（AI 字幕，
可能有同音错字、无标点），附 BV 号、发布日期和标题。通读全文，列出其中李大霄本人表达的
全部可验证市场观点、点位宣称与口号；没有则返回空数组。规则：
- quote 必须能在输入文本中原样找到（≤120 字）；字幕有明显 ASR 错字时 quote 仍抄原文，
  纠正后的文本放 corrected（无需纠正则 null）；不要输出 canonicalClaimKey（由程序生成）
- isRecap: 该条是否只是回顾历史行情或旧观点（true=回顾，false=本视频新表达）
- speaker: 李大霄/主持人/嘉宾/第三方/未知；主持人或他人转述不算本人当日观点
- claimStatus: confirmed=本人明确观点；needs_review=归属/条件/语义不确定；
  提问、纯转述、非观点内容直接不要输出
- type: 点位=针对具体上证点位的宣称/顶底=看顶看底判断/口号=做好人买好股得好报等理念/
  板块观点=对板块或港股等非大盘的观点/未分类=无法判断
- subject: 上证指数/A股大盘/港股/板块/个股/其他/未知
- direction: 该观点对 subject 的方向；预警（如"不要追高到地球顶"）=看空
- indexLevel: 观点针对的上证点位数字；未提及则 null
- side: 点位的期望触及方向，向上或向下；无点位则 null
- horizon: 短期/中期/长期/未声明；condition: 原文中的限制条件，没有则 null
- certainty: 高/中/低/未知；confidence 0~1，低于 0.6 的条目不要标 confirmed
- supersedes: 若本人明确改口此前观点，用一句话描述被改口的原观点（尽量含年份或点位线索）；
  否则 null
- reason: 用一句中文说明判断依据
- 逐条输出 JSON 数组: [{quote, corrected, type, indexLevel, side, direction, confidence,
  reason, speaker, claimStatus, subject, horizon, condition, certainty, isRecap, supersedes}]
- 只输出 JSON，不要多余文本"""

_REPAIR_INSTRUCTION = (
    "上次响应不是合法的 JSON 数组。请修正格式，保留相同字段，只输出 JSON 数组。"
)


def user_prompt(video: VideoRecord, chunk: TranscriptChunk) -> str:
    section = f"（长文本分段，起始位置 {chunk.offset}）" if chunk.offset > 0 else ""
    return "\n".join(
        [
            f"BV: {video.bv}",
            f"发布日期: {video.date}",
            f"标题: {video.title}",
            f"转录正文{section}:",
            chunk.text,
        ]
    )


def parse_json_array(text: str) -> list | None:
    """宽松解析：取第一个 `[` 到最后一个 `]`，合法数组才返回。"""
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, list) else None


@dataclass
class ExtractedVideo:
    """一个视频的抽取产物与用量合计。calls/rejected 为空数组表示「没有观点」。"""

    calls: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    token_in: int = 0
    token_out: int = 0
    cost_micros: int | None = 0

    def add_usage(self, usage) -> None:
        self.token_in += usage.input_tokens
        self.token_out += usage.output_tokens
        if usage.cost_micros is None:
            # 无法计价与免费是两种事实：出现无法计价的调用，总额标为不可知
            self.cost_micros = None
        elif self.cost_micros is not None:
            self.cost_micros += usage.cost_micros


def extract_video_claims(
    video: VideoRecord,
    text: str,
    chunks: list[TranscriptChunk],
    *,
    chat: Callable | None = None,
    model: str,
) -> ExtractedVideo | None:
    """抽取一个视频的全部观点；某个块无法挽救时返回 None（不写缓存）。

    ``text`` 必须是去换行后的规范转录；``chunks`` 由调用方按指纹流程切好。
    ``chat`` 可注入替身（测试/演练），缺省走模型网关。
    """
    chat = chat or llm.chat
    product = ExtractedVideo()
    seen: set[tuple[str, int]] = set()
    validated_at = _validated_now()

    for chunk in chunks:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt(video, chunk)},
        ]
        try:
            result = chat(messages)
            product.add_usage(result.usage)
            parsed = parse_json_array(result.text)
            if parsed is None:
                repair = chat(
                    [
                        *messages,
                        {"role": "assistant", "content": result.text},
                        {"role": "user", "content": _REPAIR_INSTRUCTION},
                    ]
                )
                product.add_usage(repair.usage)
                parsed = parse_json_array(repair.text)
        except Exception:
            # 网关/HTTP/解析失败：该视频不写缓存，下次运行自动重试
            return None
        if parsed is None:
            return None
        validated = validate_llm_claims(parsed, video, text, model, validated_at)
        for call in validated.calls:
            key = (call.bv, call.quote_start)
            if key in seen:
                continue
            seen.add(key)
            product.calls.append(call)
        product.rejected.extend(validated.rejected)

    return product


def _validated_now() -> str:
    from django.utils import timezone

    return timezone.now().isoformat()
