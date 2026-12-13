"""工具集与三段流水线（task 4.4）。

每次工具调用固定走三段：执行前把关（许可与预算）→ 执行（带超时熔断）→
执行后处理（结果外置）。三段各自留事件，被拒的尝试也要留痕 —— 日志里不允许
出现「调用了但没有任何记录」的空洞。

两条纪律：

* **原文不进状态**。工具结果超过内联上限时全文落 `SpilledResult`，上下文只带
  首尾预览与 `ref`；需要原文时按 ref 取回，取回的内容同样不写回执行状态。
* **数字由代码算**。行情工具自己算「有没有触及某个点位」，模型只负责读结论。
"""

import json
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from django.conf import settings
from django.db import connections

from apps.agent.models import Run, RunEvent, SpilledResult
from apps.agent.services import budget as budget_module
from apps.agent.services import context as context_module
from apps.agent.services import market_evidence
from apps.agent.services.budget import Budget, BudgetExceeded
from apps.kb.models import Chunk, IndexBar
from apps.kb.services import retrieval

TOOL_SEARCH = "search_corpus"
TOOL_READ = "read_context"
TOOL_MARKET = "query_market"
TOOL_MARKET_CHANGE = "market_change"

# 许可把关：角色只能调自己职责内的工具。判断链路的两类证据都由取证角色拿：
# 语料原话与行情数字（specs/evidence-judgment「取证覆盖语料与行情」）；
# 校验角色用行情工具核对答案里的数字；作答者不取证（证据由取证角色给），
# 越权调用一律拒绝并留痕。
ROLE_TOOLS: dict[str, frozenset[str]] = {
    "router": frozenset(),
    "specialist": frozenset({TOOL_SEARCH, TOOL_READ, TOOL_MARKET, TOOL_MARKET_CHANGE}),
    "answerer": frozenset({TOOL_READ}),
    "gate": frozenset({TOOL_READ, TOOL_MARKET}),
    "verifier": frozenset({TOOL_READ, TOOL_MARKET, TOOL_MARKET_CHANGE}),
}


@dataclass(frozen=True)
class ToolContext:
    run_id: int
    role: str
    preview_chars: int = 160


@dataclass
class ToolResult:
    """工具返回值：text 给模型看，data 给后续阶段（准入、校验）用。"""

    text: str
    data: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Callable[[dict, "ToolContext"], "ToolResult"]
    # 取回原文的工具例外：把取回结果再外置一次等于没取到，
    # 这次调用的成本由下一轮请求的输入预算与压缩层（4.7）拦，不靠外置拦。
    spill_exempt: bool = False

    def as_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# ------------------------------------------------------------------ 工具实现


def _search_corpus(args: dict, ctx: ToolContext) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return ToolResult("query 不能为空。")

    scope: dict[str, Any] = {}
    if args.get("external_id"):
        scope["external_id"] = str(args["external_id"])
    if args.get("date_from"):
        scope["date_from"] = str(args["date_from"])
    if args.get("date_to"):
        scope["date_to"] = str(args["date_to"])

    results = retrieval.search(query, **scope)
    ranked = results.ranked()
    data: dict[str, Any] = {
        "hits": [],
        "vector_available": results.vector[0],
        "vector_note": results.vector[1],
        "low_relevance": len(results.outcome.low_relevance),
    }
    if not ranked:
        note = "" if results.vector[0] else f"（{results.vector[1]}）"
        return ToolResult(f"未找到与「{query}」相关的片段{note}。", data)

    hits: list[dict] = []
    lines = []
    for index, (hit, fused) in enumerate(ranked, start=1):
        ref = f"chunk:{hit.chunk_id}"
        # 状态里只留预览与 ref：全文进状态会让检查点按召回量级膨胀
        hits.append(
            {
                "ref": ref,
                "chunk_id": hit.chunk_id,
                "preview": hit.text[: ctx.preview_chars],
                "chars": len(hit.text),
                "locator": hit.locator,
                "external_id": hit.external_id,
                "title": hit.title,
                "published_at": hit.published_at.isoformat() if hit.published_at else None,
                "score": fused.score,
                "channels": list(fused.channels),
            }
        )
        lines.append(
            f"[{index}] ref={ref} bv={hit.external_id} "
            f"date={hit.published_at or '未知'} channels={'+'.join(fused.channels)}"
        )
        lines.append(hit.text)
    data["hits"] = hits
    return ToolResult("\n".join(lines), data)


