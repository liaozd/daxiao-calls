"""Run / RunEvent 追加式事件日志（task 4.1）。

序号是界面推送、持久化日志与追踪导出三路共用的顺序基准，所以「并发下不重复不跳号」
必须用真实 Postgres 的行锁验证 —— 进程内替身证明不了任何事。
"""

import threading
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import connections

from apps.agent.models import AppendOnlyViolation, Run, RunEvent

pytestmark = pytest.mark.db


def _run() -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question="3300点是底部吗", thread_id=uuid.uuid4().hex)


@pytest.mark.django_db
def test_seq_starts_at_zero_and_is_scoped_to_the_run():
    first = _run()
    second = _run()

    seqs = [
        RunEvent.append(first, RunEvent.Stage.ROUTER, RunEvent.Kind.STAGE_START).seq
        for _ in range(3)
    ]
    assert seqs == [0, 1, 2]
    # 序号是「运行内」的：另一个运行各自从 0 开始，互不干扰
    assert RunEvent.append(second, RunEvent.Stage.ROUTER, RunEvent.Kind.STAGE_START).seq == 0


@pytest.mark.django_db(transaction=True)
def test_written_event_cannot_be_updated_or_deleted():
    """四条改写路径都必须被拒：批量 update / 批量 delete / bulk_update / 实例 save 与 delete。

    用 transaction=True 是必须的：`bulk_update` 内部用 `atomic(savepoint=False)`，
    异常会把外层事务标记为 needs_rollback，测试自身的后续查询就再也发不出去。
    """
    run = _run()
    event = RunEvent.append(
        run, RunEvent.Stage.GATE, RunEvent.Kind.CITATION, {"quote": "原文"}
    )

    with pytest.raises(AppendOnlyViolation):
        RunEvent.objects.filter(pk=event.pk).update(payload={"quote": "改写"})
    with pytest.raises(AppendOnlyViolation):
        RunEvent.objects.filter(pk=event.pk).delete()
    with pytest.raises(AppendOnlyViolation):
        RunEvent.objects.bulk_update([event], ["payload"])

    event.payload = {"quote": "改写"}
    with pytest.raises(AppendOnlyViolation):
        event.save()
    with pytest.raises(AppendOnlyViolation):
        event.delete()

    assert RunEvent.objects.get(pk=event.pk).payload == {"quote": "原文"}


@pytest.mark.django_db(transaction=True)
def test_concurrent_appends_never_duplicate_or_skip_seq():
    """并发写入必须拿到互不重复且连续的序号。

    依赖 `append` 里对 Run 行加锁：唯一约束只能挡住重复，挡不住跳号，
    而跳号会让界面回放与追踪导出对不上同一套顺序。
    """
    run = _run()
    workers, per_worker = 4, 6
    failures: list[BaseException] = []
    barrier = threading.Barrier(workers)

    def worker():
        try:
            barrier.wait(timeout=10)  # 尽量同时起跑，把竞争逼出来
            for _ in range(per_worker):
                RunEvent.append(run, RunEvent.Stage.SPECIALIST, RunEvent.Kind.TOOL_CALL)
        except BaseException as exc:  # 线程里的异常必须带回主线程断言
            failures.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert failures == []
    seqs = list(
        RunEvent.objects.filter(run=run).order_by("seq").values_list("seq", flat=True)
    )
    assert seqs == list(range(workers * per_worker))
