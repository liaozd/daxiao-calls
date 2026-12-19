"""角色图骨架（task 4.2 / 4.3）。

五个角色按固定顺序串成一条图：路由 → 检索 → 作答 → 准入 → 校验。本步只搭骨架：
准入与校验是直通桩（由第 5 组填充），工具三段流水线（4.4）、预算（4.5）、
上下文外置（4.6）与压缩（4.7）都还没接进来。

两处结构约定：

* **每个角色自己落阶段起止事件**。阶段边界是运行记录的一部分，不是事后补的日志 ——
  事后补的顺序无法与检查点对齐，而界面回放、审计与追踪导出都以 seq 为准。
* **模型与检索都可注入**。图本身不该依赖凭据才能验证：没有凭据时 `llm.chat`
  会直接抛错，用替身才能把「阶段顺序」与「模型质量」分开验。

检查点用 `Run.thread_id` 作线程标识，因此一次运行与一条检查点线程一一对应，
中断后凭同一个 thread_id 就能续跑（4.9）。

路由（4.3）：确定性门优先，只有规则判不出时才问模型；裁决失败或超时一律回退到
检索路径并留降级记录，整轮运行不因此失败。判定为「语料未收录」的问题在这里就
产出拒答，不进检索与作答。
"""

import atexit
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import date
from typing import TypedDict

from django.conf import settings
from django.utils import timezone
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from apps.agent.models import ModelCallRecord, Run, RunEvent, SpilledResult
from apps.agent.services import (
    context,
    contracts,
    framing,
    grounding,
    llm,
    market_evidence,
    persona_gate,
    policy_gate,
    prompts,
    refusal,
    router,
    run_fingerprint,
    semantic_label,
    tools,
    tracing,
    verdict_wording,
)
from apps.agent.services.budget import Budget, BudgetExceeded
from apps.agent.services.observability import CostLedger, collect_run_costs
from apps.kb.models import Chunk, IndexBar


# 状态必须能被检查点序列化：只放 jsonb 能存的原生类型
class RunState(TypedDict, total=False):
    run_id: int
    question: str
    mode: str
    route: str
    route_reason: str
    route_degraded: bool
    asked_model: bool
    refusal_kind: str
    refusal_reason: str
    hits: list[dict]
    # 取证角色交出的模型成帧断言（specs/evidence-judgment「断言成帧」）
    claims: list[dict]
    # 核对阶段的逐条裁定：纯代码产出，先于作答进入上下文。
    # 校验角色自己的对账结果仍用 checks，两者是不同阶段的事实
    verdicts: list[dict]
    citations: list[dict]
    checks: list[dict]
    retrieval_notes: str
    answer: str
    model: str
    gate_passed: bool
    verified: bool
    persona_applied: bool
    # 修订回边（specs/answer-grounding「闸门反馈修订」）：当前作答轮次（默认 1）、
    # 本轮闸门收集到的触发项、以及上一轮触发项（给修订稿的回灌依据）
    answer_attempt: int
    revision_triggers: list[dict]
    last_triggers: list[dict]

_CHECKPOINTERS: dict[str, PostgresSaver] = {}


def checkpoint_conninfo() -> str:
    """检查点用独立连接池，DSN 从 Django 的库配置拼出来。

    不能直接用 `connection.get_connection_params()`：里面带 Django 专有的
    `cursor_factory` / `context`，conninfo 不认。
    """
    db = settings.DATABASES["default"]
    params = {
        "dbname": db.get("NAME"),
        "user": db.get("USER") or None,
        "password": db.get("PASSWORD") or None,
        "host": db.get("HOST") or None,
        "port": db.get("PORT") or None,
        **db.get("OPTIONS", {}),
    }
    return make_conninfo(**{key: value for key, value in params.items() if value})


