"""模型调用记录（specs/agent-harness「模型调用输入输出留存」）。

每次调用既有事件（用量与耗时，人人可见的推进事实）也有记录（完整消息与原始
输出，节点详情按 seq 取回）。这里验两件事：记录与替身实际收到的逐字一致；
正文只出现在记录里，事件 payload 不带正文 —— 否则观看者每条事件都重收一遍
提示词，追踪导出也绕不开采集门控。
"""

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import ModelCallRecord, Run, RunEvent
from apps.agent.services import graph, llm, records
from tests.agent_fakes import ANSWERER_MARK, SPECIALIST_MARK, VERIFIER_MARK, answer_json, source

pytestmark = pytest.mark.db

QUESTION = "他最近对市场怎么看"
ANSWER = "他说过这个位置是钻石底"


def _run(question: str = QUESTION) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


class RecordingChat:
    """记录每次实际收到的消息快照；快照在调用时刻拷贝，工具循环的后续原地
    追加不会回写成别的内容 —— 记录里的消息也要经得起同样的时间差。"""

    def __init__(self):
        self.origin = source()
        self.snapshots: list[list] = []
        self.outputs: list[str] = []

    def __call__(self, messages, **kwargs):
        self.snapshots.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            text = '{"checks": []}'
        elif ANSWERER_MARK in system:
            text = answer_json(
                ANSWER, quote=self.origin.text, ref=f"chunk:{self.origin.pk}"
            )
        elif SPECIALIST_MARK in system:
            text = json.dumps(
                {"found": True, "notes": "一轮即够", "refs": [f"chunk:{self.origin.pk}"]},
                ensure_ascii=False,
            )
        else:
            text = ANSWER
        self.outputs.append(text)
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42),
            model="fake-model",
        )


@pytest.mark.django_db
def test_every_model_call_keeps_what_was_actually_sent():
    run = _run()
    chat = RecordingChat()
    graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                       checkpointer=MemorySaver())

    records_ = list(ModelCallRecord.objects.filter(run=run).order_by("seq"))
    # 检索、作答、校验各一次；路由走了确定性裁决注入，不产生模型调用
    assert [record.stage for record in records_] == ["specialist", "answerer", "verifier"]
    assert [record.purpose for record in records_] == ["retrieve", "answer", "verify"]
    assert len(chat.snapshots) == 3

    for record, snapshot, output in zip(records_, chat.snapshots, chat.outputs, strict=True):
        # 取回的消息与替身当时收到的逐字一致
        assert record.messages == snapshot
        assert record.output_text == output
        assert record.model == "fake-model"
        assert record.input_tokens == 11 and record.output_tokens == 7
        # 记录与事件一对一：同一个 seq，事件只带用量与字符数，不带正文
        event = RunEvent.objects.get(run=run, seq=record.seq)
        assert event.kind == RunEvent.Kind.MODEL_CALL
        assert event.payload["output_chars"] == len(output)
        assert "messages" not in event.payload
        assert "answer" not in event.payload and "quote" not in event.payload


@pytest.mark.django_db
def test_fetch_returns_none_for_missing_or_foreign_records():
    mine = _run()
    chat = RecordingChat()
    graph.run_question(mine, chat=chat, adjudicate=lambda _q: "retrieval",
                       checkpointer=MemorySaver())
    first = ModelCallRecord.objects.filter(run=mine).order_by("seq").first()

    # 正常取回
    found = records.fetch(mine, first.seq)
    assert found is not None and found.messages == first.messages

    # 该运行没有这个序号
    assert records.fetch(mine, 9999) is None

    # 拿别人的 seq 查自己的 run：查到空，而不是别人的调用
    other = _run()
    assert records.fetch(other, first.seq) is None


@pytest.mark.django_db
def test_new_stages_and_kinds_carry_chinese_labels():
    """枚举取值与中文标签是回放与追踪的可读性契约，改名即破坏。"""
    assert RunEvent.Stage.ADJUDICATE.value == "adjudicate"
    assert RunEvent.Stage.ADJUDICATE.label == "核对"
    assert RunEvent.Kind.CLAIM_FRAME.value == "claim_frame"
    assert RunEvent.Kind.CLAIM_FRAME.label == "断言成帧"
    assert RunEvent.Kind.CHECK.value == "check"
    assert RunEvent.Kind.CHECK.label == "核对裁定"
    assert RunEvent.Kind.REVISION.value == "revision"
    assert RunEvent.Kind.REVISION.label == "修订"
