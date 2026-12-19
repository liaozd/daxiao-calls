"""运行投影：实时推送、按序号回放、三路同序（task 6.1 / 6.2 / 6.3）。

推送与回放共用一个游标，所以这里的用例都在验同一件事的不同面：客户端什么时候
看到事件、重连后看到什么、以及「界面 / 日志 / 追踪」是不是真的同一套序号。

两点测试环境上的说明：

- ``django_db(transaction=True)``：``database_sync_to_async`` 在线程池里用另一条连接
  读库，看不见测试外层未提交的行；线程边界本身是工具执行与消费者都要求的。
- 生产端（``append`` → ``on_commit`` → ``notify_seq``）与消费端（消费者按游标回读）
  分开验。InMemory 渠道层的队列绑定在创建它的事件循环上，从线程里
  ``async_to_sync`` 投递唤不醒另一个循环里的等待者 —— 生产路径用的是 Redis，
  没有这个问题，所以这属于测试替身的局限，而不是被测行为的局限。
- 异步场景用 ``asyncio.run`` 驱动，不依赖额外的 pytest 插件：一个场景一个事件循环，
  与真实的一次 WebSocket 会话同形。运行记录在循环外建：Django 的 async_unsafe
  会挡住「事件循环所在线程里的同步查询」，场景内的写则一律走 ``database_sync_to_async``。
"""

import asyncio
import threading
import time
import uuid
from urllib.parse import quote

import pytest
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.db import connections, transaction

from apps.agent import consumers
from apps.agent.models import Run, RunEvent
from apps.agent.services import push, tools, tracing

pytestmark = pytest.mark.db

TIMEOUT = 3


def _user(**kwargs):
    return get_user_model().objects.create_user(
        username=f"u-{uuid.uuid4().hex[:8]}", **kwargs
    )


def _run(user=None, status=Run.Status.RUNNING) -> Run:
    return Run.objects.create(
        user=user or _user(),
        question="他最近对市场怎么看",
        status=status,
        thread_id=uuid.uuid4().hex,
    )


def _append(run, stage, kind, payload=None) -> int:
    return RunEvent.append(run, stage, kind, payload or {}).seq


def _finish(run_pk, status):
    Run.objects.filter(pk=run_pk).update(status=status)


# 消费者用线程池连库，用例里的写侧也走同一条路，才不会出现「一边提交了另一边读不到」
async_append = database_sync_to_async(_append)
async_finish = database_sync_to_async(_finish)


def _communicator(run, user, seen=None):
    """真实路径 + 真实查询串：communicator 会从路径里解析出 scope["query_string"]，
    而断线重连的游标正是客户端通过查询串报上来的。

    身份必须显式给：中间件栈要会话，测试直接把已认证用户放进 scope，验的是消费者
    自己的授权判定，不是 `AuthMiddlewareStack`。
    """
    comm = _anonymous_communicator(run, seen=seen)
    comm.scope["user"] = user
    return comm


def _anonymous_communicator(run, seen=None):
    query = "" if seen is None else f"?seen={quote(str(seen))}"
    return WebsocketCommunicator(
        consumers.RunConsumer.as_asgi(), f"/ws/runs/{run.pk}/{query}"
    )


async def _nudge(run_id, seq):
    """模拟渠道层送来的一条通知（正文不进通知，消费者自己回读）。"""
    await get_channel_layer().group_send(
        push.group_name(run_id), {"type": "run.event", "seq": seq}
    )


def _scenario(coro):
    """跑一个消费者场景，并回收线程池里留下的数据库连接。

    channels 的测试通信器在用例期间把 ``close_old_connections`` 换成空操作（好让同一条
    连接在收发之间复用），于是 ``database_sync_to_async`` 用过的线程会一直握着连接不放，
    收尾时挡住测试库销毁。这里显式在同一个线程池里关一次。
    """

    async def wrapped():
        try:
            return await coro
        finally:
            await database_sync_to_async(connections.close_all)()

    return asyncio.run(wrapped())


async def _seq_of(comm) -> int:
    frame = await comm.receive_json_from(timeout=TIMEOUT)
    assert frame["type"] == "run_event", frame
    return frame["seq"]


@pytest.fixture
def quiet_push(monkeypatch):
    """关掉真实投递：消费端用例自己发通知（见模块文档说明）。"""
    monkeypatch.setattr(push, "notify_seq", lambda run_id, seq: True)


