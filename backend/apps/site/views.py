"""面向读者的页面（task 5.7 + persona-qa-mode 4.1）。

三个页面：提问入口、一次运行的结论，以及从结论里点开的逐字上下文。视图只做
归属判定与渲染，所有「页面上要说什么」的事实都来自 `projection`：声明、来源、
检索时间、引用出处，都是运行自己留下的记录，不是模板现编的句子。
"""

import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.agent.models import Run
from apps.agent.services import projection
from apps.agent.tasks import run_question_task


def _owned_run(request, run_id) -> Run:
    # 别人的运行一律 404 而不是 403：运行 id 是自增的，「存在」这件事本身就要保密
    runs = Run.objects.all() if request.user.is_staff else Run.objects.filter(user=request.user)
    return get_object_or_404(runs, pk=run_id)


@login_required
def home(request):
    """提问入口：默认溯源问答，分身问答需显式选择。

    模式只决定呈现层自由度（见 specs/persona-answer），路由与拒答判定不因模式
    改变 —— 因此这里只把选择记进运行，不做任何按模式的分支处理。
    """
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
def run_detail(request, run_id):
    run = _owned_run(request, run_id)
    return render(request, "site/run.html", projection.run_view(run))


@login_required
def citation_source(request, run_id, seq):
    run = _owned_run(request, run_id)
    context = projection.source_view(run, seq)
    if context is None:
        raise Http404("这条运行没有该序号的引用判定")
    return render(request, "site/source.html", context)
