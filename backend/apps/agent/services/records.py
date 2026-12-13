"""模型调用记录的读取（specs/agent-harness「模型调用输入输出留存」）。

正文不进事件 payload（见 ``ModelCallRecord`` 的 docstring），节点详情按
``(run, seq)`` 从这里取回。访问边界与运行页一致：调用方必须先完成与
``_owned_run`` 相同的归属校验，本模块只做读取。
"""

from apps.agent.models import ModelCallRecord, Run


def fetch(run: Run, seq: int) -> ModelCallRecord | None:
    """按序号取回一次模型调用的完整输入输出；不存在返回 None。

    ``run`` 已经过归属校验：按 ``(run, seq)`` 过滤天然隔离了他人的记录 ——
    拿别人的 seq 来查自己的 run 只会查到空，而不是查到别人的调用。
    """
    return ModelCallRecord.objects.filter(run=run, seq=seq).first()
