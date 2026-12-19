"""运行事件的实时推送与按序号回放（task 6.1 / 6.2）。

一条 WebSocket 对应一次运行的观看。协议只有一个游标：客户端报「我见到第 N 条」，
服务端把 N 之后的事件按序号补上，之后每次落库通知都继续用同一个游标往前推。
因此首次连接、断线重连、运行结束后才连上来回看，走的是同一段代码 ——
实时与回放的一致性是结构上的，不是两套实现碰巧对齐。
"""

import re
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.agent.models import Run, RunEvent
from apps.agent.services import access
from apps.agent.services.push import TERMINAL_STATUSES, group_name

# 路由里写的是 `ws/runs/<id>/`，而 ASGI scope 的 path 带前导斜杠：两边都得吃下，
# 否则真实连接一律被当成「路径不认」拒在 4403，测试却照过不误。
RUN_ID_RE = re.compile(r"^/?ws/runs/(?P<run_id>\d+)/?$")

# 客户端一条都没见过：序号从 0 起，所以「无游标」必须是 -1 而不是 0
DEFAULT_SEEN = -1


def _seen_from(scope) -> int:
    """从查询串取已见序号；读不出就当没看过，而不是悄悄跳过前几条。"""
    raw = parse_qs((scope.get("query_string") or b"").decode("utf-8", "replace"))
    values = raw.get("seen") or []
    if not values:
        return DEFAULT_SEEN
    try:
        return int(values[0])
    except ValueError:
        return DEFAULT_SEEN


class RunConsumer(AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.run_id = None
        self.group = None
        self.cursor = DEFAULT_SEEN
        self.terminal_sent = False

    async def connect(self):
        match = RUN_ID_RE.match(self.scope.get("path", ""))
        if match is None:
            await self.close(code=4403)
            return

        self.run_id = int(match.group("run_id"))
        # 与页面共用同一份可见性判定（access.can_view）：维护者、归属者与公开运行
        # （公开示例或匿名提问）可看，其余在 accept() 之前就关闭——事件正文含语料
        # 原文与提问内容，不该凭一个自增 id 就读到别人的运行
        user = self.scope.get("user")
        authenticated = user is not None and user.is_authenticated
        if not await self._viewable(user):
            await self.close(code=4404 if authenticated else 4403)
            return

        self.cursor = _seen_from(self.scope)
        self.group = group_name(self.run_id)
        # 先入群再补发：中间落库的事件既不会被漏（补发读得到），也不会重复（游标挡住）
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        if await self._flush():
            await self.close(code=1000)

    async def disconnect(self, code):
        if self.group is not None:
            await self.channel_layer.group_discard(self.group, self.channel_name)
        await super().disconnect(code)

    async def receive_json(self, content, **kwargs):
        """客户端可主动要求补发（断线重试、切换标签页回来）。"""
        action = (content or {}).get("action")
        if action == "replay":
            seen = content.get("seen")
            # 幂等：把游标退回去重发同一段即可，客户端按 seq 去重。
            # 只允许往回退，否则一次越界的重试就能让界面永久跳过一段。
            if isinstance(seen, int) and not isinstance(seen, bool) and seen < self.cursor:
                self.cursor = seen
                self.terminal_sent = False
            closed = await self._flush()
            await self.send_json(
                {"type": "replay_done", "seen": self.cursor, "terminal": closed}
            )
            if closed:
                await self.close(code=1000)
            return
        if action == "ping":
            await self.send_json({"type": "pong"})
            return
        await self.send_json({"type": "error", "reason": f"不支持的 action：{action!r}"})

    async def run_event(self, event):
        """渠道层通知：只带序号，正文回读事件日志。

        不按通知的序号过滤：运行转入终态本身不产生事件（终态在 Run 上），过滤会让
        「最后一条已经看过」的那次通知什么也不做，客户端就一直等着收尾帧。空跑一次
        游标读取代价只是一条带索引的查询，换来的是收尾不依赖事件与状态的先后。
        """
        if self.terminal_sent:
            return
        if await self._flush():
            await self.close(code=1000)

    async def _flush(self) -> bool:
        """把游标之后的事件按序号发出，返回本次是否已把运行看到尽头。"""
        for row in await self._events_after(self.cursor):
            self.cursor = max(self.cursor, row["seq"])
            await self.send_json({"type": "run_event", **row})
        state = await self._run_state()
        if state is None or self.terminal_sent:
            return state is None
        if state["status"] not in TERMINAL_STATUSES:
            return False
        await self.send_json({"type": "run_terminal", **state})
        self.terminal_sent = True
        return True

    @database_sync_to_async
    def _viewable(self, user) -> bool:
        run = Run.objects.filter(pk=self.run_id).first()
        return run is not None and access.can_view(run, user)

    @database_sync_to_async
    def _events_after(self, cursor) -> list:
        rows = (
            RunEvent.objects.filter(run_id=self.run_id, seq__gt=cursor)
            .order_by("seq")
            .values("seq", "stage", "kind", "payload", "created_at")
        )
        return [
            {
                "seq": row["seq"],
                "stage": row["stage"],
                "kind": row["kind"],
                "payload": row["payload"],
                "at": row["created_at"].isoformat(),
            }
            for row in rows
        ]

    @database_sync_to_async
    def _run_state(self) -> dict | None:
        run = (
            Run.objects.filter(pk=self.run_id)
            .values("status", "route", "refusal_kind")
            .first()
        )
        if run is None:
            return None
        return {
            "status": run["status"],
            "route": run["route"],
            "refusal_kind": run["refusal_kind"],
            "last_seq": self.cursor,
        }
