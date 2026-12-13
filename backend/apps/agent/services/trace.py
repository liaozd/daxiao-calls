"""执行轨迹投影（specs/execution-visualization）。

一份事件日志，三个视图：流水线（聚合 / 展开双模式）、时间线、决策卡片。
投影是纯函数：输入事件行，输出模板可直接消费的字典 —— 实时观看、回放与
无脚本降级渲染的是同一个投影在不同游标（``until``）下的结果，结构上就是
一致的，不靠两套实现碰巧对齐（design D7）。

自然语言由模板组织：这里只给结构化字段与对应 ``seq``，不在这里拼句子。
"""

from collections import Counter

from apps.agent.models import ModelCallRecord, Run, RunEvent
from apps.agent.services import market_evidence
from apps.agent.services.push import TERMINAL_STATUSES

# 阶段拓扑是静态已知的：未经过的阶段也能画出位置。分身节点只在分身模式出现
STAGE_ORDER = ("router", "specialist", "adjudicate", "answerer", "gate", "verifier", "persona")
STAGE_DISPLAY = {
    "router": "路由",
    "specialist": "检索",
    "adjudicate": "核对",
    "answerer": "作答",
    "gate": "准入",
    "verifier": "校验",
    "persona": "分身润色",
}

ROUTE_DISPLAY = {
    "structured": "结构化查询",
    "retrieval": "检索问答",
    "hybrid": "混合",
    "none": "未收录",
    "unrouted": "尚未路由",
}
VERDICT_DISPLAY = dict(market_evidence.VERDICT_DISPLAY)
CHECK_KIND_DISPLAY = {"level": "点位核对", "direction": "方向核对", "none": "核对"}
DATE_SOURCE_DISPLAY = {
    "question": "提问中的日期",
    "model": "模型定位的原文日期",
    "model_inferred": "模型推定（原文未见）",
    "video_published": "视频发布日期",
    "unknown": "未知",
}

KIND_DISPLAY = {
    "model_call": "模型调用",
    "tool_call": "工具调用",
    "tool_result": "工具结果",
    "tool_timeout": "工具超时",
    "tool_denied": "工具被拒",
    "spill": "结果外置",
    "condensation": "上下文压缩",
    "overflow_retry": "溢出重试",
    "invalid_format": "格式错误",
    "budget_exceeded": "预算超限",
    "citation": "引用判定",
    "grounding_block": "边界拦截",
    "refusal": "拒答",
    "claim_frame": "断言成帧",
    "check": "核对裁定",
    "revision": "修订",
    "persona_rewrite": "分身润色稿",
    "persona_gate": "分身复核",
    "final": "最终结论",
}

CITATION_VERDICT_DISPLAY = {
    "verbatim": "逐字命中",
    "asr_corrected": "按 ASR 容差接受",
    "unlocatable": "无法定位",
    "not_verbatim": "与原文不符",
    "empty": "空引用",
}

# 回放节奏：按事件真实间隔推进，过长间隔压缩到上限，最短给一个可感知的步进
REPLAY_MIN_MS = 150
REPLAY_MAX_MS = 1500


def _truncate(text, limit: int = 60) -> str:
    text = str(text or "")
    return text if len(text) <= limit else f"{text[:limit]}…"


