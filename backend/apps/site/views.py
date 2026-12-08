"""面向读者的页面（task 5.7）。

两个页面：一次运行的结论，以及从结论里点开的逐字上下文。视图只做归属判定与渲染，
所有「页面上要说什么」的事实都来自 `projection`：声明、来源、检索时间、引用出处，
都是运行自己留下的记录，不是模板现编的句子。
"""

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, render

from apps.agent.models import Run
from apps.agent.services import projection


def _owned_run(request, run_id) -> Run:
    # 别人的运行一律 404 而不是 403：运行 id 是自增的，「存在」这件事本身就要保密
    runs = Run.objects.all() if request.user.is_staff else Run.objects.filter(user=request.user)
    return get_object_or_404(runs, pk=run_id)


@login_required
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
