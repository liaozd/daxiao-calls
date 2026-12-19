"""事件日志 → OTLP 追踪的投影（task 6.4 / 6.5）。

追踪不另记一遍事实：它是 `RunEvent` 的第二个消费者，层级、顺序与属性都从同一份
日志投影出来。因此换追踪后端只需要改导出配置（`settings.TRACING`），埋点代码与
事件模型都不动；而日志里有什么，链路里就有什么 —— 包括格式自纠多出来的那次调用。

字段划分守语义约定：通用含义走 `gen_ai.*` / `error.type`，业务专有的一律进
`daxiao.*` 自定义命名空间，约定版本随 span 一起导出，便于日后核对字段是否漂移。
"""

from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.utils import timezone

from apps.agent.models import RunEvent
from apps.agent.services.observability import (
    NAMESPACE_DEFAULT,
    OPERATION_INVOKE_AGENT,
    SEMCONV_VERSION_DEFAULT,
    CaptureMode,
    evaluation_attributes,
    event_attributes,
)

_PROVIDERS: dict[tuple[str, str], object] = {}


@dataclass(frozen=True)
class SpanSpec:
    """一条待导出的 span：层级、时间与已门控的属性。"""

    name: str
    key: str
    parent: str | None
    started_at: datetime | None
    finished_at: datetime | None
    attributes: dict


def trace_config() -> dict:
    """把配置读成一份确定形状的运行期设置。

    未知采集取值按最保守处理（`CaptureMode.parse` 会落回 NO_CONTENT）：
    配错一个字符串不该让语料原文被采集走。
    """
    cfg = getattr(settings, "TRACING", {}) or {}
    return {
        "enabled": bool(cfg.get("enabled")),
        "endpoint": cfg.get("otlp_endpoint") or "",
        "service_name": cfg.get("service_name") or "daxiao-agent",
        "capture_mode": CaptureMode.parse(cfg.get("capture_mode")),
        "redact_keys": frozenset(cfg.get("redact_keys") or ()),
        "semconv_version": cfg.get("semconv_version") or SEMCONV_VERSION_DEFAULT,
        "namespace": cfg.get("namespace") or NAMESPACE_DEFAULT,
        "provider": cfg.get("provider") or "",
    }


def switch_state() -> dict:
    """运行记录里要能查明的采集开关状态（6.5：不只看导出结果，还要看当时是什么档）。"""
    cfg = trace_config()
    return {
        "enabled": cfg["enabled"],
        "capture_mode": cfg["capture_mode"].value,
        "redact_keys": sorted(cfg["redact_keys"]),
        "endpoint_configured": bool(cfg["endpoint"]),
        "semconv_version": cfg["semconv_version"],
        "namespace": cfg["namespace"],
    }


