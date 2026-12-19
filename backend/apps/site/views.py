"""读者侧页面（unify-django-app tasks 5.5–5.8 / 6.1）。

公开页（首页 / 年度战报 / 观点卡）匿名可访问，全部数据来自投影（读时计算，
不触发模型与抓取）；提问与运行详情仍需登录。页面上每一件声明都来自运行或
投影自己的事实，不是模板现编的句子。
"""

import re
import uuid
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.agent.models import Run, RunEvent, RunFeedback
from apps.agent.services import projection
from apps.agent.tasks import run_question_task
from apps.claims.insights import build_insights
from apps.claims.models import PipelineRun
from apps.claims.pages import (
    build_home_projection,
    cached_projection,
    heuristic_year_stats,
    load_bars,
    load_published_calls,
)
from apps.claims.verification import (
    call_public_id,
    is_public_semantic_call,
    is_verifiable_call,
    verify_call,
)
from apps.kb.models import IngestRun


def _with_sparkline(stats: dict) -> dict:
    """给年度启发式统计补上 sparkline 坐标（模板不做算术）。

    坐标口径与 Astro 相同：x 均匀铺满 0–100，y = 27 − (rate/100)×26；
    rate 为空的月份剔除后重新均匀分布。
    """
    rated = [m for m in stats["months"] if m["rate"] is not None]
    count = len(rated)
    has_spark = count > 1
    spark = ""
    if has_spark:
        pairs = [
            f"{(i / (count - 1)) * 100},{27 - (month['rate'] / 100) * 26}"
            for i, month in enumerate(rated)
        ]
        spark = " ".join(pairs)
    return {**stats, "has_spark": has_spark, "spark": spark}


def _provenance() -> dict:
    """数据来源与检索时间：读者判断「这份数据新不新」的唯一线索。"""
    latest = IngestRun.objects.order_by("-started_at").first()
    last_run = PipelineRun.objects.filter(status=PipelineRun.Status.OK).order_by(
        "-started_at"
    ).first()
    return {
        "corpus_line": "李大霄公开视频口播转录（AI 字幕）",
        "ingest_at": (latest.finished_at or latest.started_at) if latest else None,
        "ingest_chunks": latest.chunks_written if latest else None,
        "updated_at": (last_run.finished_at or last_run.started_at) if last_run else None,
    }


def _index_context() -> dict:
    """首页上下文：投影 + 年度统计 + 更新记录；按数据集版本缓存。"""

    def build():
        projection_data = build_home_projection()
        calls = load_published_calls()
        bars = load_bars()
        insights = build_insights(calls, bars, timezone.now().isoformat())
        changelog = list(
            PipelineRun.objects.filter(kind=PipelineRun.Kind.UPDATE, status=PipelineRun.Status.OK)
            .order_by("-started_at")[:6]
        )
        years_desc = sorted((year.year for year in insights.years), reverse=True)
        return {
            "statusLabels": {"confirmed": "已确认预测", "review": "待复核"},
            "yearStats": {
                str(year.year): _with_sparkline(
                    heuristic_year_stats(year.year, calls, bars)
                )
                for year in insights.years
            },
            **projection_data,
            # chart 载荷与 Astro 同形：{bars, markers, points} —— index.astro 的
            # payload = {...chartPayload(), points: pointLayer()} 在这里完成合并。
            # 必须放在 **projection_data 之后：展开会把 chart 覆盖回 {bars, markers}
            "chart": {**projection_data["chart"], "points": projection_data["points"]},
            "insights": insights.to_ts(),
            "years": years_desc,
            "changelog": changelog,
            "provenance": _provenance(),
            "disclaimers": projection.DISCLAIMERS,
        }

    return cached_projection("index", build)


@require_http_methods(["GET"])
def healthz(request):
    """进程存活探针（unify-django-app task 7.2）。

    数据库不可用必须在有限时间内返回 503：连接超时由 settings 的
    connect_timeout 保证（默认 3 秒），探针本身不做无限等待。
    """
    from django.db import connection

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception as exc:
        return JsonResponse({"status": "db_unavailable", "error": type(exc).__name__}, status=503)
    return JsonResponse({"status": "ok"})


