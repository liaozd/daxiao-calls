"""事件落库后的推送通知（task 6.1 / 6.2）。

通知里只带序号，不带正文，消费者收到后按自己的游标回读事件日志。这不是绕圈子：

- 渠道层是尽力投递，Redis 一抖、进程一重启就少一条；把正文塞进消息就等于把
  「日志里有什么」换成「消息碰巧送达了什么」。回读让丢通知只损失时延，不损失事件。
- 断线重连要「只补发其后事件」，靠的正是同一条按序号读库的路径 —— 实时与回放
  共用一个游标语义，两者才可能给出一致序列（6.3 的「回放与实时一致」）。
- 正文进渠道层意味着它会在 Redis 里按 group_expiry 暂存一份副本，而语料原文的
  存放位置本应是数据库里那些受控的行。
"""

import logging

from django.db import transaction

logger = logging.getLogger(__name__)

# 到达这些状态就不会再有新事件；消费者据此收尾
TERMINAL_STATUSES = frozenset({"answered", "refused", "failed", "interrupted"})


def group_name(run_id) -> str:
    """Channels 的 group 名只接受 ASCII 字母数字与 `.` `_` `-`。

    Redis 键空间的项目前缀由渠道层的 `prefix` 配置负责，不要在这里再拼一次冒号：
    `:` 会让 group_add 直接抛 TypeError，而键隔离本来也有既有机制兜着。
    """
    return f"daxiao.run.{run_id}"


def notify_seq(run_id, seq) -> bool:
    """尽力通知一次。返回是否真的投递出去 —— 失败不抛，由日志说明。

    抛出去会让一次正常的提问因为 Redis 不可达而整体失败：推送是日志的第二个
    消费者，不该有能力弄死第一个。
    """
    from channels.layers import get_channel_layer

    layer = get_channel_layer()
    if layer is None:
        return False

    from asgiref.sync import async_to_sync

    try:
        async_to_sync(layer.group_send)(
            group_name(run_id), {"type": "run.event", "seq": seq}
        )
    except Exception as exc:  # 渠道层不可用不应改变运行结果
        logger.warning("推送通知失败 run=%s seq=%s: %s", run_id, seq, exc)
        return False
    return True


def schedule_notify(event) -> None:
    """提交后再通知：消费者会立刻按序号回读，未提交的事件它读不到。

    在事务里直接发通知会送出「日志里还查不到」的序号，客户端只能干等下一次
    通知 —— 那正是「事件已产生但界面不动」这种难查现象的来源。
    """
    transaction.on_commit(lambda: notify_seq(event.run_id, event.seq))