def _summary(row) -> str:
    """时间线一行的事件摘要：结构来自事件自身，不猜测。"""
    p = row.payload or {}
    kind = row.kind
    if kind == RunEvent.Kind.MODEL_CALL:
        return (
            f"{p.get('purpose')} · 入 {p.get('input_tokens', 0)} / 出 {p.get('output_tokens', 0)}"
            f" · 输出 {p.get('output_chars', 0)} 字"
        )
    if kind == RunEvent.Kind.TOOL_CALL:
        return f"{p.get('tool')}({_truncate(json_compact(p.get('args')), 60)})"
    if kind == RunEvent.Kind.TOOL_RESULT:
        spilled = "，已外置" if p.get("spilled") else ""
        return f"{p.get('chars', 0)} 字{spilled}"
    if kind == RunEvent.Kind.TOOL_DENIED:
        return _truncate(p.get("reason"), 60)
    if kind == RunEvent.Kind.TOOL_TIMEOUT:
        return f"超过 {p.get('timeout_seconds')}s 未返回"
    if kind == RunEvent.Kind.SPILL:
        return f"{p.get('chars')} 字 → {p.get('ref')}"
    if kind == RunEvent.Kind.CONDENSATION:
        return f"{p.get('tokens_before')} → {p.get('tokens_after')} token"
    if kind == RunEvent.Kind.OVERFLOW_RETRY:
        return str(p.get("error_type") or "")
    if kind == RunEvent.Kind.INVALID_FORMAT:
        return f"第 {p.get('attempt')} 次自纠"
    if kind == RunEvent.Kind.BUDGET_EXCEEDED:
        return str(p.get("kind") or "")
    if kind == RunEvent.Kind.CITATION:
        if p.get("kind") == "label":
            return f"标注 {p.get('label')}"
        verdict = CITATION_VERDICT_DISPLAY.get(str(p.get("verdict") or ""), p.get("verdict"))
        return f"{verdict} ·「{_truncate(p.get('verbatim'), 24)}」"
    if kind == RunEvent.Kind.GROUNDING_BLOCK:
        return _truncate(p.get("rule") or p.get("claim"), 40)
    if kind == RunEvent.Kind.REFUSAL:
        return _truncate(p.get("detail"), 60)
    if kind == RunEvent.Kind.CLAIM_FRAME:
        target = f"点位 {p.get('level')}" if p.get("level") else (
            f"方向 {p.get('direction')}" if p.get("direction") else "断言"
        )
        return f"{target} · {_truncate(p.get('quote'), 36)}"
    if kind == RunEvent.Kind.CHECK:
        verdict = VERDICT_DISPLAY.get(str(p.get("verdict") or ""), p.get("verdict"))
        return f"{verdict} · {_truncate(p.get('claim'), 32)}"
    if kind == RunEvent.Kind.REVISION:
        return f"第 {p.get('attempt')} 稿"
    if kind == RunEvent.Kind.PERSONA_REWRITE:
        return f"润色稿 {p.get('segments') or 0} 段引用"
    if kind == RunEvent.Kind.PERSONA_GATE:
        return str(p.get("outcome") or "")
    if kind == RunEvent.Kind.FINAL:
        outcome = str(p.get("outcome") or "")
        if p.get("refusal_kind"):
            return f"{outcome} · {p.get('refusal_kind')}"
        return f"{outcome} · 修订 {p.get('revisions', 0)} 次"
    return ""


def json_compact(value) -> str:
    import json

    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _stage_statuses(rows, order, finished):
    """各阶段的状态与经过次数（specs/execution-visualization「流水线实时呈现」）。"""
    starts: dict[str, int] = Counter()
    ends: dict[str, list[dict]] = {}
    for row in rows:
        if row.kind == RunEvent.Kind.STAGE_START:
            starts[row.stage] += 1
        elif row.kind == RunEvent.Kind.STAGE_END:
            ends.setdefault(row.stage, []).append(row.payload or {})

    out = {}
    for stage in order:
        n_starts = starts[stage]
        stage_ends = ends.get(stage, [])
        last_end = stage_ends[-1] if stage_ends else None
        if n_starts > len(stage_ends) and not finished:
            status = "active"
        elif last_end and last_end.get("error_type"):
            status = "failed"
        elif n_starts:
            status = "done"
        elif finished:
            status = "skipped"
        else:
            status = "pending"
        loops = Counter(
            (row.payload or {}).get("tool")
            for row in rows
            if row.stage == stage and row.kind == RunEvent.Kind.TOOL_CALL
        )
        out[stage] = {
            "status": status,
            "attempts": n_starts,
            "loops": {tool: count for tool, count in loops.items() if tool and count > 1},
        }
    return out


def _expanded(rows, finished):
    """展开视图：每次经过各占一格，按实际先后排列（design D8）。"""
    open_starts: dict[str, list[dict]] = {}
    units: list[dict] = []
    for row in rows:
        stage = row.stage
        if row.kind == RunEvent.Kind.STAGE_START:
            open_starts.setdefault(stage, []).append(
                {"seq": row.seq, "attempt": (row.payload or {}).get("attempt") or 1}
            )
        elif row.kind == RunEvent.Kind.STAGE_END:
            queue = open_starts.get(stage)
            opener = queue.pop(0) if queue else {}
            units.append(
                {
                    "stage": stage,
                    "label": STAGE_DISPLAY.get(stage, stage),
                    "seq": opener.get("seq"),
                    "attempt": opener.get("attempt") or (row.payload or {}).get("attempt") or 1,
                    "status": "failed" if (row.payload or {}).get("error_type") else "done",
                }
            )
    for stage, queue in open_starts.items():
        for opener in queue:
            units.append(
                {
                    "stage": stage,
                    "label": STAGE_DISPLAY.get(stage, stage),
                    "seq": opener["seq"],
                    "attempt": opener["attempt"],
                    "status": "active" if not finished else "failed",
                }
            )
    units.sort(key=lambda unit: unit["seq"] or 0)
    return units