@pytest.mark.django_db(transaction=True)
def test_events_landed_during_a_run_are_pushed_in_order(quiet_push):
    run = _run()
    owner = run.user

    async def case():
        comm = _communicator(run, owner)
        connected, _ = await comm.connect()
        assert connected, "已认证用户应能连上自己运行的事件流"

        first = await async_append(run, "router", "stage_start")
        await _nudge(run.pk, first)
        assert await _seq_of(comm) == first

        second = await async_append(run, "router", "model_call")
        third = await async_append(run, "router", "stage_end")
        # 一次通知可能对应多条落库（并发阶段的常态）：按游标补读，不按通知条数
        await _nudge(run.pk, third)
        assert [await _seq_of(comm) for _ in range(2)] == [second, third]
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_terminal_state_ends_the_stream():
    run = _run()
    owner = run.user

    async def case():
        final = await async_append(run, "verifier", "final", {"outcome": "answered"})
        comm = _communicator(run, owner)
        assert (await comm.connect())[0]
        await _nudge(run.pk, final)
        assert await _seq_of(comm) == final

        await async_finish(run.pk, Run.Status.ANSWERED)
        await _nudge(run.pk, final)
        frame = await comm.receive_json_from(timeout=TIMEOUT)
        assert frame["type"] == "run_terminal"
        assert frame["status"] == Run.Status.ANSWERED
        assert frame["last_seq"] == final

        closed = await comm.receive_output(timeout=TIMEOUT)
        assert closed["type"] == "websocket.close"
        assert closed["code"] == 1000, "终止之后不再推送，客户端无需自己猜什么时候停"

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_reconnect_with_seen_seq_gets_only_the_rest():
    run = _run()
    owner = run.user
    async def case():
        seqs = [await async_append(run, "router", "model_call") for _ in range(4)]

        comm = _communicator(run, owner, seen=seqs[1])
        assert (await comm.connect())[0]
        assert [await _seq_of(comm) for _ in range(2)] == seqs[2:]
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_unparseable_seen_replays_everything(quiet_push):
    run = _run()
    owner = run.user
    """游标读不出来时按「一条都没见过」处理，而不是悄悄跳过前几条。"""

    async def case():
        seqs = [await async_append(run, "router", "model_call") for _ in range(2)]

        comm = _communicator(run, owner, seen="abc")
        assert (await comm.connect())[0]
        assert [await _seq_of(comm) for _ in range(2)] == seqs
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_connecting_after_completion_returns_the_whole_log():
    run = _run(status=Run.Status.ANSWERED)
    owner = run.user

    async def case():
        seqs = []
        for kind in ("stage_start", "tool_call", "tool_result", "final"):
            seqs.append(await async_append(run, "gate", kind))

        comm = _communicator(run, owner)
        assert (await comm.connect())[0]
        assert [await _seq_of(comm) for _ in range(len(seqs))] == seqs
        terminal = await comm.receive_json_from(timeout=TIMEOUT)
        assert terminal["type"] == "run_terminal"
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_repeated_replay_requests_are_identical():
    run = _run()
    owner = run.user
    async def case():
        seqs = [await async_append(run, "router", "model_call") for _ in range(3)]

        comm = _communicator(run, owner)
        assert (await comm.connect())[0]
        for _ in range(len(seqs)):
            await _seq_of(comm)

        async def replay():
            await comm.send_json_to({"action": "replay", "seen": -1})
            out = []
            while True:
                frame = await comm.receive_json_from(timeout=TIMEOUT)
                if frame["type"] == "replay_done":
                    assert frame["seen"] == seqs[-1]
                    return out
                assert frame["type"] == "run_event", frame
                out.append(frame["seq"])

        first = await replay()
        second = await replay()
        assert first == seqs
        assert second == first, "同一区间重复补发必须逐条一致，客户端才能按序号幂等去重"
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_replay_cursor_only_moves_backwards(quiet_push):
    run = _run()
    owner = run.user
    """已见的游标不能被一次越界的重试推高，否则界面永久跳过一段。"""

    async def case():
        seqs = [await async_append(run, "router", "model_call") for _ in range(2)]

        comm = _communicator(run, owner, seen=seqs[0])
        assert (await comm.connect())[0]
        assert [await _seq_of(comm) for _ in range(1)] == seqs[1:]

        await comm.send_json_to({"action": "replay", "seen": 99})
        done = await comm.receive_json_from(timeout=TIMEOUT)
        assert done["type"] == "replay_done"
        assert done["seen"] == seqs[1], "越界的 seen 被忽略，游标不会被推高"
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_other_users_run_is_closed_before_any_event_is_sent():
    run = _run()
    stranger = _user()

    async def case():
        await async_append(run, "router", "stage_start", {"answer": "正文"})

        comm = _communicator(run, stranger)
        connected, code = await comm.connect()
        assert connected is False
        assert code == 4404

        anon = _anonymous_communicator(run)
        connected, code = await anon.connect()
        assert connected is False
        assert code == 4403

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_staff_may_watch_any_run():
    run = _run()
    staff = _user(is_staff=True)

    async def case():
        comm = _communicator(run, staff)
        assert (await comm.connect())[0]
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_append_notifies_only_after_the_transaction_commits():
    """接缝：事件落库 → 提交 → 通知。回滚的事件绝不能通知，否则界面会去读一条不存在的序号。"""
    run = _run()
    sent: list = []

    class RecordingLayer:
        async def group_send(self, group, message):
            sent.append((group, message["seq"]))

    import channels.layers

    original = channels.layers.get_channel_layer
    channels.layers.get_channel_layer = lambda *args, **kwargs: RecordingLayer()
    try:
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                RunEvent.append(run, "router", "stage_start")
                raise RuntimeError("中途失败")
        assert sent == [], "回滚的事件也通知了，界面就会去追一条日志里没有的序号"

        seq = RunEvent.append(run, "router", "model_call").seq
        assert sent == [(push.group_name(run.pk), seq)]
    finally:
        channels.layers.get_channel_layer = original