def make_checkpointer() -> PostgresSaver:
    """进程内按 DSN 缓存：连接池不能每次调用都新建。"""
    conninfo = checkpoint_conninfo()
    saver = _CHECKPOINTERS.get(conninfo)
    if saver is None:
        pool = ConnectionPool(
            conninfo,
            min_size=1,
            max_size=4,
            open=True,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
        saver = PostgresSaver(pool)
        # 建表与迁移由 langgraph 自己管，不进 Django migrations
        saver.setup()
        _CHECKPOINTERS[conninfo] = saver
    return saver


def close_checkpointers() -> None:
    """关掉本进程开过的全部连接池。

    长驻进程（Celery / Channels）靠 atexit 收尾；测试里另有夹具显式调用，
    否则残留连接会挡住测试库的销毁。
    """
    for conninfo, saver in list(_CHECKPOINTERS.items()):
        saver.conn.close()
        del _CHECKPOINTERS[conninfo]


atexit.register(close_checkpointers)


def _emit(run_id: int, stage: str, kind: str, payload: dict) -> RunEvent:
    return RunEvent.append(Run.objects.get(pk=run_id), stage, kind, payload)


def _node(stage: str, fn, **deps):
    """包一层：进入落 stage_start，离开落 stage_end，异常也留痕后照旧抛出。

    事件带 attempt（当前作答轮次，默认 1）：修订让同一阶段经过多次，
    聚合视图按它折叠、展开视图按它展开，回放据此区分首稿与修订稿。
    """

    def wrapped(state: RunState) -> dict:
        attempt = int(state.get("answer_attempt") or 1)
        _emit(
            state["run_id"], stage, RunEvent.Kind.STAGE_START,
            {"stage": stage, "attempt": attempt},
        )
        try:
            update, extra = fn(state, **deps)
        except Exception as exc:
            _emit(
                state["run_id"],
                stage,
                RunEvent.Kind.STAGE_END,
                {"stage": stage, "attempt": attempt, "error_type": type(exc).__name__},
            )
            raise
        _emit(
            state["run_id"], stage, RunEvent.Kind.STAGE_END,
            {"stage": stage, "attempt": attempt, **extra},
        )
        return update

    return wrapped


# ------------------------------------------------------------------ 路由


def model_adjudicator(
    *, chat, ledger: CostLedger, timeout_seconds: float, run_id: int | None = None
):
    """把模型裁决包成 `router.decide` 认得的注入点。

    超时用线程池放弃等待：调用本身杀不掉，但路由不再等它 —— 裁决只做分类，
    等不到就按回退处理，比让整轮运行挂住好。放弃与失败的调用照旧计入成本归集
    （标为无法计价），否则「超时回退」看起来省了钱，实际花的钱没记账。
    """

    def adjudicate(question: str) -> str | None:
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(chat, prompts.messages("router", question))
        try:
            result = future.result(timeout=timeout_seconds)
        except FuturesTimeout as exc:
            ledger.record(tokens_in=0, tokens_out=0, cost_micros=None, purpose="route_timeout")
            raise TimeoutError(f"路由裁决超过 {timeout_seconds:g} 秒") from exc
        except Exception:
            ledger.record(tokens_in=0, tokens_out=0, cost_micros=None, purpose="route_failed")
            raise
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        if run_id is None:
            ledger.record(
                tokens_in=result.usage.input_tokens,
                tokens_out=result.usage.output_tokens,
                cost_micros=result.usage.cost_micros,
                purpose="route",
            )
        else:
            _chat(
                run_id,
                "router",
                "route",
                prompts.messages("router", question),
                chat=lambda _messages, **kw: result,
                ledger=ledger,
            )
        payload, _ = contracts.parse_object(result.text)
        route = payload.get("route") if payload else None
        return route if isinstance(route, str) else None

    return adjudicate


def _refusal_for(decision: router.RouteDecision, question: str) -> refusal.Refusal:
    if decision.gate == "platform_forecast":
        return refusal.out_of_scope(reason=decision.reason)
    return refusal.not_covered(scope="观点语料与行情数据", query=question or "（空问题）")


def _router(
    state: RunState, *, adjudicate, chat, ledger: CostLedger, timeout_seconds: float
) -> tuple[dict, dict]:
    if adjudicate is None:
        # 裁决器在这里才建：调用事件要能归到这次运行上
        adjudicate = model_adjudicator(
            chat=chat, ledger=ledger, timeout_seconds=timeout_seconds, run_id=state["run_id"]
        )
    decision = router.decide(state["question"], adjudicate=adjudicate)
    update = {
        "route": decision.route.value,
        "route_reason": decision.reason,
        "route_degraded": decision.degraded,
        "asked_model": decision.asked_model,
    }
    if decision.refuses:
        # 未收录类问题在这里就结束：进检索只会召回一堆无关内容再解释为什么无关
        decided = _refusal_for(decision, state["question"])
        update["refusal_kind"] = decided.kind.value
        update["refusal_reason"] = decided.message
        _emit(state["run_id"], "router", RunEvent.Kind.REFUSAL, decided.as_payload())

    payload = decision.as_payload() | {
        "asked_model": decision.asked_model,
        "cost": ledger.as_dict(),
    }
    return update, payload


def _after_router(state: RunState) -> str:
    return "refuse" if state.get("route") == router.Route.NONE.value else "retrieve"


def _after_specialist(state: RunState) -> str:
    """检索角色自己就能判定「这轮没法继续」：没必要再让作答者对着空证据编一段。

    有断言线索（提问含区间内点位，或取证角色交出了成帧断言）时先进核对：
    判断必须先于作答，核对结果是作答的输入而不是事后过滤器。
    """
    if state.get("refusal_kind"):
        return "refuse"
    if state.get("claims") or framing.rule_candidates(state.get("question") or ""):
        return "adjudicate"
    return "answer"


# ------------------------------------------------------------------ 核对（specs/evidence-judgment）


def _check_for(frame: dict, bars: list) -> dict:
    """一条断言的确定性核对：裁定只由计算给出，模型不能改写。"""
    claim_date = date.fromisoformat(frame["date"]) if frame["date"] else None
    if frame["level"] is not None:
        return market_evidence.level_touch(bars, level=frame["level"], claim_date=claim_date)
    if frame["direction"]:
        return market_evidence.direction_check(
            bars, direction=frame["direction"], claim_date=claim_date
        )
    return {
        "kind": "none",
        "verdict": market_evidence.Verdict.UNVERIFIABLE.value,
        "reason": "断言既无点位也无方向，无从核对",
        "caliber": "",
        "windows": [],
    }


def _adjudicate(state: RunState) -> tuple[dict, dict]:
    """核对角色：成帧 → 逐条计算 → 裁定，全部由代码完成，不调模型。

    与 gate 同类的纯代码角色：不设预算、不消耗模型调用。成帧整条落日志，
    回放能看出「系统认为要核对什么、依据哪条规则」。
    """
    run_id = state["run_id"]
    resolve = _source_resolver(run_id)
    frames = framing.merge(
        state["question"], state.get("hits") or [], state.get("claims") or [], resolve=resolve
    )
    for frame in frames:
        _emit(run_id, "adjudicate", RunEvent.Kind.CLAIM_FRAME, frame.as_payload())

    bars = list(IndexBar.objects.order_by("date"))
    verdicts: list[dict] = []
    for frame in frames:
        result = _check_for(frame.as_payload(), bars)
        payload = {
            "claim": frame.quote,
            "ref": frame.ref,
            "bv": frame.bv,
            "claim_date": frame.date,
            "date_source": frame.date_source,
            "date_note": frame.date_note,
            **result,
        }
        _emit(run_id, "adjudicate", RunEvent.Kind.CHECK, payload)
        verdicts.append(payload)

    counts = Counter(v["verdict"] for v in verdicts)
    return (
        {"verdicts": verdicts},
        {
            "claims": len(frames),
            "checks": len(verdicts),
            **{
                name: counts.get(name, 0)
                for name in ("fulfilled", "unfulfilled", "immature", "unverifiable")
            },
        },
    )


# ------------------------------------------------------------------ 角色


def _tool_context(run_id: int, role: str) -> tools.ToolContext:
    return tools.ToolContext(
        run_id=run_id, role=role, preview_chars=int(settings.HARNESS["spill_preview_chars"])
    )


def _tool_kwargs() -> dict:
    return {
        "timeout_seconds": float(settings.HARNESS["tool_timeout_seconds"]),
        "max_inline_chars": int(settings.HARNESS["spill_max_inline_chars"]),
        "preview_chars": int(settings.HARNESS["spill_preview_chars"]),
    }


def _chat(
    run_id: int,
    stage: str,
    purpose: str,
    messages: list,
    *,
    chat,
    ledger: CostLedger,
    prompt_tokens: int | None = None,
    **kwargs,
):
    """发一次模型调用，用量同时落进事件日志与成本账。

    调用级事件是追踪的层级来源：只有阶段汇总就画不出「哪一次调用」，而格式自纠
    与压缩多花的那几次正是最该被看见的开销。
    """
    started_at = timezone.now()
    result = chat(messages, **kwargs)
    finished_at = timezone.now()
    ledger.record(
        tokens_in=result.usage.input_tokens,
        tokens_out=result.usage.output_tokens,
        cost_micros=result.usage.cost_micros,
        purpose=purpose,
    )
    event = _emit(
        run_id,
        stage,
        RunEvent.Kind.MODEL_CALL,
        {
            "purpose": purpose,
            "model": result.model,
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
            "cost_micros": result.usage.cost_micros,
            "prompt_tokens": prompt_tokens,
            "tool_calls": len(result.tool_calls or []),
            # 正文留在 ModelCallRecord（按本事件 seq 取回）：事件是观看者每条都
            # 会收到的推送正文，整段提示词进 payload 会让每次观看都重收一遍
            "output_chars": len(result.text or ""),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
        },
    )
    # 输入输出按 (run, seq) 与事件一对一留存：create 时刻对消息列表做快照，
    # 调用方（工具循环）后续原地追加不会回写成别的内容
    ModelCallRecord.objects.create(
        run_id=run_id,
        seq=event.seq,
        stage=stage,
        purpose=purpose,
        messages=json.loads(json.dumps(messages, ensure_ascii=False, default=str)),
        tools=list(kwargs.get("tools") or []),
        output_text=result.text or "",
        tool_calls=[
            {"call_id": call.call_id, "name": call.name, "arguments": call.arguments}
            for call in result.tool_calls or []
        ],
        finish_reason=result.finish_reason,
        model=result.model,
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
    )
    return result


def _assistant_tool_message(result) -> dict:
    return {
        "role": "assistant",
        "content": result.text or "",
        "tool_calls": [
            {
                "id": call.call_id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in result.tool_calls
        ],
    }


# ------------------------------------------------------------------ 上下文压缩（4.7）

_REF_RE = re.compile(r"(?:chunk|spill):[A-Za-z0-9]+")


def _digest(region: list) -> str:
    """确定性摘要：摘要角色不可用或产出无法解析时，压缩仍要发生。

    退回的不是「一段都没有」，而是保留定位符的省略说明 —— 定位符是后续逐字校验
    的抓手，丢了它们，压缩就从省 token 变成断链。
    """
    joined = "\n".join(str(m.get("content") or "") for m in region)
    refs = list(dict.fromkeys(_REF_RE.findall(joined)))
    return (
        f"（确定性压缩）省略 {len(region)} 条较早消息；"
        f"涉及定位符 {', '.join(refs) if refs else '无'}，需要原文时按 ref 取回。"
    )


def _summarizer(*, chat, ledger: CostLedger, run_id: int):
    """压缩由 condenser 角色做，但它不是不可得的前置条件。"""

    def summarize(region: list) -> str:
        history = "\n".join(
            f"[{m.get('role')}] {str(m.get('content') or '')[:600]}" for m in region
        )
        try:
            result = _chat(
                run_id,
                "condenser",
                "condense",
                prompts.messages("condenser", history),
                chat=chat,
                ledger=ledger,
            )
        except Exception:
            # 压缩角色不可用不是失败理由：退回确定性摘要，压缩照常发生
            ledger.record(
                tokens_in=0, tokens_out=0, cost_micros=None, purpose="condense_failed"
            )
            return _digest(region)
        payload, _ = contracts.parse_object(result.text)
        summary = payload.get("summary") if payload else None
        return summary.strip() if isinstance(summary, str) and summary.strip() else _digest(region)

    return summarize


def _compact(
    run_id: int,
    messages: list,
    *,
    trigger,
    chat,
    ledger: CostLedger,
    keep_recent: int,
) -> tuple[list, context.CompactionResult]:
    """压一次并留事件；原始事件日志不在此处被触碰。"""
    projected, outcome = context.condense(
        messages,
        trigger=trigger,
        keep_recent=keep_recent,
        summarize=_summarizer(chat=chat, ledger=ledger, run_id=run_id),
    )
    if outcome.summarized_count:
        # 没省下任何东西就不算一次压缩动作：事件日志里不留「压了但没变」的噪声
        _emit(run_id, "condenser", RunEvent.Kind.CONDENSATION, outcome.event_payload())
    return projected, outcome


def _feedback(violations: tuple[str, ...]) -> str:
    return (
        "上一条输出不符合约定格式："
        + "；".join(violations)
        + "。请只输出符合格式的 JSON，不要附加解释。"
    )


def _call_contract(
    run_id: int,
    role: str,
    messages: list,
    *,
    chat,
    ledger: CostLedger,
    budget,
    purpose: str,
    build,
):
    """发一次结构化请求并守住契约。

    返回 `(产物, 模型结果, 请求次数)`。产物不合契约时既不抛错也不凑合用：回灌错误
    让模型自纠，到达上限后把不可用产物交回调用方转拒答。
    """
    max_retries = int(settings.HARNESS["max_format_retries"])
    failures = 0
    for attempt in range(max_retries + 1):
        prompt_tokens = context.estimate_tokens(json.dumps(messages, ensure_ascii=False))
        if budget is not None:
            try:
                budget.check_before_request(prompt_tokens)
            except BudgetExceeded as exc:
                _emit(
                    run_id,
                    role,
                    RunEvent.Kind.BUDGET_EXCEEDED,
                    {"role": role, "kind": exc.kind.value, "detail": exc.detail,
                     "budget": budget.snapshot()},
                )
                return None, None, attempt
            budget.commit_request(prompt_tokens)

        result = _chat(
            run_id,
            role,
            purpose,
            messages,
            chat=chat,
            ledger=ledger,
            prompt_tokens=prompt_tokens,
        )
        payload, parse_error = contracts.parse_object(result.text)
        report = build(payload, parse_error)
        if report.usable:
            return report, result, attempt + 1

        failures += 1
        _emit(
            run_id,
            role,
            RunEvent.Kind.INVALID_FORMAT,
            {"attempt": failures, "max_retries": max_retries,
             **report.event_payload(result.text)},
        )
        if attempt == max_retries:
            return report, result, attempt + 1
        messages = [
            *messages,
            {"role": "assistant", "content": result.text},
            {"role": "user", "content": _feedback(report.violations)},
        ]
    return None, None, failures


def _specialist(state: RunState, *, chat, registry, ledger: CostLedger) -> tuple[dict, dict]:
    """检索角色：能靠确定性规则定位的问题一次检索收尾，其余交给模型选工具。

    「简单问题不升级」是硬要求：结构化问题只做一次确定性检索，不启动多轮工具循环，
    也不为此多花一次模型调用。
    """
    run = Run.objects.get(pk=state["run_id"])
    ctx = _tool_context(run.pk, "specialist")
    budget = tools.budget_for("specialist")
    hits: list[dict] = []
    notes: list[str] = []
    claims: list[dict] = []
    tool_calls = 0
    model_calls = 0
    vector_available = False
    low_relevance = 0
    exceeded = ""
    compactions = 0
    format_failures = 0
    format_exhausted: refusal.Refusal | None = None
    found: bool | None = None
    refs: list[str] = []
    unknown_refs = 0

    if state.get("route") == router.Route.STRUCTURED.value:
        spec = registry[tools.TOOL_SEARCH]
        outcome = tools.run_tool(
            spec,
            {"query": state["question"]},
            run=run,
            ctx=ctx,
            budget=budget,
            **_tool_kwargs(),
        )
        tool_calls = 1
        hits = outcome.data.get("hits", [])
        vector_available = bool(outcome.data.get("vector_available"))
        low_relevance = int(outcome.data.get("low_relevance") or 0)
        return (
            {"hits": hits, "claims": []},
            {
                "hits": len(hits),
                "low_relevance": low_relevance,
                "vector_available": vector_available,
                "tool_loop": False,
                "tool_calls": tool_calls,
                "model_calls": model_calls,
                "budget": budget.snapshot() if budget else None,
            },
        )

    messages = prompts.messages("specialist", f"问题：{state['question']}")
    schemas = [
        spec.as_schema()
        for name, spec in registry.items()
        if name in tools.ROLE_TOOLS["specialist"]
    ]

    window = int(settings.HARNESS["context_window_tokens"])
    buffer = int(settings.HARNESS["compact_buffer_tokens"])
    keep_recent = int(settings.HARNESS["compact_keep_recent"])
    max_retries = int(settings.HARNESS["max_format_retries"])

    while True:
        # 先压缩再把关：预算得按真正会发出去的那段提示词计，压缩后的投影才是这次的成本
        prompt_tokens = context.estimate_tokens(json.dumps(messages, ensure_ascii=False))
        trigger = context.decide_trigger(
            estimated_tokens=prompt_tokens, window_limit=window, buffer_tokens=buffer
        )
        if trigger is not context.CompactionTrigger.NONE:
            messages, outcome = _compact(
                run.pk,
                messages,
                trigger=trigger,
                chat=chat,
                ledger=ledger,
                keep_recent=keep_recent,
            )
            if outcome.shrunk:
                compactions += 1
                prompt_tokens = outcome.tokens_after

        if budget is not None:
            try:
                budget.check_before_request(prompt_tokens)
            except BudgetExceeded as exc:
                # 以现有证据结束，而不是静默继续：超限本身要留痕
                _emit(
                    run.pk,
                    "specialist",
                    RunEvent.Kind.BUDGET_EXCEEDED,
                    {"role": "specialist", "kind": exc.kind.value, "detail": exc.detail,
                     "budget": budget.snapshot()},
                )
                exceeded = exc.detail
                break
            budget.commit_request(prompt_tokens)

        try:
            result = _chat(
                run.pk,
                "specialist",
                "retrieve",
                messages,
                chat=chat,
                ledger=ledger,
                prompt_tokens=prompt_tokens,
                tools=schemas,
            )
        except Exception as exc:
            # 服务端说窗口不够，这是控制流的一个分支而不是异常：压一次再试同一步。
            # 压不下来（历史本来就短）才让错误照直抛出去，否则只是原地打转。
            if not context.is_overflow_error(exc):
                raise
            ledger.record(
                tokens_in=0, tokens_out=0, cost_micros=None, purpose="retrieve_overflow"
            )
            model_calls += 1
            messages, outcome = _compact(
                run.pk,
                messages,
                trigger=context.CompactionTrigger.OVERFLOW,
                chat=chat,
                ledger=ledger,
                keep_recent=keep_recent,
            )
            if not outcome.shrunk:
                raise
            compactions += 1
            _emit(
                run.pk,
                "condenser",
                RunEvent.Kind.OVERFLOW_RETRY,
                {"error_type": type(exc).__name__, "tokens_before": outcome.tokens_before,
                 "tokens_after": outcome.tokens_after},
            )
            continue

        model_calls += 1
        if not result.tool_calls:
            payload, parse_error = contracts.parse_object(result.text)
            report = contracts.specialist_report(payload, parse_error)
            if not report.usable:
                # 不合契约先把错误回灌给模型自纠；连续到达上限转可解释拒答，不异常退出
                format_failures += 1
                _emit(
                    run.pk,
                    "specialist",
                    RunEvent.Kind.INVALID_FORMAT,
                    {"attempt": format_failures, "max_retries": max_retries,
                     **report.event_payload(result.text)},
                )
                if format_failures > max_retries:
                    format_exhausted = refusal.insufficient_evidence(
                        got=f"{len(hits)} 条候选片段（检索输出连续 {format_failures} 次不合契约）",
                        missing="符合输出契约的检索结论",
                    )
                    _emit(
                        run.pk, "specialist", RunEvent.Kind.REFUSAL, format_exhausted.as_payload()
                    )
                    break
                messages.append({"role": "assistant", "content": result.text})
                messages.append(
                    {
                        "role": "user",
                        "content": "上一条输出不符合约定格式："
                        + "；".join(report.violations)
                        + "。请只输出符合格式的 JSON，不要附加解释。",
                    }
                )
                continue
            notes.append(report.notes)
            refs.extend(report.refs)
            # 模型成帧断言原样带出：核对节点负责规整与计算
            claims.extend(dict(claim) for claim in report.claims)
            unknown_refs += report.unknown_refs
            found = report.found
            break

        messages.append(_assistant_tool_message(result))
        for call in result.tool_calls:
            spec = registry.get(call.name)
            if spec is None:
                _emit(
                    run.pk,
                    "specialist",
                    RunEvent.Kind.TOOL_DENIED,
                    {"tool": call.name, "call_id": call.call_id,
                     "reason": "未注册的工具", "gate": "permission"},
                )
                messages.append(
                    {"role": "tool", "tool_call_id": call.call_id,
                     "content": f"未注册的工具 {call.name}。"}
                )
                continue

            try:
                args = json.loads(call.arguments or "{}")
            except ValueError:
                _emit(
                    run.pk,
                    "specialist",
                    RunEvent.Kind.TOOL_DENIED,
                    {"tool": call.name, "call_id": call.call_id,
                     "reason": "参数不是合法 JSON", "gate": "arguments"},
                )
                messages.append(
                    {"role": "tool", "tool_call_id": call.call_id,
                     "content": "参数不是合法 JSON，请按 schema 重新给出。"}
                )
                continue

            outcome = tools.run_tool(
                spec,
                args,
                run=run,
                ctx=ctx,
                call_id=call.call_id,
                budget=budget,
                **_tool_kwargs(),
            )
            tool_calls += 1
            if outcome.data.get("hits"):
                hits.extend(outcome.data["hits"])
            if "vector_available" in outcome.data:
                vector_available = bool(outcome.data["vector_available"])
                low_relevance = int(outcome.data.get("low_relevance") or 0)
            messages.append(
                {"role": "tool", "tool_call_id": call.call_id, "content": outcome.observation}
            )

    update = {
        "hits": hits,
        "retrieval_notes": "\n".join(n for n in notes if n),
        "claims": claims,
    }
    if format_exhausted is not None:
        update["refusal_kind"] = format_exhausted.kind.value
        update["refusal_reason"] = format_exhausted.message

    return (
        update,
        {
            "hits": len(hits),
            "found": found,
            "refs": len(refs),
            "unknown_refs": unknown_refs,
            "format_retries": format_failures,
            "low_relevance": low_relevance,
            "vector_available": vector_available,
            "tool_loop": True,
            "tool_calls": tool_calls,
            "model_calls": model_calls,
            "budget_exceeded": exceeded,
            "compactions": compactions,
            "budget": budget.snapshot() if budget else None,
            "cost": ledger.as_dict(),
        },
    )


def _verdict_summary(verdict: dict) -> str:
    """一条裁定的一行摘要：进作答上下文，也进核对结论卡。"""
    parts: list[str] = []
    for window in verdict.get("windows") or []:
        label = f"{window['window']}个交易日"
        if window["status"] == "fulfilled":
            if window.get("first_touch"):
                parts.append(f"{label}内已触及（首次 {window['first_touch']}）")
            elif window.get("change_percent") is not None:
                parts.append(f"{label}区间涨跌 {window['change_percent']:+g}%")
            else:
                parts.append(f"{label}已兑现")
        elif window["status"] == "unfulfilled":
            parts.append(f"{label}未兑现")
        else:
            parts.append(f"{label}尚未到期")
    if verdict.get("kind") == "level":
        head = f"点位 {verdict.get('level')}"
    elif verdict.get("kind") == "direction":
        head = "方向 看涨" if verdict.get("direction") == "up" else "方向 看跌"
    else:
        head = "断言"
    detail = "；".join(parts) if parts else verdict.get("reason") or "无法核对"
    display = market_evidence.VERDICT_DISPLAY.get(
        market_evidence.Verdict(verdict["verdict"]), verdict["verdict"]
    )
    return f"{head}：{detail}；裁定：{display}"


def _answerer_content(state: RunState) -> str:
    lines = [f"问题：{state['question']}", "", "证据（预览与 ref，需要全文时按 ref 取回）："]
    for index, hit in enumerate(state.get("hits") or [], start=1):
        lines.append(
            f"[{index}] ref={hit['ref']} bv={hit['external_id']} "
            f"date={hit['published_at'] or '日期未知'}（共 {hit['chars']} 字）"
        )
        lines.append(hit["preview"])
    notes = state.get("retrieval_notes")
    if notes:
        lines += ["", "检索角色说明：", notes]
    verdicts = state.get("verdicts") or []
    if verdicts:
        lines += [
            "",
            "系统核对结果（由代码按行情计算；其中的数字与裁定可以直接引用，"
            "正文不得与裁定相左，尚未到期不得说成未兑现）：",
        ]
        for index, verdict in enumerate(verdicts, start=1):
            lines.append(f"[{index}]「{verdict.get('claim')}」{verdict.get('caliber') or ''}")
            lines.append(_verdict_summary(verdict))
    attempt = int(state.get("answer_attempt") or 1)
    last_triggers = state.get("last_triggers") or []
    if attempt > 1 and last_triggers:
        lines += ["", f"修订要求（这是第 {attempt} 稿；上一稿未完全通过闸门，按下述依据修订）："]
        for trigger in last_triggers:
            lines.append(f"- {trigger.get('kind')}：{trigger.get('detail')}")
    return "\n".join(lines)


def _verdict_numbers(state: RunState) -> set[float]:
    """核对结果里系统算过的数：点位、窗口、涨跌幅与日期里的数字。

    日期（如 2024-07-01）被答案或润色散文引用时会被按数字提取（2024、7、1），
    与 policy_gate 的提取口径一致地登记，否则核对日期会被误判成无依据数字。
    """
    numbers: set[float] = set()

    def feed(text) -> None:
        for number in policy_gate.extract_numbers(str(text or "")):
            try:
                numbers.add(float(number))
            except ValueError:
                continue

    for verdict in state.get("verdicts") or []:
        if isinstance(verdict.get("level"), (int, float)):
            numbers.add(float(verdict["level"]))
        feed(verdict.get("claim_date"))
        for window in verdict.get("windows") or []:
            numbers.add(float(window.get("window") or 0))
            change = window.get("change_percent")
            if isinstance(change, (int, float)):
                numbers.add(float(change))
            feed(window.get("first_touch"))
            feed(window.get("end_date"))
    return numbers


def _answerer(
    state: RunState, *, chat, ledger: CostLedger, budget: Budget | None = None
) -> tuple[dict, dict]:
    """作答：交「结论 + 逐字引用」的结构化结果。

    契约守不住就不发布 —— 没有引用结构的结论无法逐字校验，也就无法准入。
    修订轮（attempt > 1）失败时保留上一稿：它已过闸门的部分仍可发布，
    比把它清零转拒答更符合「以剩余通过校验的内容发布」的收尾语义。
    """
    run_id = state["run_id"]
    attempt = int(state.get("answer_attempt") or 1)
    messages = prompts.messages("answerer", _answerer_content(state))
    report, result, requests = _call_contract(
        run_id,
        "answerer",
        messages,
        chat=chat,
        ledger=ledger,
        budget=budget,
        purpose="answer",
        build=contracts.answer_report,
    )
    if report is None or not report.usable:
        # 修订轮失败：省略 answer/citations 键，LangGraph 保留上一轮的值；
        # 首轮失败则照旧清零转拒答
        if attempt > 1:
            return (
                {"model": ""},
                {
                    "purpose": "answer", "requests": requests,
                    "kept_previous_draft": True,
                    **({} if report is not None else {"budget_exhausted": True}),
                    **({} if report is None else {"violations": list(report.violations)}),
                    "cost": ledger.as_dict(),
                    "budget": budget.snapshot() if budget else None,
                },
            )
        return (
            {"answer": "", "model": "", "citations": []},
            {
                "purpose": "answer", "requests": requests,
                **({"budget_exhausted": True} if report is None else {}),
                **({} if report is None else {"format_exhausted": True,
                                             "violations": list(report.violations)}),
                "cost": ledger.as_dict(),
                "budget": budget.snapshot() if budget else None,
            },
        )

    citations = [dict(c) for c in report.citations]
    return (
        {"answer": report.answer, "model": result.model, "citations": citations},
        {
            "purpose": "answer",
            "model": result.model,
            "requests": requests,
            "citations": len(citations),
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
            "cost_micros": result.usage.cost_micros,
            "cost": ledger.as_dict(),
            "budget": budget.snapshot() if budget else None,
        },
    )


# ------------------------------------------------------------------ 准入与校验（5.8）


def lookup_source(run_id: int, ref: str, bv: str) -> str | None:
    """把定位符解析回源文本：闸门比对的对象只能是它。

    呈现层「点开看上下文」也走这一个函数 —— 校验时看的那份原文与给读者看的那份
    必须是同一份，否则绿勾和正文可能对不上不同的文本。
    """
    kind, _, ident = ref.partition(":")
    if kind == "chunk" and ident.isdigit():
        found = Chunk.objects.filter(pk=int(ident)).values_list("text", flat=True).first()
        if found is not None:
            return found
    if kind == "spill" and ident:
        found = (
            SpilledResult.objects.filter(run_id=run_id, ref=ref)
            .values_list("text", flat=True)
            .first()
        )
        if found is not None:
            return found
    external = bv or (ref if ":" not in ref else "")
    if not external:
        return None
    rows = list(
        Chunk.objects.filter(document__external_id=external)
        .order_by("ordinal")
        .values_list("text", flat=True)
    )
    return "\n".join(rows) if rows else None


def _source_resolver(run_id: int):
    """一次运行内按定位符缓存源文本：闸门会在同一份原文上滑动比对多次。"""
    cached: dict[str, str | None] = {}

    def resolve(locator: dict) -> str | None:
        locator = locator or {}
        ref = str(locator.get("ref") or "")
        bv = str(locator.get("bv") or "")
        key = ref or f"bv:{bv}"
        if not key:
            return None
        if key not in cached:
            cached[key] = lookup_source(run_id, ref, bv)
        return cached[key]

    return resolve


def _gate(state: RunState) -> tuple[dict, dict]:
    """准入：逐字引用闸门（5.1）+ 内容边界网关（5.4），判定全部由代码给出。

    数字出处不在这里判 —— 那是校验角色算完之后才有的事实，在这里判会把
    「还没算」误成「没有依据」。
    """
    run_id = state["run_id"]
    pairs = [
        (
            grounding.Citation(
                # 修订失败保留上一稿时，闸门会重新收到已准入的引用 —— 那是
                # payload 形状（正文在 verbatim），与作答契约的 quote 形状并存
                quote=str(c.get("quote") or c.get("verbatim") or ""),
                locator=dict(c.get("locator") or {}),
            ),
            str(c.get("model_label") or c.get("label") or ""),
        )
        for c in state.get("citations") or []
    ]
    outcome = grounding.verify_citations(
        [citation for citation, _ in pairs], _source_resolver(run_id)
    )
    for citation, _ in pairs:
        # 每条引用的通过或剔除结果都要能在日志里单独查到
        _emit(run_id, "gate", RunEvent.Kind.CITATION, citation.as_payload())

    answer = state.get("answer", "")
    findings = policy_gate.find_prescriptive_advice(answer) + policy_gate.find_self_forecast(answer)
    for finding in findings:
        _emit(
            run_id,
            "gate",
            RunEvent.Kind.GROUNDING_BLOCK,
            {"rule": finding.rule, "matched": finding.matched, "position": finding.position},
        )

    accepted = [
        citation.as_payload() | {"model_label": label}
        for citation, label in pairs
        if citation.verdict is not None and citation.verdict.accepted
    ]
    payload = {
        "citations": len(pairs),
        "accepted": len(accepted),
        "dropped": len(outcome.dropped),
        "policy_findings": len(findings),
        "verdicts": [c.verdict.value if c.verdict else "" for c, _ in pairs],
    }

    if outcome.all_dropped:
        decided = refusal.citations_dropped(
            reasons=outcome.dropped_reasons or ["作答未给出任何引用"]
        )
        _emit(run_id, "gate", RunEvent.Kind.REFUSAL, decided.as_payload())
        return (
            {"citations": [], "gate_passed": False, "refusal_kind": decided.kind.value,
             "refusal_reason": decided.message},
            payload,
        )
    if findings:
        decided = refusal.out_of_scope(
            reason="答案含超出平台定位的表述："
            + "；".join(f"{f.rule}「{f.matched}」" for f in findings)
        )
        _emit(run_id, "gate", RunEvent.Kind.REFUSAL, decided.as_payload())
        return (
            {"gate_passed": False, "refusal_kind": decided.kind.value,
             "refusal_reason": decided.message},
            payload,
        )

    # 触发收集（specs/answer-grounding「闸门反馈修订」）：全部引用被剔除与内容
    # 越界走上面的既有拒答，不参与修订；「发布得了但不够干净」才打回重做
    triggers: list[dict] = []
    if outcome.dropped:
        triggers.append(
            {
                "kind": "partial_citations_dropped",
                "detail": f"{len(outcome.dropped)} 条引用未通过逐字校验："
                + "；".join(outcome.dropped_reasons[:3]),
            }
        )
    wording = verdict_wording.check(answer, state.get("verdicts") or [])
    if wording.findings:
        triggers.append(
            {
                "kind": "verdict_wording",
                "detail": "裁定表述与计算结果不一致：" + "；".join(
                    f"「{finding.word}」" for finding in wording.findings[:3]
                ),
            }
        )
    return {"citations": accepted, "gate_passed": True, "revision_triggers": triggers}, payload


def _after_answerer(state: RunState) -> str:
    """作答者没交出结论就不必走闸门：拒答原因该记在作答环节，而不是「引用被剔除」。"""
    return "refuse" if not state.get("answer") else "gate"


def _after_gate(state: RunState) -> str:
    return "verify" if state.get("gate_passed") else "refuse"


def _verifier_content(state: RunState) -> str:
    lines = [f"问题：{state['question']}", "", "已准入的答案：", state.get("answer", "")]
    citations = state.get("citations") or []
    if citations:
        lines += ["", "已通过逐字校验的引用："]
        for index, citation in enumerate(citations, start=1):
            lines.append(f"[{index}] {citation['verbatim']}  ← {citation['locator']}")
    lines += ["", f"可用工具：{', '.join(sorted(tools.ROLE_TOOLS['verifier']))}"]
    return "\n".join(lines)


def _computed_values(payload: dict) -> set[float]:
    """系统算过的数：工具结果里的数值，加上这次核对所用的参数值。

    参数也算：断言里的日期与点位必须就是被核对的那个范围，换成别的日期同样算不符。
    """
    text = json.dumps(payload or {}, ensure_ascii=False)
    values: set[float] = set()
    for number in policy_gate.extract_numbers(text):
        try:
            values.add(float(number))
        except ValueError:
            continue
    return values


def _reconcile(claim: str, computed: set[float]) -> tuple[str, list[str]]:
    """断言里的每个数字都必须在计算值里出现，否则该结论不采信。"""
    numbers = policy_gate.extract_numbers(claim)
    if not numbers:
        return "unverifiable", []
    if not computed:
        return "unverifiable", numbers
    unmatched = [n for n in numbers if float(n) not in computed]
    return ("confirmed", []) if not unmatched else ("contradicted", unmatched)


def _verifier(state: RunState, *, chat, registry, ledger: CostLedger) -> tuple[dict, dict]:
    """校验：把答案里可核对的断言交给工具算一遍（5.3），并给引用定语义标签（5.6）。"""
    run_id = state["run_id"]
    budget = tools.budget_for("verifier")
    messages = prompts.messages("verifier", _verifier_content(state))
    plan, _, requests = _call_contract(
        run_id,
        "verifier",
        messages,
        chat=chat,
        ledger=ledger,
        budget=budget,
        purpose="verify",
        build=contracts.verifier_plan,
    )
    citations = _label_citations(run_id, state.get("citations") or [])
    base = {
        "purpose": "verify",
        "requests": requests,
        "citations": len(citations),
        "cost": ledger.as_dict(),
    }
    if plan is None:
        # 校验没跑成并不推翻已准入的引用：逐字判定是代码做的，与校验角色无关
        return {"citations": citations, "verified": False}, base | {"budget_exceeded": True}
    if not plan.usable:
        _emit(
            run_id,
            "verifier",
            RunEvent.Kind.GROUNDING_BLOCK,
            {"gate": "plan", "reason": "校验角色交不出核对清单",
             "violations": list(plan.violations)},
        )
        return {"citations": citations, "verified": False}, base | {"plan_unusable": True}

    run = Run.objects.get(pk=run_id)
    ctx = _tool_context(run_id, "verifier")
    checks: list[dict] = []
    for item in plan.checks:
        spec = registry.get(item["tool"])
        if spec is None:
            _emit(
                run_id,
                "verifier",
                RunEvent.Kind.TOOL_DENIED,
                {"tool": item["tool"], "reason": "未注册的工具", "gate": "permission"},
            )
            checks.append(item | {"verdict": "unverifiable", "detail": "未注册的工具"})
            continue

        outcome = tools.run_tool(
            spec, item["args"], run=run, ctx=ctx, budget=budget, **_tool_kwargs()
        )
        if outcome.denied or outcome.timed_out or outcome.error:
            checks.append(
                item | {"verdict": "unverifiable", "detail": outcome.observation[:160]}
            )
            continue

        computed = _computed_values({"result": outcome.data, "args": item["args"]})
        # 核对阶段算过的数也是系统计算值：答案复述裁定事实（点位、窗口、涨跌幅、
        # 首次触及日期）时不得被当成无依据数字
        verdict, unmatched = _reconcile(item["claim"], computed | _verdict_numbers(state))
        checks.append(
            item
            | {
                "verdict": verdict,
                "unmatched": unmatched,
                "computed": sorted(f"{v:g}" for v in computed)[:12],
            }
        )
        if verdict == "contradicted":
            _emit(
                run_id,
                "verifier",
                RunEvent.Kind.GROUNDING_BLOCK,
                {"gate": "numeric", "claim": item["claim"], "numbers": unmatched,
                 "tool": item["tool"], "computed": sorted(f"{v:g}" for v in computed)[:12]},
            )

    contradicted = [c for c in checks if c["verdict"] == "contradicted"]
    update = {"citations": citations, "checks": checks, "verified": not contradicted}
    payload = base | {
        "checks": len(checks),
        "confirmed": sum(1 for c in checks if c["verdict"] == "confirmed"),
        "contradicted": len(contradicted),
        "unverifiable": sum(1 for c in checks if c["verdict"] == "unverifiable"),
    }
    if not contradicted:
        _finish_verifier_pass(update, state)
        return update, payload

    if checks and len(contradicted) == len([c for c in checks if c["verdict"] != "unverifiable"]):
        # 算得出的结论全被否掉：这次没有可发布的核对结果 —— 既有拒答语义，
        # 不参与修订（specs/answer-grounding「闸门反馈修订」）
        decided = refusal.insufficient_evidence(
            got=f"{len(checks)} 项核对请求",
            missing="与系统计算一致的数值结论",
        )
        _emit(run_id, "verifier", RunEvent.Kind.REFUSAL, decided.as_payload())
        update |= {
            "refusal_kind": decided.kind.value,
            "refusal_reason": decided.message,
            "answer": "",
        }
        return update, payload

    # 能从答案里定位就剔除，定位不到就明确标注不采信：两种都不是悄悄改掉措辞。
    # 剔除先照旧发生（安全网），同时记入修订触发让作答者重做 —— 修订用尽时
    # 这里剔过的部分就是最终形态
    answer = state.get("answer", "")
    removed: list[str] = []
    for item in contradicted:
        if item["claim"] in answer:
            answer = answer.replace(item["claim"], "", 1)
            removed.append(item["claim"])
    answer = re.sub(r"[，,；;]{2,}", "，", answer).strip()
    answer = re.sub(r"[。，,；;、]+$", "", answer)
    notes = "；".join(
        f"「{c['claim']}」与工具计算值不符（不符的数字 {'、'.join(c['unmatched'])}）"
        for c in contradicted
    )
    tail = "已从答案中剔除" if removed else "标注为不采信"
    update["answer"] = f"{answer}\n\n（系统核算）{notes}，该结论{tail}。"
    update["removed_claims"] = removed
    triggers = list(state.get("revision_triggers") or [])
    triggers.append({"kind": "numbers_mismatch", "detail": notes})
    update["revision_triggers"] = triggers
    _finish_verifier_pass(update, state)
    return update, payload


def _max_revisions() -> int:
    return int(settings.HARNESS.get("answerer", {}).get("max_revisions", 1))


def _finish_verifier_pass(update: dict, state: RunState) -> None:
    """收尾一轮校验：登记触发项；修订机会用尽仍有措辞不一致时追加系统标注。

    标注不是静默改写 —— 原文照常发布，核对结论卡是权威裁定，读者看得到两者。
    """
    attempt = int(state.get("answer_attempt") or 1)
    if "revision_triggers" not in update:
        update["revision_triggers"] = list(state.get("revision_triggers") or [])
    if attempt > _max_revisions():
        wording = [
            trigger
            for trigger in update["revision_triggers"]
            if trigger.get("kind") == "verdict_wording"
        ]
        if wording:
            answer = update.get("answer") or state.get("answer", "")
            update["answer"] = (
                f"{answer}\n\n（系统核对）答案中的裁定表述与计算结果不一致，"
                "以系统核对结论为准。"
            )


def _label_citations(run_id: int, citations: list[dict]) -> list[dict]:
    """语义标签由代码定夺：未确认的宣目不进命中率，模型标签可被否决。"""
    labelled: list[dict] = []
    for citation in citations:
        verdict = semantic_label.classify(
            citation.get("verbatim", ""), model_label=citation.get("model_label")
        )
        labelled.append(
            citation
            | {
                "label": verdict.label.value,
                "label_counted": verdict.counted,
                "label_overridden": verdict.overridden,
                "label_reason": verdict.reason,
                "label_signals": list(verdict.signals),
            }
        )
        _emit(
            run_id,
            "verifier",
            RunEvent.Kind.CITATION,
            {
                "kind": "label",
                "verbatim": citation.get("verbatim", ""),
                "locator": citation.get("locator", {}),
                "model_label": citation.get("model_label", ""),
                "label": verdict.label.value,
                "counted": verdict.counted,
                "overridden": verdict.overridden,
                "reason": verdict.reason,
                "signals": list(verdict.signals),
            },
        )
    return labelled


# ------------------------------------------------------------------ 分身润色


def _persona_content(state: RunState) -> str:
    lines = [
        f"问题：{state['question']}",
        "",
        "已通过全部校验的溯源答案：",
        state.get("answer", ""),
    ]
    citations = state.get("citations") or []
    if citations:
        lines += ["", "引用清单（每条都必须按保护片段协议逐字包裹）："]
        for index, citation in enumerate(citations, start=1):
            lines.append(f"[{index}] {citation.get('verbatim', '')}")
    return "\n".join(lines)


def _persona_computed_values(state: RunState) -> list[str]:
    """校验阶段登记过的系统计算值：分身散文里的数字白名单与它对齐。"""
    values: list[str] = []
    for check in state.get("checks") or []:
        values.extend(check.get("computed") or [])
    values.extend(str(value) for value in sorted(_verdict_numbers(state)))
    return values


def _persona(state: RunState, *, chat, ledger: CostLedger) -> tuple[dict, dict]:
    """分身润色：只重述已准入结论；任何一步不过即降级发布原答案。

    降级不是失败 —— 原溯源答案已通过全部闸门，分身层的一切问题都不改变
    「这次运行有正确结论」这件事，只改变呈现它的口吻。
    """
    run_id = state["run_id"]
    citations = state.get("citations") or []
    budget = tools.budget_for("persona")
    # 润色层的任何异常都降级而不是让运行失败：原溯源答案已通过全部闸门，
    # 分身只是呈现层的自由度，它的问题不配让一次提问崩掉
    try:
        draft, _, requests = _call_contract(
            run_id,
            "persona",
            prompts.messages("persona", _persona_content(state)),
            chat=chat,
            ledger=ledger,
            budget=budget,
            purpose="persona",
            build=contracts.persona_draft,
        )
    except Exception as exc:
        payload = {
            "requests": 0,
            "cost": ledger.as_dict(),
            "outcome": "degraded",
            "reason": f"润色层异常：{type(exc).__name__}",
        }
        _emit(run_id, "persona", RunEvent.Kind.PERSONA_GATE, payload)
        return {}, payload
    # 成本与其他角色同口径：归集读的是 stage_end 事件里的 cost，漏了这一项
    # 分身的调用就会从运行总账里消失
    base: dict = {"requests": requests, "cost": ledger.as_dict()}

    if draft is None or not draft.usable:
        # draft is None 只有一种来路：润色预算在调用前拦住了请求（格式自纠同样
        # 消耗请求数，请求数上限意味着反复格式错误也会走到预算耗尽）
        reason = "润色调用预算耗尽" if draft is None else "润色稿不符合保护片段协议"
        payload = base | {
            "outcome": "degraded",
            "reason": reason,
            **({"violations": list(draft.violations)} if draft is not None else {}),
        }
        _emit(run_id, "persona", RunEvent.Kind.PERSONA_GATE, payload)
        return {}, payload

    _emit(
        run_id,
        "persona",
        RunEvent.Kind.PERSONA_REWRITE,
        {
            "styled": draft.styled,
            "segments": [{"cite": n, "text": text} for n, text in draft.segments],
            "requests": requests,
        },
    )
    review = persona_gate.review(
        list(draft.segments),
        draft.prose,
        citations=citations,
        computed_values=_persona_computed_values(state),
    )
    if not review.passed:
        payload = base | {"outcome": "degraded", "reason": "复核未通过", **review.as_payload()}
        _emit(run_id, "persona", RunEvent.Kind.PERSONA_GATE, payload)
        return {}, payload

    payload = base | {"outcome": "applied", "segments": len(draft.segments)}
    _emit(run_id, "persona", RunEvent.Kind.PERSONA_GATE, payload)
    return {"answer": draft.plain_text(), "persona_applied": True}, payload


def _revise(state: RunState) -> dict:
    """修订中转：递增轮次、落修订事件、把触发项转为回灌依据。

    触发清空是必须的：新一稿的 gate/verifier 会重新收集；带着旧触发回到
    条件边会让同一依据无限循环。修订事件记在作答阶段 —— 回放据此把
    「哪一稿、为什么打回」接在一起。
    """
    run_id = state["run_id"]
    triggers = list(state.get("revision_triggers") or [])
    attempt = int(state.get("answer_attempt") or 1) + 1
    _emit(
        run_id, "answerer", RunEvent.Kind.REVISION,
        {"attempt": attempt, "triggers": triggers},
    )
    return {"answer_attempt": attempt, "revision_triggers": [], "last_triggers": triggers}


def _after_verifier(state: RunState) -> str:
    """修订优先于润色：有触发且未达上限时先回作答重做，定稿之后才进分身层。

    拒答保真不变：拒答完全绕过修订与润色。
    """
    if state.get("refusal_kind"):
        return "end"
    if state.get("revision_triggers") and (state.get("answer_attempt") or 1) <= _max_revisions():
        return "revise"
    if state.get("mode") == Run.Mode.PERSONA.value:
        return "persona"
    return "end"


# ------------------------------------------------------------------ 组装


def build_graph(
    *,
    chat=llm.chat,
    adjudicate=None,
    checkpointer=None,
    registry=None,
):
    router_ledger = CostLedger()
    registry = registry if registry is not None else tools.build_registry()
    # 每个角色一份成本账：压缩与格式纠正产生的额外调用也要落在同一份归集里
    specialist_ledger = CostLedger()
    answerer_ledger = CostLedger()
    verifier_ledger = CostLedger()

    builder = StateGraph(RunState)
    builder.add_node(
        "router",
        _node(
            "router",
            _router,
            adjudicate=adjudicate,
            chat=chat,
            ledger=router_ledger,
            # 裁决必须在本阶段的墙钟预算内返回，超了按回退处理
            timeout_seconds=float(settings.HARNESS["stage_wall_clock_seconds"]),
        ),
    )
    builder.add_node(
        "specialist",
        _node("specialist", _specialist, chat=chat, registry=registry, ledger=specialist_ledger),
    )
    builder.add_node("adjudicate", _node("adjudicate", _adjudicate))
    # 作答预算跨修订轮共享（specs/answer-grounding「闸门反馈修订」）：
    # 每轮新建预算会让「请求数上限」对修订失去约束力
    answerer_budget = tools.budget_for("answerer")
    builder.add_node(
        "answerer",
        _node("answerer", _answerer, chat=chat, ledger=answerer_ledger, budget=answerer_budget),
    )
    builder.add_node("gate", _node("gate", _gate))
    builder.add_node(
        "verifier",
        _node("verifier", _verifier, chat=chat, registry=registry, ledger=verifier_ledger),
    )
    builder.add_node("revise", _revise)
    persona_ledger = CostLedger()
    builder.add_node("persona", _node("persona", _persona, chat=chat, ledger=persona_ledger))

    builder.add_edge(START, "router")
    builder.add_conditional_edges(
        "router", _after_router, {"retrieve": "specialist", "refuse": END}
    )
    builder.add_conditional_edges(
        "specialist",
        _after_specialist,
        {"answer": "answerer", "adjudicate": "adjudicate", "refuse": END},
    )
    builder.add_edge("adjudicate", "answerer")
    builder.add_conditional_edges(
        "answerer", _after_answerer, {"gate": "gate", "refuse": END}
    )
    builder.add_conditional_edges(
        "gate", _after_gate, {"verify": "verifier", "refuse": END}
    )
    builder.add_conditional_edges(
        "verifier", _after_verifier, {"persona": "persona", "revise": "revise", "end": END}
    )
    builder.add_edge("revise", "answerer")
    builder.add_edge("persona", END)
    return builder.compile(checkpointer=checkpointer)


def run_question(
    run: Run,
    *,
    chat=llm.chat,
    adjudicate=None,
    checkpointer=None,
    registry=None,
) -> RunState:
    """跑一次提问并把结论落回 Run。

    检查点线程与运行一一对应：thread_id 就是 `Run.thread_id`，因此中断后
    凭同一个标识即可续跑，不需要另建恢复状态。
    """
    saver = checkpointer if checkpointer is not None else make_checkpointer()
    graph = build_graph(
        chat=chat, adjudicate=adjudicate, checkpointer=saver, registry=registry
    )

    # 指纹在开跑时就落库：失败与中断的运行同样要能被归因
    Run.objects.filter(pk=run.pk).update(
        status=Run.Status.RUNNING,
        started_at=timezone.now(),
        fingerprint=run_fingerprint.build(
            corpus=run_fingerprint.corpus_fingerprint(),
            # 采集开关状态随运行一起落库：事后要能查明「这条运行的正文有没有被采走」
            extra={"tracing": tracing.switch_state()},
        ),
    )
    return _drive(
        run, graph, {"run_id": run.pk, "question": run.question, "mode": run.mode}
    )


def resume_question(
    run: Run,
    *,
    chat=llm.chat,
    adjudicate=None,
    checkpointer=None,
    registry=None,
) -> RunState:
    """续跑同一个运行：从上一个已完成的阶段边界接着走。

    阶段是续跑的最小单位。不做「接着上次那半句模型输出继续」的恢复 —— 那种粒度
    既无法验证也没法记账，重做一个阶段的代价远小于一条说不清来源的结论。
    """
    saver = checkpointer if checkpointer is not None else make_checkpointer()
    config = {"configurable": {"thread_id": run.thread_id}}
    if saver.get_tuple(config) is None:
        # 没有检查点就没有可续的进度：从头跑，而不是假装恢复了
        return run_question(
            run, chat=chat, adjudicate=adjudicate, checkpointer=saver, registry=registry
        )

    graph = build_graph(
        chat=chat, adjudicate=adjudicate, checkpointer=saver, registry=registry
    )
    Run.objects.filter(pk=run.pk).update(status=Run.Status.RUNNING)

    stored = Run.objects.filter(pk=run.pk).values_list("fingerprint", flat=True).first() or {}
    # 续跑时的采集开关也进指纹：两次尝试之间把 NO_CONTENT 改成 SPAN_ONLY，
    # 后续调用采了什么就只存在于「恢复时的配置」这条差异里，否则事后无从查起
    current = run_fingerprint.build(
        corpus=run_fingerprint.corpus_fingerprint(),
        extra={"tracing": tracing.switch_state()},
    )
    if stored and stored != current:
        # 两次尝试之间配置变了（换了模型、升了提示词、调了预算）：
        # 开跑时的归因不能被覆盖，但差异必须留成事实
        drifted = {key: value for key, value in current.items() if stored.get(key) != value}
        merged = dict(stored)
        merged["resumed_with"] = drifted
        Run.objects.filter(pk=run.pk).update(fingerprint=merged)

    return _drive(run, graph, None)


def _drive(run: Run, graph, payload) -> RunState:
    """执行（或续跑）一张已绑好检查点的图，并把结果落回 Run。

    recursion_limit 显式给定：默认 25 步对「修订 + 分身 + 压缩重试」的路径
    没有余量，靠默认值就是靠运气。一次运行约 10 步、带修订约 15 步，48 留足了
    异常路径的空间。
    """
    try:
        state = graph.invoke(
            payload,
            config={"configurable": {"thread_id": run.thread_id}, "recursion_limit": 48},
        )
    except Exception as exc:
        # 崩掉的运行也必须落到终态：留在「执行中」会让队列与界面都以为它还活着
        # 已经花掉的钱同样要落库——崩在中途的运行不代表它没调用过模型
        totals = collect_run_costs(run)
        Run.objects.filter(pk=run.pk).update(
            status=Run.Status.FAILED,
            error=f"{type(exc).__name__}: {exc}",
            finished_at=timezone.now(),
            token_in=totals["token_in"],
            token_out=totals["token_out"],
            cost_micros=totals["cost_micros"],
        )
        RunEvent.append(
            Run.objects.get(pk=run.pk),
            RunEvent.Stage.ROUTER,
            RunEvent.Kind.FINAL,
            {"outcome": "failed", "error_type": type(exc).__name__},
        )
        raise

    return _finalize(run, state)


def _finalize(run: Run, state: RunState) -> RunState:
    refused = bool(state.get("refusal_kind"))
    answer = state.get("answer", "")
    if not refused and not answer:
        # 空答案不得发布：没有结论就是证据不足，交给拒答语义而不是留白
        decided = refusal.insufficient_evidence(
            got=f"{len(state.get('hits') or [])} 条候选片段",
            missing="可支撑结论的作答",
        )
        state["refusal_kind"] = decided.kind.value
        state["refusal_reason"] = decided.message
        refused = True
        RunEvent.append(
            Run.objects.get(pk=run.pk),
            RunEvent.Stage.ANSWERER,
            RunEvent.Kind.REFUSAL,
            decided.as_payload(),
        )

    totals = collect_run_costs(run)
    fields = {
        # 归集覆盖该运行的全部模型调用，含格式自纠与压缩产生的额外调用；
        # 有无法计价的调用时总额记为 None，宁可「不知道」也不报一个偏小的数
        "token_in": totals["token_in"],
        "token_out": totals["token_out"],
        "cost_micros": None if totals["cost_is_partial"] else totals["cost_micros"],
        "route": state.get("route", Run.Route.UNROUTED),
        "route_reason": state.get("route_reason", ""),
        "route_degraded": state.get("route_degraded", False),
        "finished_at": timezone.now(),
    }
    if refused:
        fields |= {
            "status": Run.Status.REFUSED,
            "refusal_kind": state["refusal_kind"],
            "refusal_reason": state.get("refusal_reason", ""),
        }
    else:
        fields |= {
            "status": Run.Status.ANSWERED,
            "answer": answer,
            "model_name": state.get("model", ""),
        }
    Run.objects.filter(pk=run.pk).update(**fields)

    # 最终结论也要进日志：事件日志要能独立回答「这次运行怎么结束的」
    RunEvent.append(
        Run.objects.get(pk=run.pk),
        "router" if refused else "verifier",
        RunEvent.Kind.FINAL,
        {
            "outcome": "refused" if refused else "answered",
            "refusal_kind": state.get("refusal_kind", ""),
            "answer_chars": len(state.get("answer", "")),
            # 评测与轨迹读这两个数：修订次数与最后一轮仍残留的问题数
            "revisions": max(0, int(state.get("answer_attempt") or 1) - 1),
            "residual_issues": len(state.get("revision_triggers") or []),
        },
    )
    return state