def _decisions(rows):
    """七个决策点归并（specs/execution-visualization「决策卡片」）。"""
    out: list[dict] = []
    for row in rows:
        p = row.payload or {}
        kind = row.kind
        if row.stage == "router" and kind == RunEvent.Kind.STAGE_END and "route" in p:
            out.append(
                {
                    "kind": "route",
                    "seq": row.seq,
                    "route_display": ROUTE_DISPLAY.get(str(p.get("route") or ""), p.get("route")),
                    "reason": p.get("reason"),
                    "deterministic": bool(p.get("deterministic")),
                    "asked_model": bool(p.get("asked_model")),
                }
            )
        elif kind == RunEvent.Kind.TOOL_CALL:
            out.append(
                {
                    "kind": "tool",
                    "seq": row.seq,
                    "stage_display": STAGE_DISPLAY.get(row.stage, row.stage),
                    "tool": p.get("tool"),
                    "args": _truncate(json_compact(p.get("args")), 120),
                    "denied": "",
                }
            )
        elif kind == RunEvent.Kind.TOOL_DENIED:
            out.append(
                {
                    "kind": "tool",
                    "seq": row.seq,
                    "stage_display": STAGE_DISPLAY.get(row.stage, row.stage),
                    "tool": p.get("tool"),
                    "args": "",
                    "denied": _truncate(p.get("reason"), 80),
                }
            )
        elif row.stage == "gate" and kind == RunEvent.Kind.STAGE_END and "verdicts" in p:
            out.append(
                {
                    "kind": "citations",
                    "seq": row.seq,
                    "attempt": p.get("attempt") or 1,
                    "citations": p.get("citations"),
                    "accepted": p.get("accepted"),
                    "dropped": p.get("dropped"),
                    "policy_findings": p.get("policy_findings"),
                }
            )
        elif kind == RunEvent.Kind.CHECK:
            out.append(
                {
                    "kind": "check",
                    "seq": row.seq,
                    "claim": p.get("claim"),
                    "kind_display": CHECK_KIND_DISPLAY.get(
                        str(p.get("kind") or ""), "核对"
                    ),
                    "level": p.get("level"),
                    "direction": p.get("direction"),
                    "claim_date": p.get("claim_date"),
                    "date_source_display": DATE_SOURCE_DISPLAY.get(
                        str(p.get("date_source") or ""), p.get("date_source")
                    ),
                    "verdict_display": VERDICT_DISPLAY.get(
                        str(p.get("verdict") or ""), p.get("verdict")
                    ),
                    "windows": [
                        window for window in (p.get("windows") or []) if isinstance(window, dict)
                    ],
                    "reason": p.get("reason"),
                    "caliber": p.get("caliber"),
                }
            )
        elif kind == RunEvent.Kind.REVISION:
            out.append(
                {
                    "kind": "revision",
                    "seq": row.seq,
                    "attempt": p.get("attempt"),
                    "triggers": list(p.get("triggers") or []),
                }
            )
        elif kind == RunEvent.Kind.REFUSAL:
            out.append(
                {
                    "kind": "refusal",
                    "seq": row.seq,
                    "stage_display": STAGE_DISPLAY.get(row.stage, row.stage),
                    "kind_display": str(p.get("kind") or ""),
                    "detail": p.get("detail"),
                }
            )
        elif kind == RunEvent.Kind.PERSONA_GATE:
            out.append(
                {
                    "kind": "persona",
                    "seq": row.seq,
                    "outcome": p.get("outcome"),
                    "reason": p.get("reason"),
                }
            )
    return out


def _costs(rows):
    """分阶段开销：账本按角色累计，每阶段取最后一次 stage_end（design D5）。"""
    per_stage: dict[str, dict] = {}
    budgets: dict[str, dict] = {}
    for row in rows:
        if row.kind != RunEvent.Kind.STAGE_END:
            continue
        p = row.payload or {}
        if isinstance(p.get("cost"), dict):
            per_stage[row.stage] = p["cost"]
        if isinstance(p.get("budget"), dict):
            budgets[row.stage] = p["budget"]

    from apps.agent.services.observability import merge_ledgers

    total = merge_ledgers(list(per_stage.values()))
    return {
        "per_stage": [
            {
                "stage": stage,
                "label": STAGE_DISPLAY.get(stage, stage),
                "cost": cost,
                "budget": budgets.get(stage),
            }
            for stage, cost in per_stage.items()
        ],
        "total": total,
    }