def home(request):
    return render(request, "site/index.html", _index_context())


def report_index(request):
    context = _index_context()
    return render(request, "site/report_index.html", context)


def report_year(request, year: int):
    context = _index_context()
    year_data = next(
        (item for item in context["insights"]["years"] if int(item["year"]) == year), None
    )
    if year_data is None:
        raise Http404("该年度没有可展示的数据")
    calls = load_published_calls()
    bars = load_bars()
    summary_text = re.sub(r"\[case:[^\]]+\]", "〔见下方案例〕", year_data["summary"])
    year_view = {
        **year_data,
        "reviewCount": max(0, year_data["candidateCount"] - year_data["semanticCount"]),
    }
    return render(
        request,
        "site/report_year.html",
        {
            **context,
            "year": year_view,
            "year_choices": context["years"],
            "year_str": str(year),
            "summary_text": summary_text,
            "heuristic": heuristic_year_stats(str(year), calls, bars),
        },
    )


def card(request, claim_id: str):
    """可验证观点卡：只给已确认且来源完整的观点；其余一律 404。"""
    calls = load_published_calls()
    call = next(
        (c for c in calls if is_public_semantic_call(c) and call_public_id(c) == claim_id), None
    )
    if call is None:
        raise Http404("没有这条观点的公开卡")
    ver = verify_call(call, load_bars())
    return render(
        request,
        "site/card.html",
        {
            "claim": call.to_ts(),
            "ver": ver.to_ts(),
            "verifiable": is_verifiable_call(call),
            "claim_id": claim_id,
            "report_year": call.date[:4],
            "provenance": _provenance(),
            "disclaimers": projection.DISCLAIMERS,
        },
    )


def _owned_run(request, run_id) -> Run:
    # 别人的运行一律 404 而不是 403：运行 id 是自增的，「存在」这件事本身就要保密
    runs = Run.objects.all() if request.user.is_staff else Run.objects.filter(user=request.user)
    return get_object_or_404(runs, pk=run_id)


def login_or_showcase(view):
    """未登录者只放行公开示例；其余一律回登录页。

    302 与「不存在」对不存在的运行同形，不泄露存在性；已登录者走
    ``_owned_run`` 的归属校验（specs/execution-visualization「轨迹访问边界」）。
    """

    @wraps(view)
    def wrapped(request, run_id, *args, **kwargs):
        if not request.user.is_authenticated and not Run.objects.filter(
            pk=run_id, is_showcase=True
        ).exists():
            return redirect_to_login(request.get_full_path())
        return view(request, run_id, *args, **kwargs)

    return wrapped


def _run_for_viewing(request, run_id) -> Run:
    """归属者 / 维护者照常；未登录者由装饰器保证只可能是公开示例。"""
    if request.user.is_authenticated:
        return _owned_run(request, run_id)
    return get_object_or_404(Run, pk=run_id, is_showcase=True)


@login_required
def ask(request):
    """提问入口：默认溯源问答，分身问答需显式选择（specs/persona-answer）。"""
    context = {"mode_choices": Run.Mode.choices, "disclaimers": projection.DISCLAIMERS}
    if request.method == "POST":
        question = (request.POST.get("question") or "").strip()
        mode = request.POST.get("mode") or Run.Mode.GROUNDED
        if mode not in {value for value, _ in Run.Mode.choices}:
            mode = Run.Mode.GROUNDED
        if not question:
            messages.error(request, "问题不能为空。")
            return render(request, "site/ask.html", context, status=400)
        run = Run.objects.create(
            user=request.user, question=question, mode=mode, thread_id=uuid.uuid4().hex
        )
        run_question_task.delay(run.pk)
        return redirect("site:run-detail", run_id=run.pk)
    return render(request, "site/ask.html", context)