@pytest.mark.django_db(transaction=True)
def test_concurrent_tools_have_one_order_across_all_three_consumers():
    """并发完成顺序与发起顺序相反时，界面推送、事件日志、追踪导出仍是同一套序号。"""
    run = _run()
    saved_roles = dict(tools.ROLE_TOOLS)
    tools.ROLE_TOOLS["verifier"] = frozenset({"slow", "fast"})

    def spec(name, delay):
        def handler(args, ctx):
            time.sleep(delay)
            return tools.ToolResult(f"{name} 的结果")

        return tools.ToolSpec(
            name=name,
            description="测试工具",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=handler,
        )

    ctx = tools.ToolContext(run_id=run.pk, role="verifier")

    def call(spec):
        try:
            tools.run_tool(spec, {}, run=run, ctx=ctx)
        finally:
            # 线程结束不会自己归还连接：不关就是两条空闲会话挂在测试库上，
            # 收尾时挡住 DROP DATABASE
            connections.close_all()

    try:
        slow = threading.Thread(target=call, args=(spec("slow", 0.4),))
        fast = threading.Thread(target=call, args=(spec("fast", 0.0),))
        slow.start()
        _wait_until(lambda: RunEvent.objects.filter(run=run, kind="tool_call").count() == 1)
        fast.start()
        slow.join(TIMEOUT + 2)
        fast.join(TIMEOUT + 2)
    finally:
        tools.ROLE_TOOLS.clear()
        tools.ROLE_TOOLS.update(saved_roles)

    log = [
        (e.seq, e.kind, str(e.payload.get("tool")))
        for e in RunEvent.objects.filter(run=run).order_by("seq")
    ]
    assert [tool for _, kind, tool in log if kind == "tool_call"] == ["slow", "fast"]
    assert [tool for _, kind, tool in log if kind == "tool_result"] == ["fast", "slow"], (
        "完成顺序必须与发起顺序不同，否则这条用例什么都没验"
    )
    assert [seq for seq, _, _ in log] == list(range(len(log))), "序号连续且唯一"

    frames = _scenario(_push_view(run, run.user, len(log)))
    assert frames == [seq for seq, _, _ in log], "界面推送与持久化日志逐条同序"

    tool_seqs = [
        span.attributes["daxiao.event_seq"]
        for span in tracing.plan_spans(run)
        if span.name.startswith("execute_tool")
    ]
    assert tool_seqs == [seq for seq, kind, _ in log if kind == "tool_result"]


async def _push_view(run, user, expected: int) -> list:
    comm = _communicator(run, user)
    connected, _ = await comm.connect()
    assert connected
    out = []
    while len(out) < expected:
        frame = await comm.receive_json_from(timeout=TIMEOUT)
        assert frame["type"] == "run_event", frame
        out.append(frame["seq"])
    await comm.disconnect()
    return out


def _wait_until(predicate, timeout=TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    pytest.fail("等待条件超时")