def _replay_plan(timeline: list[dict]) -> list[dict]:
    """重放时间表：相邻事件的真实间隔压缩到 [MIN, MAX] 毫秒。"""
    plan: list[dict] = []
    previous_at = None
    for item in timeline:
        if previous_at is None or item["at"] is None:
            delay = REPLAY_MIN_MS
        else:
            delta = (item["at"] - previous_at).total_seconds() * 1000
            delay = int(max(REPLAY_MIN_MS, min(delta, REPLAY_MAX_MS)))
        plan.append({"seq": item["seq"], "ms": delay})
        previous_at = item["at"]
    return plan


def trace_view(run: Run, *, events=None, until: int | None = None) -> dict:
    """把一次运行的执行事件投影成轨迹树。

    ``until=None`` 渲染完整过程；``until=<seq>`` 渲染截至该序号的状态 ——
    开着没关的阶段显示进行中。无事件的旧运行返回空投影，由模板说明情况。
    """
    rows = list(events if events is not None else RunEvent.objects.filter(run=run).order_by("seq"))
    if until is not None:
        rows = [row for row in rows if row.seq <= until]

    persona_mode = run.mode == Run.Mode.PERSONA.value
    order = [stage for stage in STAGE_ORDER if stage != "persona" or persona_mode]
    finished = any(row.kind == RunEvent.Kind.FINAL for row in rows) or (
        run.status in TERMINAL_STATUSES
    )

    statuses = _stage_statuses(rows, order, finished)
    stages = [
        {
            "key": stage,
            "label": STAGE_DISPLAY[stage],
            **statuses[stage],
        }
        for stage in order
    ]

    timeline = [
        {
            "seq": row.seq,
            "at": row.created_at,
            "stage": row.stage,
            "stage_display": STAGE_DISPLAY.get(row.stage, row.stage),
            "kind": row.kind,
            "kind_display": KIND_DISPLAY.get(row.kind, row.kind),
            "tool": str((row.payload or {}).get("tool") or ""),
            "summary": _summary(row),
        }
        for row in rows
        if row.kind not in (RunEvent.Kind.STAGE_START, RunEvent.Kind.STAGE_END)
    ]

    return {
        "stages": stages,
        "expanded": _expanded(rows, finished),
        "timeline": timeline,
        "decisions": _decisions(rows),
        "costs": _costs(rows),
        "replay_plan": _replay_plan(timeline),
        "finished": finished,
        "has_events": bool(rows),
        "refused": bool(run.refusal_kind) or run.status == Run.Status.REFUSED,
        "status": run.status,
    }


def model_call_view(run: Run, seq: int) -> dict | None:
    """节点三层详情（specs/execution-visualization「节点三层详情」）。

    模型调用带完整消息与原始输出（ModelCallRecord）；工具调用带参数与结果规模。
    早于留痕功能的运行没有记录 —— 返回说明字段而不是报错。
    """
    event = RunEvent.objects.filter(run=run, seq=seq).first()
    if event is None:
        return None

    view = {
        "run": run,
        "seq": seq,
        "stage": event.stage,
        "stage_display": STAGE_DISPLAY.get(event.stage, event.stage),
        "kind": event.kind,
        "kind_display": KIND_DISPLAY.get(event.kind, event.kind),
        "payload": event.payload or {},
        "created_at": event.created_at,
        "record": None,
        "record_missing": False,
        "paired_result": None,
    }
    if event.kind == RunEvent.Kind.MODEL_CALL:
        record = ModelCallRecord.objects.filter(run=run, seq=seq).first()
        view["record"] = record
        view["record_missing"] = record is None
        return view
    if event.kind == RunEvent.Kind.TOOL_CALL:
        call_id = (event.payload or {}).get("call_id")
        result = None
        for later in RunEvent.objects.filter(run=run, seq__gt=seq).order_by("seq"):
            if later.kind == RunEvent.Kind.TOOL_RESULT and (
                (later.payload or {}).get("call_id") == call_id
            ):
                result = later
                break
            if later.kind == RunEvent.Kind.STAGE_START:
                break  # 跨阶段还没等到结果：这次调用没有配对结果
        view["paired_result"] = result
    return view
