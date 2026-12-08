"""可观测性映射（specs/run-projection「标准化追踪导出」「内容采集门控」「每运行成本归集」）。

事件日志是唯一事实来源，追踪只是它的第二个消费者。这里负责把 RunEvent 翻译成
OpenTelemetry GenAI 语义约定的 span 属性，业务专有信息一律进 daxiao.* 命名空间，
不占用标准字段。

语义约定截至 2026-11 仍是 Development 状态且改过名（gen_ai.system → gen_ai.provider.name），
因此版本必须显式记录在导出里，便于日后核对字段是否漂移。
"""

from dataclasses import dataclass, field
from enum import StrEnum

SEMCONV_VERSION_DEFAULT = "genai-0.1.0"
NAMESPACE_DEFAULT = "daxiao"

# 三类操作，对应 GenAI 语义约定的 invoke_agent / chat / execute_tool
OPERATION_INVOKE_AGENT = "invoke_agent"
OPERATION_CHAT = "chat"
OPERATION_EXECUTE_TOOL = "execute_tool"

SPAN_KIND_INTERNAL = "INTERNAL"
SPAN_KIND_CLIENT = "CLIENT"


class CaptureMode(StrEnum):
    """对应 OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT 的取值。"""

    NO_CONTENT = "NO_CONTENT"
    SPAN_ONLY = "SPAN_ONLY"
    EVENT_ONLY = "EVENT_ONLY"
    SPAN_AND_EVENT = "SPAN_AND_EVENT"

    @classmethod
    def parse(cls, raw: str | None) -> "CaptureMode":
        if not raw:
            return cls.NO_CONTENT
        try:
            return cls(raw.strip().upper())
        except ValueError:
            # 无法识别的取值按最保守处理：宁可少采集，不可泄漏
            return cls.NO_CONTENT

    @property
    def includes_span_content(self) -> bool:
        return self in (CaptureMode.SPAN_ONLY, CaptureMode.SPAN_AND_EVENT)


# payload 中可能含语料原文或提示词的键，未开启采集时一律不出现在 span 上
CONTENT_KEYS = frozenset(
    {
        "quote",
        "corrected",
        "text",
        "preview",
        "prompt",
        "messages",
        "answer",
        "question",
        "detail",
        "raw",
        "content",
        "summary",
    }
)
# 即使开启采集也永远脱敏的键
ALWAYS_REDACT = frozenset({"api_key", "password", "token", "secret", "authorization", "cookie"})

REDACTED = "[已脱敏]"
OMITTED = "[未采集内容]"


def redact_payload(
    payload: dict,
    *,
    mode: CaptureMode,
    extra_sensitive: frozenset[str] = frozenset(),
) -> dict:
    """按采集门控过滤 payload。

    未开启内容采集时，内容类字段被替换为占位而不是删除 —— 保留键名能让追踪里
    仍看得出「这里本来有内容」，而不是让人误以为该字段不存在。
    """
    sensitive = ALWAYS_REDACT | extra_sensitive
    out: dict = {}
    for key, value in payload.items():
        lowered = key.lower()
        if lowered in sensitive:
            out[key] = REDACTED
            continue
        if lowered in CONTENT_KEYS:
            if mode.includes_span_content:
                out[key] = value
            else:
                out[key] = OMITTED
            continue
        if isinstance(value, dict):
            out[key] = redact_payload(value, mode=mode, extra_sensitive=extra_sensitive)
        else:
            out[key] = value
    return out


def span_name_for(event_kind: str, payload: dict) -> tuple[str, str]:
    """返回 (span 名, span kind)。

    span 名按语义约定用操作名；工具执行带上工具名以便在追踪里直接定位。
    """
    if event_kind == "tool_call":
        tool = payload.get("tool") or "unknown"
        return f"{OPERATION_EXECUTE_TOOL} {tool}", SPAN_KIND_INTERNAL
    if event_kind == "tool_result":
        tool = payload.get("tool") or "unknown"
        return f"{OPERATION_EXECUTE_TOOL} {tool}", SPAN_KIND_INTERNAL
    if event_kind in {"stage_start", "stage_end"}:
        stage = payload.get("stage") or "agent"
        return f"{OPERATION_INVOKE_AGENT} {stage}", SPAN_KIND_INTERNAL
    return f"{OPERATION_CHAT} {event_kind}", SPAN_KIND_CLIENT