def plan_spans(run, *, events=None, started_hint: str = "") -> list[SpanSpec]:
    """把一条运行的事件日志投影成层级 span。

    层级是「运行 → 阶段 → 模型调用 / 工具执行」：成对事件给出真实耗时，
    单点事件（拒答、超限、判定）作为该阶段下的零长 span 保留 —— 它们是事实的
    一部分，不该因为不好画成长条就被丢掉。
    """
    cfg = trace_config()
    namespace = cfg["namespace"]
    if events is None:
        events = list(RunEvent.objects.filter(run=run).order_by("seq"))

    root_key = f"run:{run.pk}"
    spans: list[SpanSpec] = []
    open_stages: dict[str, RunEvent] = {}
    open_tools: dict[str, tuple[str, RunEvent]] = {}

    root_attrs = {
        "gen_ai.operation.name": OPERATION_INVOKE_AGENT,
        "gen_ai.conversation.id": run.thread_id,
        f"{namespace}.run_id": run.pk,
        f"{namespace}.run_status": run.status,
        f"{namespace}.route": run.route,
        f"{namespace}.semconv_version": cfg["semconv_version"],
        f"{namespace}.capture_mode": cfg["capture_mode"].value,
    }
    if cfg["provider"]:
        root_attrs["gen_ai.provider.name"] = cfg["provider"]
    if run.model_name:
        root_attrs["gen_ai.request.model"] = run.model_name
    if started_hint:
        root_attrs[f"{namespace}.trace_started_at"] = started_hint

    root_start = events[0].created_at if events else run.started_at
    root_end = run.finished_at or (events[-1].created_at if events else root_start)
    spans.append(
        SpanSpec(
            # 根 span 名不带提问原文：NO_CONTENT 之下，把用户问题写进名字等于绕开门控
            name=f"{OPERATION_INVOKE_AGENT} run:{run.pk}",
            key=root_key,
            parent=None,
            started_at=root_start,
            finished_at=root_end,
            attributes=root_attrs,
        )
    )

    for event in events:
        attributes = event_attributes(
            event.kind,
            event.payload,
            run_id=run.pk,
            seq=event.seq,
            stage=event.stage,
            conversation_id=run.thread_id,
            provider=cfg["provider"],
            model=str(event.payload.get("model") or run.model_name or ""),
            capture_mode=cfg["capture_mode"],
            namespace=namespace,
            extra_sensitive=cfg["redact_keys"],
        )
        if cfg["redact_keys"]:
            attributes[f"{namespace}.redact_keys"] = sorted(cfg["redact_keys"])
        # span 名取自事件属性里已按脱敏清单处理过的那一个：投影与回放必须同源，
        # 否则同一条运行在链路和回放里会显示成两个名字
        name = attributes[f"{namespace}.span_name"]
        parent = open_stages.get(event.stage)
        parent_key = f"stage:{parent.stage}:{parent.seq}" if parent else root_key

        # 成对事件逐一点名判定，不用「是否在某个配对表里」：tool_call 也是成对事件，
        # 按表分派会把它当成阶段收尾吃掉，链路里就再也看不到那次工具执行。
        if event.kind == RunEvent.Kind.STAGE_START:
            open_stages[event.stage] = event
            continue

        if event.kind == RunEvent.Kind.STAGE_END:
            opener = open_stages.pop(event.stage, None)
            spans.append(
                SpanSpec(
                    name=name,
                    key=f"stage:{event.stage}:{opener.seq if opener else event.seq}",
                    parent=root_key,
                    started_at=opener.created_at if opener else event.created_at,
                    finished_at=event.created_at,
                    attributes=attributes,
                )
            )
            continue

        if event.kind == RunEvent.Kind.TOOL_CALL:
            open_tools[str(event.payload.get("call_id") or event.seq)] = (event.stage, event)
            continue

        if event.kind == RunEvent.Kind.TOOL_RESULT:
            opener = open_tools.pop(str(event.payload.get("call_id") or event.seq), None)
            if opener is not None:
                # 配对的两个事件各带一半事实：args 属于调用那一刻，chars/spilled
                # 属于返回那一刻。只取结果侧，一次工具执行在链路里就没有输入可言。
                attributes = {
                    **event_attributes(
                        opener[1].kind,
                        opener[1].payload,
                        run_id=run.pk,
                        seq=opener[1].seq,
                        stage=opener[1].stage,
                        conversation_id=run.thread_id,
                        provider=cfg["provider"],
                        model=str(opener[1].payload.get("model") or run.model_name or ""),
                        capture_mode=cfg["capture_mode"],
                        namespace=namespace,
                        extra_sensitive=cfg["redact_keys"],
                    ),
                    **attributes,
                }
            # 归属看的是「执行时哪个阶段开着」，不是调用事件自己的 seq ——
            # 后者是 tool_call 的编号，与阶段 span 的标识无关
            stage_opener = open_stages.get(event.stage)
            spans.append(
                SpanSpec(
                    name=name,
                    key=f"tool:{event.stage}:{event.seq}",
                    parent=f"stage:{event.stage}:{stage_opener.seq}" if stage_opener else root_key,
                    started_at=opener[1].created_at if opener else event.created_at,
                    finished_at=event.created_at,
                    attributes=attributes,
                )
            )
            continue

        # 单点事件：模型调用带自己的起止时间，其余以事件时刻为点
        payload = event.payload
        started = _iso(payload.get("started_at")) or event.created_at
        finished = _iso(payload.get("finished_at")) or event.created_at
        spans.append(
            SpanSpec(
                name=name,
                key=f"event:{event.seq}",
                parent=parent_key,
                started_at=started,
                finished_at=finished,
                attributes=attributes,
            )
        )

    return spans


