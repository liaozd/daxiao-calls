"""把一次运行封装成队列任务（task 4.11，单队列）。

队列只有一条：Phase 2 的并发量不足以值得为角色分队列，而单队列让「谁在跑」这件事
只有一个答案 —— 分了队就要回答「某个角色的任务堵在另一条队里」这种新问题。

认领用一条原子 UPDATE 而不是「先查再改」：Celery 是 at-least-once 投递，worker 重启、
可见性超时重投、人工再提交一次都会让同一条消息进来两遍，而重跑一次提问既要付钱，
又会改写已有结论。抢不到认领就什么也不做，是最便宜的正确答案。
"""

from celery import shared_task
from django.utils import timezone

from apps.agent.models import Run
from apps.agent.services import graph, llm

# 队列路由按任务名前缀匹配（settings.CELERY_TASK_ROUTING = {"agent.*": ...}）：
# 改这个名字必须同时改路由，否则任务会悄悄落回公用实例上的默认队列被别人消费走
TASK_NAME = "agent.run-question"

# 可被领取的状态：新提问，以及人工标记为「中断待续跑」的运行。
# failed 不在这里 —— 重跑一条已失败的运行是维护者的决定，不该由一次消息重投触发
CLAIMABLE_STATUSES = (Run.Status.PENDING, Run.Status.INTERRUPTED)


@shared_task(name=TASK_NAME)
def run_question_task(run_id: int) -> dict:
    """消费一次提问：跑完整条编排并把终态落回 Run。

    图自己负责把运行推到终态（崩溃路径也一样落 failed 并结清已发生的调用），所以
    这里不捕获异常：让 Celery 的失败记录与 Run 的失败状态是同一件事，而不是只在
    界面上留下一句「失败了」。
    """
    status = Run.objects.filter(pk=run_id).values_list("status", flat=True).first()
    if status is None:
        return {"run_id": run_id, "skipped": "run_missing"}

    claimed = Run.objects.filter(pk=run_id, status__in=CLAIMABLE_STATUSES).update(
        status=Run.Status.RUNNING, started_at=timezone.now()
    )
    if not claimed:
        return {"run_id": run_id, "skipped": f"not_claimable:{status}"}

    run = Run.objects.get(pk=run_id)
    # 模型出口在调用时取，不靠 graph 的默认参数：默认值在 import 期就绑死了，
    # 换出口（测试替身、灰度模型）就必须在任务这一层可见
    chat = llm.chat
    if status == Run.Status.INTERRUPTED:
        # 续跑与首跑的区分在编排层：没有检查点时 resume 自己退回从头跑
        graph.resume_question(run, chat=chat)
    else:
        graph.run_question(run, chat=chat)

    return Run.objects.filter(pk=run_id).values(
        "status", "route", "refusal_kind", "token_in", "token_out", "cost_micros", "error"
    ).first() | {"run_id": run_id}