def _read_context(args: dict, ctx: ToolContext) -> ToolResult:
    ref = str(args.get("ref") or "").strip()
    kind, _, ident = ref.partition(":")
    if kind == "chunk" and ident.isdigit():
        chunk = Chunk.objects.filter(pk=int(ident)).first()
        if chunk is None:
            return ToolResult(f"{ref} 不存在。")
        return ToolResult(chunk.text, {"chunk_id": chunk.pk, "locator": chunk.locator})
    if kind == "spill":
        spill = SpilledResult.objects.filter(run_id=ctx.run_id, ref=ref).first()
        if spill is None:
            return ToolResult(f"{ref} 不存在或不属于本次运行。")
        return ToolResult(spill.text, {"ref": ref})
    return ToolResult(f"无法识别的 ref：{ref}（应为 chunk:<id> 或 spill:<ref>）。")


def _query_market(args: dict, ctx: ToolContext) -> ToolResult:
    date_from = str(args.get("date_from") or "").strip()
    date_to = str(args.get("date_to") or "").strip()
    if not (date_from and date_to):
        return ToolResult("date_from 与 date_to 都要给（YYYY-MM-DD）。")

    bars = list(IndexBar.objects.filter(date__gte=date_from, date__lte=date_to).order_by("date"))
    if not bars:
        return ToolResult(f"{date_from} 至 {date_to} 没有行情数据。", {"bars": 0})

    highest = max(bar.high for bar in bars)
    lowest = min(bar.low for bar in bars)
    lines = [
        f"区间 {bars[0].date} 至 {bars[-1].date} 共 {len(bars)} 个交易日。",
        f"首日收盘 {bars[0].close}，末日收盘 {bars[-1].close}。",
        f"区间最高 {highest}，区间最低 {lowest}。",
    ]
    data: dict[str, Any] = {
        "bars": len(bars),
        "first_close": str(bars[0].close),
        "last_close": str(bars[-1].close),
        "high": str(highest),
        "low": str(lowest),
    }

    level = args.get("level")
    if level is not None:
        try:
            point = float(level)
        except (TypeError, ValueError):
            return ToolResult(f"level 不是数字：{level!r}。")
        # 触及判定由代码给出：当日最低 ≤ 点位 ≤ 当日最高即视为触及
        touched = [bar.date.isoformat() for bar in bars if bar.low <= point <= bar.high]
        lines.append(
            f"点位 {point:g} 是否被触及：{'是' if touched else '否'}"
            f"（判定口径：当日最低 ≤ 点位 ≤ 当日最高）。"
        )
        if touched:
            lines.append(f"首次触及日期 {touched[0]}，共 {len(touched)} 个交易日触及。")
        data["touched"] = bool(touched)
        data["first_touch"] = touched[0] if touched else None
    return ToolResult("\n".join(lines), data)


def _market_change(args: dict, ctx: ToolContext) -> ToolResult:
    """区间涨跌由代码计算（specs/evidence-judgment「取证覆盖语料与行情」）：
    「后来涨了多少」在作答前就有系统算出的数字，模型只读结论。"""
    raw = str(args.get("date") or "").strip()
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return ToolResult(f"date 不是合法日期：{raw!r}（应为 YYYY-MM-DD）。")
    try:
        trading_days = int(args.get("trading_days"))
    except (TypeError, ValueError):
        return ToolResult("trading_days 必须是整数。")
    if trading_days <= 0:
        return ToolResult("trading_days 必须为正整数。")

    bars = list(IndexBar.objects.order_by("date"))
    result = market_evidence.market_change(bars, day=day, trading_days=trading_days)
    if result["status"] == "unverifiable":
        return ToolResult(f"无法计算：{result['reason']}。", result)
    if result["status"] == "immature":
        return ToolResult(
            f"自 {result['baseline_date']}（收盘 {result['baseline_close']}）起不足 "
            f"{trading_days} 个交易日（现有 {result['available']} 个），尚未到期。",
            result,
        )
    direction_text = {
        "up": "上涨", "down": "下跌", "flat": "持平",
    }[result["direction"]]
    lines = [
        f"基准 {result['baseline_date']} 收盘 {result['baseline_close']}，"
        f"{trading_days} 个交易日后（{result['end_date']}）收盘 {result['end_close']}。",
        f"区间涨跌 {result['change_percent']:+g}%（{direction_text}）。",
    ]
    return ToolResult("\n".join(lines), result)