@login_required
@require_http_methods(["GET"])
def run_history(request):
    """「我的提问」历史（specs/execution-visualization「历史入口」）。

    只列当前用户的提问（origin=ask）：评测与演示运行不混进用户的历史记录。
    """
    runs = (
        Run.objects.filter(user=request.user, origin=Run.Origin.ASK)
        .order_by("-created_at")[:100]
    )
    entries = [
        {
            "run": run,
            "route_display": run.get_route_display(),
            "status_display": run.get_status_display(),
            "refused": bool(run.refusal_kind) or run.status == Run.Status.REFUSED,
        }
        for run in runs
    ]
    return render(request, "site/runs.html", {"entries": entries})


@require_http_methods(["GET"])
@login_or_showcase
def run_detail(request, run_id):
    run = _run_for_viewing(request, run_id)
    context = projection.run_view(run) | {"public": request.user.is_anonymous}
    if request.user.is_authenticated and run.user_id == request.user.id:
        context["can_feedback"] = True
    return render(request, "site/run.html", context)


@login_required
@require_http_methods(["POST"])
def run_feedback(request, run_id):
    """用户反馈（specs/agent-evaluation「用户反馈」）：追加保存，不改运行与日志。"""
    run = _owned_run(request, run_id)
    verdict = request.POST.get("verdict")
    if verdict not in {RunFeedback.Verdict.USEFUL, RunFeedback.Verdict.ISSUE}:
        messages.error(request, "反馈类型无效。")
        return redirect("site:run-detail", run_id=run.pk)
    note = (request.POST.get("note") or "").strip()[:500]
    RunFeedback.objects.create(run=run, user=request.user, verdict=verdict, note=note)
    messages.success(request, "已收到反馈，谢谢。")
    return redirect("site:run-detail", run_id=run.pk)


@require_http_methods(["GET"])
@login_or_showcase
def run_trace(request, run_id):
    """轨迹片段（specs/execution-visualization「断线续看与回放」）。

    不带 ``until`` 渲染完整过程；带 ``until=<seq>`` 渲染截至该序号的状态。
    实时观看与回放取的都是这一个端点 —— 渲染只有一份实现。
    """
    run = _run_for_viewing(request, run_id)
    raw = request.GET.get("until")
    until = None
    if raw:
        try:
            until = int(raw)
        except ValueError as exc:
            raise Http404("非法的序号") from exc
        last = (
            RunEvent.objects.filter(run=run).order_by("-seq").values_list("seq", flat=True).first()
        )
        if last is None or until < 0 or until > last:
            raise Http404("序号越界")
    from apps.agent.services.trace import trace_view

    return render(
        request, "agent/trace.html", {"run": run, "trace": trace_view(run, until=until)}
    )


@require_http_methods(["GET"])
@login_or_showcase
def run_step(request, run_id, seq):
    """节点三层详情：输入 / 处理 / 输出（specs/execution-visualization）。

    公开示例对匿名访客开放其提示词与输出，但不包含提问者身份与维护者内部
    信息 —— 模板渲染的内容本就不含这些，访问边界由这一层把关。
    """
    run = _run_for_viewing(request, run_id)
    from apps.agent.services.trace import model_call_view

    context = model_call_view(run, seq)
    if context is None:
        raise Http404("这条运行没有该序号的事件")
    return render(request, "agent/step.html", context)


@require_http_methods(["GET"])
@login_or_showcase
def citation_source(request, run_id, seq):
    run = _run_for_viewing(request, run_id)
    context = projection.source_view(run, seq)
    if context is None:
        raise Http404("这条运行没有该序号的引用判定")
    return render(request, "site/source.html", context)


def demo_page(request):
    """公开示例页（specs/execution-visualization「公开示例」）。

    展示最近一次发布的示例；没有或已撤回即未找到。匿名可看完整过程与重放，
    实时通道不向匿名开放（示例必然是终态，回放走游标端点）。
    """
    run = Run.objects.filter(is_showcase=True).order_by("-pk").first()
    if run is None:
        raise Http404("当前没有公开示例")
    return render(
        request,
        "site/run.html",
        projection.run_view(run) | {"public": True},
    )
