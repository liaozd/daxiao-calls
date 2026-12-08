"""运行事件推送。

本步只建立通道骨架：鉴权、加入运行的事件组、断开时离开。
实时推送与断线回放是「运行投影」的内容，届时在此消费者上扩展，
消息一律以 RunEvent.seq 为顺序基准。
"""

import json
import re

from channels.generic.websocket import AsyncJsonWebsocketConsumer

RUN_ID_RE = re.compile(r"^ws/runs/(?P<run_id>\d+)/$")


def group_name(run_id) -> str:
    """Channels 的 group 名只接受 ASCII 字母数字与 `.` `_` `-`。

     Redis 键空间的项目前缀由渠道层的 `prefix` 配置负责，不要在这里再拼一次冒号：
    `:` 会让 group_add 直接抛 TypeError，而键隔离本来也有既有机制兜着。
    """
    return f"daxiao.run.{run_id}"


class RunConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        match = RUN_ID_RE.match(self.scope["path"])
        user = self.scope.get("user")
        if match is None or user is None or not user.is_authenticated:
            await self.close(code=4403)
            return

        self.run_id = int(match.group("run_id"))
        self.group = group_name(self.run_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        group = getattr(self, "group", None)
        if group is not None:
            await self.channel_layer.group_discard(group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        """骨架阶段不回令；将来的人工介入确认在此接入。"""
        await self.send(json.dumps({"type": "ack"}))

    async def run_event(self, event):
        await self.send_json(event["payload"])