def build_registry() -> dict[str, ToolSpec]:
    return {
        TOOL_SEARCH: ToolSpec(
            name=TOOL_SEARCH,
            description="在观点语料中检索证据片段，返回逐字原文与 ref。",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索用的自然语言问法"},
                    "external_id": {"type": "string", "description": "限定某个视频编号（BV 号）"},
                    "date_from": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
                    "date_to": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
                },
                "required": ["query"],
            },
            handler=_search_corpus,
        ),
        TOOL_READ: ToolSpec(
            name=TOOL_READ,
            description="按 ref 取回原文全文（chunk:<id> 或 spill:<ref>）。",
            parameters={
                "type": "object",
                "properties": {"ref": {"type": "string", "description": "检索结果给出的 ref"}},
                "required": ["ref"],
            },
            handler=_read_context,
            spill_exempt=True,
        ),
    TOOL_MARKET: ToolSpec(
        name=TOOL_MARKET,
        description="查询指数行情区间，并可判定某个点位是否被触及（由代码计算）。",
        parameters={
            "type": "object",
            "properties": {
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "level": {"type": "number", "description": "要核对的点位，可省略"},
            },
            "required": ["date_from", "date_to"],
        },
        handler=_query_market,
    ),
    TOOL_MARKET_CHANGE: ToolSpec(
        name=TOOL_MARKET_CHANGE,
        description="计算某日期起 N 个交易日的指数涨跌（由代码计算，基准取当日或其前最近交易日）。",
        parameters={
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "起点日期 YYYY-MM-DD"},
                "trading_days": {"type": "integer", "description": "交易日窗口长度"},
            },
            "required": ["date", "trading_days"],
        },
        handler=_market_change,
    ),
}


# ------------------------------------------------------------------ 三段流水线


@dataclass
class ToolOutcome:
    name: str
    call_id: str
    # 交给模型的下一步观测：成功时是内联文本，被拒或超时时是原因说明
    observation: str
    data: dict = field(default_factory=dict)
    spilled: bool = False
    ref: str = ""
    denied: str = ""
    timed_out: bool = False
    error: str = ""


def _emit(run: Run, role: str, kind: str, payload: dict) -> None:
    RunEvent.append(run, role, kind, payload)


def _execute(spec: ToolSpec, args: dict, ctx: ToolContext) -> ToolResult:
    try:
        return spec.handler(args, ctx)
    finally:
        # 工具在自己的线程里跑，用的是另一条连接；不关会在线程池里攒连接
        connections.close_all()