def event_attributes(
    event_kind: str,
    payload: dict,
    *,
    run_id: int,
    seq: int,
    stage: str,
    conversation_id: str,
    provider: str = "",
    model: str = "",
    capture_mode: CaptureMode = CaptureMode.NO_CONTENT,
    namespace: str = NAMESPACE_DEFAULT,
) -> dict:
    """把一个事件翻译成 span 属性：标准字段走 gen_ai.*，业务字段走 daxiao.*。"""
    name, kind = span_name_for(event_kind, payload)
    attrs: dict = {
        "gen_ai.operation.name": (
            OPERATION_EXECUTE_TOOL
            if event_kind.startswith("tool_")
            else OPERATION_INVOKE_AGENT
            if event_kind.startswith("stage_")
            else OPERATION_CHAT
        ),
        "gen_ai.conversation.id": conversation_id,
        "gen_ai.agent.name": stage,
        f"{namespace}.run_id": run_id,
        # seq 是三路消费共用的顺序基准，导出时必须带上，否则追踪无法与回放对齐
        f"{namespace}.event_seq": seq,
        f"{namespace}.event_kind": event_kind,
        f"{namespace}.span_kind": kind,
        f"{namespace}.span_name": name,
    }
    if provider:
        attrs["gen_ai.provider.name"] = provider
    if model:
        attrs["gen_ai.request.model"] = model

    tool_name = payload.get("tool")
    if tool_name:
        attrs["gen_ai.tool.name"] = tool_name
    tool_call_id = payload.get("call_id")
    if tool_call_id:
        attrs["gen_ai.tool.call.id"] = tool_call_id

    tokens_in = payload.get("input_tokens")
    if tokens_in is not None:
        attrs["gen_ai.usage.input_tokens"] = tokens_in
    tokens_out = payload.get("output_tokens")
    if tokens_out is not None:
        attrs["gen_ai.usage.output_tokens"] = tokens_out

    error_type = payload.get("error_type")
    if error_type:
        attrs["error.type"] = error_type

    for key, value in redact_payload(payload, mode=capture_mode).items():
        attrs[f"{namespace}.{key}"] = value
    return attrs


def evaluation_attributes(
    *,
    name: str,
    score_value: float | None = None,
    score_label: str | None = None,
    explanation: str | None = None,
) -> dict:
    """评测结果按语义约定写回追踪，使质量指标与运行链路在同一处可查。"""
    attrs = {"gen_ai.evaluation.name": name}
    if score_value is not None:
        attrs["gen_ai.evaluation.score.value"] = score_value
    if score_label is not None:
        attrs["gen_ai.evaluation.score.label"] = score_label
    if explanation is not None:
        attrs["gen_ai.evaluation.explanation"] = explanation
    return attrs


@dataclass
class CostLedger:
    """一次运行的成本归集。

    覆盖该运行的全部模型调用 —— 包括格式纠正重试与上下文压缩产生的额外调用。
    漏记这些会让「压缩省了 token」看起来成立，而实际总成本可能更高。
    """

    token_in: int = 0
    token_out: int = 0
    cost_micros: int | None = 0
    calls: int = 0
    unknown_cost_calls: int = 0
    by_purpose: dict = field(default_factory=dict)

    def record(
        self,
        *,
        tokens_in: int,
        tokens_out: int,
        cost_micros: int | None,
        purpose: str = "default",
    ) -> None:
        self.calls += 1
        self.token_in += tokens_in
        self.token_out += tokens_out
        bucket = self.by_purpose.setdefault(
            purpose, {"calls": 0, "token_in": 0, "token_out": 0, "cost_micros": 0}
        )
        bucket["calls"] += 1
        bucket["token_in"] += tokens_in
        bucket["token_out"] += tokens_out

        if cost_micros is None:
            # 无法计价与免费是两种事实：标记出来，但不把总额清零
            self.unknown_cost_calls += 1
        else:
            bucket["cost_micros"] += cost_micros
            self.cost_micros = (self.cost_micros or 0) + cost_micros

    @property
    def cost_is_partial(self) -> bool:
        return self.unknown_cost_calls > 0

    def as_dict(self) -> dict:
        return {
            "token_in": self.token_in,
            "token_out": self.token_out,
            "cost_micros": self.cost_micros,
            "cost_is_partial": self.cost_is_partial,
            "calls": self.calls,
            "unknown_cost_calls": self.unknown_cost_calls,
            "by_purpose": self.by_purpose,
        }


def aggregate_costs(rows: list[dict]) -> dict:
    """按归属者与时间区间聚合。cost_micros 为 None 的运行不计入总额但计入笔数。"""
    total_micros = 0
    priced = 0
    unpriced = 0
    for row in rows:
        cost = row.get("cost_micros")
        if cost is None:
            unpriced += 1
        else:
            total_micros += cost
            priced += 1
    return {
        "runs": len(rows),
        "cost_micros": total_micros,
        "priced_runs": priced,
        "unpriced_runs": unpriced,
    }
