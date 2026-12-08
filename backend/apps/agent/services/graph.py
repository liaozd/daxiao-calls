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
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import TypedDict

from django.conf import settings
from django.utils import timezone
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from apps.agent.models import Run, RunEvent
from apps.agent.services import context, llm, prompts, refusal, router, tools
from apps.agent.services.budget import BudgetExceeded
from apps.agent.services.observability import CostLedger

STAGES = ("router", "specialist", "answerer", "gate", "verifier")

# 状态必须能被检查点序列化：只放 jsonb 能存的原生类型
class RunState(TypedDict, total=False):
    run_id: int
    question: str
    route: str
    route_reason: str
    route_degraded: bool
    asked_model: bool
    refusal_kind: str
    refusal_reason: str
    hits: list[dict]
    retrieval_notes: str
    answer: str
    model: str
    gate_passed: bool
    verified: bool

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


def _emit(run_id: int, stage: str, kind: str, payload: dict) -> None:
    RunEvent.append(Run.objects.get(pk=run_id), stage, kind, payload)


def _node(stage: str, fn, **deps):
    """包一层：进入落 stage_start，离开落 stage_end，异常也留痕后照旧抛出。"""

    def wrapped(state: RunState) -> dict:
        _emit(state["run_id"], stage, RunEvent.Kind.STAGE_START, {"stage": stage})
        try:
            update, extra = fn(state, **deps)
        except Exception as exc:
            _emit(
                state["run_id"],
                stage,
                RunEvent.Kind.STAGE_END,
                {"stage": stage, "error_type": type(exc).__name__},
            )
            raise
        _emit(state["run_id"], stage, RunEvent.Kind.STAGE_END, {"stage": stage, **extra})
        return update

    return wrapped


# ------------------------------------------------------------------ 路由


