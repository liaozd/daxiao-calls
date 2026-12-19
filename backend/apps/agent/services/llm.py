"""模型网关。

这里只做三件事：配置校验、确定性解码、把用量与成本规整成运行记录要的形状。
不提供任何「没配凭据就退回假数据」的路径 —— 凭据缺失是运维问题，必须显式失败。
"""

import os
from dataclasses import dataclass, field
from typing import Any

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import litellm
from django.conf import settings

litellm.suppress_debug_info = True


class LLMNotConfigured(RuntimeError):
    pass


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    # None 表示「无法计价」，与 0（已知免费）是两种不同事实，不得混用
    cost_micros: int | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class ToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass
class ChatResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    finish_reason: str = ""


@dataclass
class EmbedResult:
    vectors: list[list[float]]
    usage: Usage = field(default_factory=Usage)
    model: str = ""


def _cfg() -> dict[str, Any]:
    return settings.LLM


def missing_chat_keys() -> list[str]:
    """对话模型凭据缺了哪几项；空列表表示已配齐。

    网关、``doctor`` 与匿名提问的入口状态读的是同一份判定，不各写一遍。
    """
    return [k for k in ("base_url", "api_key", "model") if not _cfg().get(k)]


def chat_configured() -> bool:
    return not missing_chat_keys()


def ensure_configured() -> None:
    missing = missing_chat_keys()
    if missing:
        raise LLMNotConfigured(
            "LLM 未配置，缺少 " + ", ".join(f"LLM_{m.upper()}" for m in missing) + "。"
            " 本项目不做静默降级：宁可失败，也不产出无法归因的数据。"
        )


def _base_kwargs() -> dict[str, Any]:
    cfg = _cfg()
    return {
        "api_base": cfg["base_url"],
        "api_key": cfg["api_key"],
        # 确定性解码是可归因与可比对的前提
        "temperature": cfg["temperature"],
        "seed": cfg["seed"],
    }


def _usage_of(response, model: str) -> Usage:
    usage = getattr(response, "usage", None)
    tokens_in = int(getattr(usage, "prompt_tokens", 0) or 0)
    tokens_out = int(getattr(usage, "completion_tokens", 0) or 0)
    cost = _cost_of(response, model, tokens_in, tokens_out)
    return Usage(input_tokens=tokens_in, output_tokens=tokens_out, cost_micros=cost)


def _cost_of(response, model: str, tokens_in: int, tokens_out: int) -> int | None:
    """成本不可知时返回 None，而不是伪装成 0。"""
    try:
        cost = litellm.cost_calculator(
            completion_response=response,
            model=model,
            prompt_tokens=tokens_in,
            completion_tokens=tokens_out,
        )
    except Exception:
        return None
    if cost is None:
        return None
    try:
        return round(float(cost) * 1_000_000)
    except (TypeError, ValueError):
        return None


def chat(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict] | None = None,
    model: str | None = None,
) -> ChatResult:
    ensure_configured()
    chosen = model or _cfg()["model"]
    kwargs = _base_kwargs() | {"model": chosen, "messages": messages}
    if tools:
        kwargs["tools"] = tools

    response = litellm.completion(**kwargs)
    choice = response.choices[0]
    message = choice.message

    calls: list[ToolCall] = []
    for call in getattr(message, "tool_calls", None) or []:
        fn = call.function
        calls.append(
            ToolCall(call_id=call.id or "", name=fn.name or "", arguments=fn.arguments or "")
        )

    return ChatResult(
        text=message.content or "",
        tool_calls=calls,
        usage=_usage_of(response, chosen),
        model=getattr(response, "model", "") or chosen,
        finish_reason=choice.finish_reason or "",
    )


def embed(texts: list[str], *, model: str | None = None) -> EmbedResult:
    ensure_configured()
    cfg = _cfg()
    embedding_model = model or cfg["embedding_model"]
    if not embedding_model:
        raise LLMNotConfigured("LLM 未配置，缺少 LLM_EMBEDDING_MODEL。")

    response = litellm.embedding(
        model=embedding_model,
        input=texts,
        api_base=cfg["base_url"],
        api_key=cfg["api_key"],
        dimensions=cfg["embedding_dimensions"],
    )
    vectors = [item["embedding"] for item in response.data]
    expected = cfg["embedding_dimensions"]
    for vector in vectors:
        if len(vector) != expected:
            raise ValueError(f"嵌入维度不符：期望 {expected}，实得 {len(vector)}")

    usage = getattr(response, "usage", None)
    tokens_in = int(getattr(usage, "prompt_tokens", 0) or 0)
    return EmbedResult(
        vectors=vectors,
        usage=Usage(input_tokens=tokens_in, output_tokens=0),
        model=embedding_model,
    )