def run_tool(
    spec: ToolSpec,
    args: dict,
    *,
    run: Run,
    ctx: ToolContext,
    call_id: str = "",
    budget: Budget | None = None,
    timeout_seconds: float = 30.0,
    max_inline_chars: int = 1200,
    preview_chars: int = 160,
) -> ToolOutcome:
    """跑一次工具调用的完整三段流程。

    任何一段失败都返回可继续的 outcome 而不是抛错：工具层的问题不该让整轮运行
    崩掉，模型拿到原因说明后可以换一种问法或以现有证据收尾。
    """
    call_id = call_id or uuid.uuid4().hex[:12]
    base = {"tool": spec.name, "call_id": call_id}

    # ---- 段一：执行前把关（许可 + 预算）
    _emit(run, ctx.role, RunEvent.Kind.TOOL_CALL, base | {"args": args})

    if spec.name not in ROLE_TOOLS.get(ctx.role, frozenset()):
        reason = f"角色 {ctx.role} 无权调用 {spec.name}"
        _emit(
            run,
            ctx.role,
            RunEvent.Kind.TOOL_DENIED,
            base | {"reason": reason, "gate": "permission"},
        )
        return ToolOutcome(spec.name, call_id, f"调用被拒：{reason}。", denied="permission")

    args_tokens = context_module.estimate_tokens(json.dumps(args, ensure_ascii=False))
    if budget is not None:
        try:
            budget.check_before_tool(args_tokens)
        except BudgetExceeded as exc:
            _emit(
                run,
                ctx.role,
                RunEvent.Kind.TOOL_DENIED,
                base | {"reason": exc.detail, "gate": "budget", "budget_kind": exc.kind.value},
            )
            return ToolOutcome(spec.name, call_id, f"调用被拒：{exc.detail}。", denied="budget")

    # ---- 段二：执行（带超时熔断）
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_execute, spec, args, ctx)
    try:
        result = future.result(timeout=timeout_seconds)
    except FuturesTimeout:
        executor.shutdown(wait=False, cancel_futures=True)
        _emit(
            run,
            ctx.role,
            RunEvent.Kind.TOOL_TIMEOUT,
            base | {"timeout_seconds": timeout_seconds, "error_type": "TimeoutError"},
        )
        return ToolOutcome(
            spec.name,
            call_id,
            f"{spec.name} 超过 {timeout_seconds:g} 秒未返回，已终止本次调用。",
            timed_out=True,
        )
    except Exception as exc:
        executor.shutdown(wait=False, cancel_futures=True)
        _emit(
            run,
            ctx.role,
            RunEvent.Kind.TOOL_RESULT,
            base | {"error_type": type(exc).__name__, "error": str(exc)[:200]},
        )
        return ToolOutcome(
            spec.name,
            call_id,
            f"{spec.name} 执行失败（{type(exc).__name__}）。",
            error=type(exc).__name__,
        )
    executor.shutdown(wait=False)

    # ---- 段三：执行后处理（外置 + 记账）
    ref = f"spill:{uuid.uuid4().hex[:12]}"
    if spec.spill_exempt:
        spilled = context_module.SpillResult(
            inline_text=result.text,
            spilled=False,
            stored_text=result.text,
            ref=ref,
            original_chars=len(result.text),
        )
    else:
        spilled = context_module.spill_result(
            result.text, ref=ref, max_inline_chars=max_inline_chars, preview_chars=preview_chars
        )
    if spilled.spilled:
        SpilledResult.objects.create(
            run=run, ref=ref, tool=spec.name, text=spilled.stored_text, chars=spilled.original_chars
        )
        _emit(run, ctx.role, RunEvent.Kind.SPILL, base | spilled.event_payload())

    # 结果不在这里记账：它随下一轮请求整段重发，那次请求按整段提示词记账，
    # 在这里再记一次就是重复计数；超预算由下一轮请求的把关拦下并留超限事件。

    _emit(
        run,
        ctx.role,
        RunEvent.Kind.TOOL_RESULT,
        base
        | {
            "chars": spilled.original_chars,
            "inline_chars": len(spilled.inline_text),
            "spilled": spilled.spilled,
            "ref": ref if spilled.spilled else "",
        },
    )
    return ToolOutcome(
        spec.name,
        call_id,
        spilled.inline_text,
        data=result.data,
        spilled=spilled.spilled,
        ref=ref if spilled.spilled else "",
    )


def budget_for(role: str) -> Budget | None:
    """按角色取预算；没有配置的角色（纯代码角色）不设预算。"""
    cfg = settings.HARNESS.get(role)
    if not cfg:
        return None
    return Budget(
        budget_module.BudgetSpec(
            max_requests=cfg["max_requests"],
            max_input_tokens=cfg["max_input_tokens"],
            wall_clock_seconds=float(settings.HARNESS["stage_wall_clock_seconds"]),
        )
    )