def _json_object(text: str) -> object | None:
    """容忍代码块围栏地取 JSON；取不到就是取不到，不猜。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        body = lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]
        cleaned = "\n".join(body)
    try:
        return json.loads(cleaned)
    except ValueError:
        return None


def model_adjudicator(*, chat, ledger: CostLedger, timeout_seconds: float):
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

        ledger.record(
            tokens_in=result.usage.input_tokens,
            tokens_out=result.usage.output_tokens,
            cost_micros=result.usage.cost_micros,
            purpose="route",
        )
        payload = _json_object(result.text)
        route = payload.get("route") if isinstance(payload, dict) else None
        return route if isinstance(route, str) else None

    return adjudicate


def _refusal_for(decision: router.RouteDecision, question: str) -> refusal.Refusal:
    if decision.gate == "platform_forecast":
        return refusal.out_of_scope(reason=decision.reason)
    return refusal.not_covered(scope="观点语料与行情数据", query=question or "（空问题）")


def _router(state: RunState, *, adjudicate, ledger: CostLedger) -> tuple[dict, dict]:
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
    tool_calls = 0
    model_calls = 0
    vector_available = False
    low_relevance = 0
    exceeded = ""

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
            {"hits": hits},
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

    while True:
        prompt_tokens = context.estimate_tokens(json.dumps(messages, ensure_ascii=False))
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

        result = chat(messages, tools=schemas)
        model_calls += 1
        ledger.record(
            tokens_in=result.usage.input_tokens,
            tokens_out=result.usage.output_tokens,
            cost_micros=result.usage.cost_micros,
            purpose="retrieve",
        )
        if not result.tool_calls:
            notes.append(result.text)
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

    return (
        {"hits": hits, "retrieval_notes": "\n".join(n for n in notes if n)},
        {
            "hits": len(hits),
            "low_relevance": low_relevance,
            "vector_available": vector_available,
            "tool_loop": True,
            "tool_calls": tool_calls,
            "model_calls": model_calls,
            "budget_exceeded": exceeded,
            "budget": budget.snapshot() if budget else None,
            "cost": ledger.as_dict(),
        },
    )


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
    return "\n".join(lines)


def _answerer(state: RunState, *, chat, ledger: CostLedger) -> tuple[dict, dict]:
    budget = tools.budget_for("answerer")
    messages = prompts.messages("answerer", _answerer_content(state))
    prompt_tokens = context.estimate_tokens(json.dumps(messages, ensure_ascii=False))
    if budget is not None:
        try:
            budget.check_before_request(prompt_tokens)
        except BudgetExceeded as exc:
            _emit(
                state["run_id"],
                "answerer",
                RunEvent.Kind.BUDGET_EXCEEDED,
                {"role": "answerer", "kind": exc.kind.value, "detail": exc.detail,
                 "budget": budget.snapshot()},
            )
            # 没有答案就不发布：空答案会在收尾时转成证据不足类拒答
            return (
                {"answer": "", "model": ""},
                {"purpose": "answer", "budget_exceeded": exc.detail,
                 "budget": budget.snapshot()},
            )
        budget.commit_request(prompt_tokens)

    result = chat(messages)
    ledger.record(
        tokens_in=result.usage.input_tokens,
        tokens_out=result.usage.output_tokens,
        cost_micros=result.usage.cost_micros,
        purpose="answer",
    )
    return (
        {"answer": result.text, "model": result.model},
        {
            "purpose": "answer",
            "model": result.model,
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
            "cost_micros": result.usage.cost_micros,
            "budget": budget.snapshot() if budget else None,
        },
    )


def _gate(state: RunState) -> tuple[dict, dict]:
    """直通桩：第 5 组把逐字引用闸门与内容边界网关接进来。"""
    return {"gate_passed": True}, {"stub": True}


def _verifier(state: RunState) -> tuple[dict, dict]:
    """直通桩：第 5 组把引用校验接进来。"""
    return {"verified": True}, {"stub": True}


# ------------------------------------------------------------------ 组装


def build_graph(
    *,
    chat=llm.chat,
    adjudicate=None,
    checkpointer=None,
    registry=None,
):
    router_ledger = CostLedger()
    if adjudicate is None:
        adjudicate = model_adjudicator(
            chat=chat,
            ledger=router_ledger,
            # 裁决必须在本阶段的墙钟预算内返回，超了按回退处理
            timeout_seconds=float(settings.HARNESS["stage_wall_clock_seconds"]),
        )
    registry = registry if registry is not None else tools.build_registry()
    # 每个角色一份成本账：压缩与格式纠正产生的额外调用也要落在同一份归集里
    specialist_ledger = CostLedger()
    answerer_ledger = CostLedger()

    builder = StateGraph(RunState)
    builder.add_node(
        "router", _node("router", _router, adjudicate=adjudicate, ledger=router_ledger)
    )
    builder.add_node(
        "specialist",
        _node("specialist", _specialist, chat=chat, registry=registry, ledger=specialist_ledger),
    )
    builder.add_node(
        "answerer", _node("answerer", _answerer, chat=chat, ledger=answerer_ledger)
    )
    builder.add_node("gate", _node("gate", _gate))
    builder.add_node("verifier", _node("verifier", _verifier))

    builder.add_edge(START, "router")
    builder.add_conditional_edges(
        "router", _after_router, {"retrieve": "specialist", "refuse": END}
    )
    builder.add_edge("specialist", "answerer")
    builder.add_edge("answerer", "gate")
    builder.add_edge("gate", "verifier")
    builder.add_edge("verifier", END)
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

    Run.objects.filter(pk=run.pk).update(status=Run.Status.RUNNING, started_at=timezone.now())
    try:
        state = graph.invoke(
            {"run_id": run.pk, "question": run.question},
            config={"configurable": {"thread_id": run.thread_id}},
        )
    except Exception as exc:
        # 崩掉的运行也必须落到终态：留在「执行中」会让队列与界面都以为它还活着
        Run.objects.filter(pk=run.pk).update(
            status=Run.Status.FAILED,
            error=f"{type(exc).__name__}: {exc}",
            finished_at=timezone.now(),
        )
        RunEvent.append(
            Run.objects.get(pk=run.pk),
            RunEvent.Stage.ROUTER,
            RunEvent.Kind.FINAL,
            {"outcome": "failed", "error_type": type(exc).__name__},
        )
        raise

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

    fields = {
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
        },
    )
    return state
