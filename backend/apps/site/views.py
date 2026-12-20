"""读者侧页面（unify-django-app tasks 5.5–5.8 / 6.1）。

公开页（首页 / 年度战报 / 观点卡）匿名可访问，全部数据来自投影（读时计算，
不触发模型与抓取）；提问对未登录访客按每日额度开放（specs/anonymous-asking），
公开示例与匿名提问的运行详情对所有人可见。页面上每一件声明都来自运行或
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

from apps.agent.models import AnonymousAsk, Run, RunEvent, RunFeedback
from apps.agent.services import access, anonymous_asking, projection, source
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
from apps.kb.services import glossary, transcripts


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
    """追踪首页。

    「最新口播」与「名场面回顾」读的是语料（fan-corpus-pages）：它们随语料版本变化，
    而首页投影只按观点与行情的版本缓存，所以这两块不进投影，每次请求单独取。
    """
    return render(
        request,
        "site/index.html",
        {
            **_index_context(),
            "latest_videos": transcripts.latest_videos(),
            "term_cards": glossary.home_cards(),
            "term_disclaimer": "仅为原文提及，不构成对点位成立的判断。",
        },
    )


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


def login_or_public(view):
    """未登录者只放行公开运行（公开示例或匿名提问）；其余一律回登录页。

    302 与「不存在」对不存在的运行同形，不泄露存在性；能否观看由
    ``access.can_view`` 统一判定（specs/anonymous-asking「匿名提问公开可见」、
    specs/execution-visualization「轨迹访问边界」）。
    """

    @wraps(view)
    def wrapped(request, run_id, *args, **kwargs):
        if not request.user.is_authenticated and not access.public_run_exists(run_id):
            return redirect_to_login(request.get_full_path())
        return view(request, run_id, *args, **kwargs)

    return wrapped


def _run_for_viewing(request, run_id) -> Run:
    """按统一可见性判定取运行；看不到的一律 404，与不存在同形。

    未登录者看不到的运行已在装饰器处回登录页（302，同样与不存在同形）。
    """
    run = get_object_or_404(Run, pk=run_id)
    if not access.can_view(run, request.user):
        raise Http404("没有这条运行")
    return run


def _form_input(request) -> tuple[str, str] | None:
    """读提问表单：问题为空时返回 None（调用方回一句错误）。"""
    question = (request.POST.get("question") or "").strip()
    mode = request.POST.get("mode") or Run.Mode.GROUNDED
    if mode not in {value for value, _ in Run.Mode.choices}:
        mode = Run.Mode.GROUNDED
    return (question, mode) if question else None


@require_http_methods(["GET", "POST"])
def ask(request):
    """提问入口：默认溯源问答，分身问答需显式选择（specs/persona-answer）。

    未登录访客共用全站的每日额度（specs/anonymous-asking）：额度用完、总量为 0 或
    模型凭据未配置时，页面说明原因且不接受提交，但最近的匿名提问照常可看。
    """
    if request.user.is_authenticated:
        return _ask_as_account(request)
    return _ask_anonymously(request)


def _ask_as_account(request):
    """登录用户的提问：不受匿名额度约束，行为与匿名提问上线之前相同。"""
    context = {"mode_choices": Run.Mode.choices, "disclaimers": projection.DISCLAIMERS}
    if request.method == "POST":
        submitted = _form_input(request)
        if submitted is None:
            messages.error(request, "问题不能为空。")
            return render(request, "site/ask.html", context, status=400)
        question, mode = submitted
        run = Run.objects.create(
            user=request.user, question=question, mode=mode, thread_id=uuid.uuid4().hex
        )
        run_question_task.delay(run.pk)
        return redirect("site:run-detail", run_id=run.pk)
    return render(request, "site/ask.html", context)


def _ask_anonymously(request):
    state = anonymous_asking.state()
    if request.method != "POST":
        return _anonymous_ask_page(request, state)

    rejected = {
        anonymous_asking.STATE_EXHAUSTED: 429,
        anonymous_asking.STATE_UNAVAILABLE: 503,
    }.get(state)
    if rejected:
        return _anonymous_ask_page(request, state, status=rejected)

    submitted = _form_input(request)
    if submitted is None:
        messages.error(request, "问题不能为空。")
        return _anonymous_ask_page(request, state, status=400)
    question, mode = submitted
    try:
        run = anonymous_asking.reserve(question, mode, source=source.record(request))
    except anonymous_asking.QuotaExhausted:
        # 页面上的剩余数是打开那一刻的；是否还有名额以事务里的计数为准
        return _anonymous_ask_page(request, anonymous_asking.STATE_EXHAUSTED, status=429)
    run_question_task.delay(run.pk)
    return redirect("site:run-detail", run_id=run.pk)


def _recent_anonymous_asks(limit: int = 50) -> list[dict]:
    """「最近的匿名提问」：按运行创建时间由近及远（模型的默认排序）。"""
    return [
        {
            "run": ask.run,
            "route_display": ask.run.get_route_display(),
            "status_display": ask.run.get_status_display(),
            "refused": bool(ask.run.refusal_kind) or ask.run.status == Run.Status.REFUSED,
        }
        for ask in AnonymousAsk.objects.select_related("run")[:limit]
    ]


def _anonymous_ask_page(request, state, *, status=200):
    """未登录访客的提问页：三种状态共用一个模板，下方都是最近的匿名提问。"""
    return render(
        request,
        "site/ask.html",
        {
            "mode_choices": Run.Mode.choices,
            "disclaimers": projection.DISCLAIMERS,
            "anonymous": True,
            "ask_state": state,
            "quota": anonymous_asking.daily_quota(),
            "remaining": anonymous_asking.remaining(),
            "recent": _recent_anonymous_asks(),
        },
        status=status,
    )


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
@login_or_public
def run_detail(request, run_id):
    run = _run_for_viewing(request, run_id)
    context = projection.run_view(run) | {
        "public": request.user.is_anonymous,
        # 匿名提问对所有人可见；运行页给一条回提问页的途径（那里有最近的匿名提问）
        "anonymous_ask": access.is_anonymous_ask(run),
    }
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
@login_or_public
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
@login_or_public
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
@login_or_public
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