def _iso(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.get_current_timezone())


def _ns(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    return int(dt.timestamp() * 1_000_000_000)


def _provider(service_name: str, endpoint: str):
    """TracerProvider 按 (服务名, 端点) 复用：每条运行重建会把批处理线程攒出一堆。"""
    key = (service_name, endpoint)
    if key in _PROVIDERS:
        return _PROVIDERS[key]

    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    _PROVIDERS[key] = provider
    return provider


def export_run(run, *, events=None, exporter=None) -> dict:
    """投影并导出。

    `exporter` 只给测试与自检用：生产路径永远从配置取目标，这样「换后端」这件事
    真的只发生在配置里。
    """
    cfg = trace_config()
    specs = plan_spans(run, events=events)
    summary = {
        "run_id": run.pk,
        "spans": len(specs),
        "exported": 0,
        "reason": "",
        **switch_state(),
    }

    if not cfg["enabled"] and exporter is None:
        summary["reason"] = "追踪导出未开启"
        return summary
    if not cfg["endpoint"] and exporter is None:
        summary["reason"] = "未配置 OTLP 端点"
        return summary

    if exporter is None:
        tracer = _provider(cfg["service_name"], cfg["endpoint"]).get_tracer(
            "apps.agent.services.tracing", cfg["semconv_version"]
        )
    else:
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor

        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        tracer = provider.get_tracer("apps.agent.services.tracing", cfg["semconv_version"])
        summary["provider"] = "injected"

    for spec in specs:
        span = tracer.start_span(
            spec.name, start_time=_ns(spec.started_at), attributes=_flat_attributes(spec.attributes)
        )
        span.end(end_time=_ns(spec.finished_at) or _ns(spec.started_at))
        summary["exported"] += 1

    # 评测写回（specs/agent-evaluation「评分写回运行」）：评分随同一条运行的
    # 链路导出，走 gen_ai.evaluation.*，不占用标准字段的既有含义
    score = getattr(run, "eval_score", None)
    if score is not None:
        end_hint = run.finished_at or (specs[-1].finished_at if specs else None)
        values = [value for value in score.scores.values() if value is not None]
        overall = (sum(1 for value in values if value) / len(values)) if values else None
        label = None if overall is None else ("pass" if overall == 1 else "mixed")
        eval_span = tracer.start_span(
            f"evaluation {score.case_id}",
            start_time=_ns(end_hint),
            attributes=evaluation_attributes(
                name="agent_eval",
                score_value=overall,
                score_label=label,
                explanation="；".join(
                    f"{key}={value}" for key, value in sorted(score.scores.items())
                ),
            ),
        )
        eval_span.end(end_time=_ns(end_hint))
        summary["spans"] += 1  # 评测 span 也是链路的一部分，计数与导出必须一致
        summary["exported"] += 1

    if exporter is not None:
        exporter.shutdown()
    return summary


def _otlp_ok(value: object) -> bool:
    """OTLP 属性只接受标量与齐一次元的标量序列。"""
    if isinstance(value, bool | int | float | str):
        return True
    if isinstance(value, list | tuple):
        return all(isinstance(item, bool | int | float | str) for item in value)
    return False


def _flat_attributes(attributes: dict) -> dict:
    """嵌套结构摊平成点号键，而不是整块丢掉。

    被剔除的判定原因与引用定位符正是排查时最想看的东西：宁可键名长一点，
    也不让链路里出现「这件事发生过但看不到」。非标量叶子（如嵌套列表）只能丢弃。
    """
    out: dict = {}

    def walk(prefix: str, value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                walk(f"{prefix}.{key}", item)
            return
        if _otlp_ok(value):
            out[prefix] = list(value) if isinstance(value, tuple) else value

    for key, value in attributes.items():
        walk(key, value)
    return out
