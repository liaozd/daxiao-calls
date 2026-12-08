"""上下文外置（task 4.6）。

验的是量级而不是「有没有外置事件」：一次召回多个长块后，执行状态（图状态与检查点）
的增长必须与定位符相当，而非与召回全文相当 —— 检查点每个 superstep 存一份完整状态，
按全文量级增长会变成隐形存储账单。
另一半是取回：按定位符取回的原文要真的送达模型（否则取回等于没取），但不写回状态。

本文件用 `django_db(transaction=True)`：工具在自己的线程里跑（超时熔断要求如此），
用的是另一条连接，看不见外层测试事务里未提交的行 —— 用默认夹具时检索恒为 0 命中，
断言会验到一件没发生的事。
"""

import json
import uuid

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent, SpilledResult
from apps.agent.services import graph, llm, tools
from tests.agent_fakes import ANSWERER_MARK, VERIFIER_MARK, answer_json, source
from tests.test_retrieval_db import _chunk, _corpus, _document

pytestmark = pytest.mark.db

SPECIALIST_MARK = "你是检索专员"
QUESTION = "李大霄说过3300点是底部吗"
ANSWER = "他当时明确说三千三百点是钻石底"
# 每块 21 字的整句重复：改倍数即改块长，命中数不变
FILLER = "他反复强调估值修复需要时间，不要盲目追高。"


def _run(question: str = QUESTION) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


def _seed_chunks(*, reps: int, count: int = 5, external_id: str = "BV1context0") -> list:
    """每块都含点位读法（三千三百点），块长由 reps 决定。"""
    corpus = _corpus(f"daxiao-{uuid.uuid4().hex[:6]}")
    doc = _document(corpus, external_id=external_id)
    return [
        _chunk(doc, f"第{index}次他明确说三千三百点就是钻石底。" + FILLER * reps, ordinal=index)
        for index in range(count)
    ]


def _specialist_end(run: Run) -> dict:
    return RunEvent.objects.get(
        run=run, stage="specialist", kind=RunEvent.Kind.STAGE_END
    ).payload


def _state_chars(state: dict) -> int:
    return len(json.dumps(state, ensure_ascii=False))


class PlainChat:
    """不额外要工具：检索由确定性门的一次检索完成。"""

    def __init__(self):
        # 引用来源单独一条短原文：本文件比的是状态量级，不能让引用文本混进来当变量
        self.origin = source()

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            text = '{"checks": []}'
        elif ANSWERER_MARK in system:
            text = answer_json(
                ANSWER, quote=self.origin.text, ref=f"chunk:{self.origin.pk}"
            )
        else:
            text = ANSWER
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=12, output_tokens=8, cost_micros=30),
            model="fake-model",
        )


class ReadBackChat:
    """检索专员：第一轮检索，看到外置标记后按 ref 取回原文，第三轮收工。"""

    def __init__(self, chunk_id: int):
        self.chunk_id = chunk_id
        self.specialist_calls: list = []
        self.origin = source()

    def _tool_call(self, name: str, arguments: str) -> llm.ChatResult:
        return llm.ChatResult(
            text="",
            tool_calls=[
                llm.ToolCall(
                    call_id=f"call-{len(self.specialist_calls)}", name=name, arguments=arguments
                )
            ],
            usage=llm.Usage(input_tokens=20, output_tokens=4, cost_micros=3),
            model="fake-model",
        )

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if SPECIALIST_MARK not in system:
            text = (
                '{"checks": []}'
                if VERIFIER_MARK in system
                else answer_json(ANSWER, quote=self.origin.text, ref=f"chunk:{self.origin.pk}")
            )
            return llm.ChatResult(
                text=text,
                usage=llm.Usage(input_tokens=30, output_tokens=9, cost_micros=5),
                model="fake-model",
            )
        self.specialist_calls.append(list(messages))
        if len(self.specialist_calls) == 1:
            return self._tool_call(tools.TOOL_SEARCH, '{"query": "3300点"}')
        if len(self.specialist_calls) == 2:
            return self._tool_call(tools.TOOL_READ, f'{{"ref": "chunk:{self.chunk_id}"}}')
        # 终末输出必须合契约（4.8），否则这一轮会被判格式错误而不是收工
        report = json.dumps(
            {"found": True, "notes": "已按 ref 取回原文", "refs": [f"chunk:{self.chunk_id}"]},
            ensure_ascii=False,
        )
        return llm.ChatResult(
            text=report,
            usage=llm.Usage(input_tokens=40, output_tokens=12, cost_micros=7),
            model="fake-model",
        )


@pytest.mark.django_db(transaction=True)
def test_recalled_full_text_lands_in_storage_not_in_state():
    chunks = _seed_chunks(reps=70)
    run = _run()

    state = graph.run_question(run, chat=PlainChat(), checkpointer=MemorySaver())

    hits = state["hits"]
    assert len(hits) == len(chunks)
    assert all("text" not in hit for hit in hits)
    preview_limit = int(settings.HARNESS["spill_preview_chars"])
    assert all(len(hit["preview"]) <= preview_limit for hit in hits)
    assert all(hit["ref"].startswith("chunk:") and hit["locator"] for hit in hits)

    # 全文没丢，只是换了地方：整段检索结果落在外置存储里
    full_chars = sum(hit["chars"] for hit in hits)
    spill = SpilledResult.objects.get(run=run, tool=tools.TOOL_SEARCH)
    assert spill.chars > full_chars
    for chunk in chunks:
        assert chunk.text in spill.text
    assert _specialist_end(run)["tool_calls"] == 1


@pytest.mark.django_db(transaction=True)
def test_state_size_is_set_by_hit_count_not_by_chunk_length():
    """同一批命中，块长差一个量级而状态几乎不变 —— 增长由定位符决定。

    两组块长都超过预览上限，所以预览长度一致；差别只在全文量级。
    问题里带视频编号：两组语料互不串味，命中数才是唯一变量。
    """
    short = _seed_chunks(reps=10, external_id="BV1ctxshort")
    long = _seed_chunks(reps=200, external_id="BV1ctxlong")
    short_state = graph.run_question(
        _run("BV1ctxshort 他说过3300点是底部吗"), chat=PlainChat(), checkpointer=MemorySaver()
    )
    long_state = graph.run_question(
        _run("BV1ctxlong 他说过3300点是底部吗"), chat=PlainChat(), checkpointer=MemorySaver()
    )

    assert len(short_state["hits"]) == len(long_state["hits"]) == len(short)
    short_chars = sum(hit["chars"] for hit in short_state["hits"])
    long_chars = sum(hit["chars"] for hit in long_state["hits"])
    assert long_chars > short_chars * 10

    # 全文翻十倍，状态只多了几个数字的位数
    assert _state_chars(long_state) * 5 < _state_chars(short_state) * 6

    # 检查点存的正是这份状态：否则每个 superstep 都要抄一份召回原文
    saver = MemorySaver()
    run = _run("BV1ctxlong 他说过3300点是底部吗")
    graph.run_question(run, chat=PlainChat(), checkpointer=saver)
    stored = json.dumps(
        saver.get_tuple({"configurable": {"thread_id": run.thread_id}})
        .checkpoint["channel_values"],
        ensure_ascii=False,
    )
    assert long[0].text not in stored
    assert len(stored) < long_chars


@pytest.mark.django_db(transaction=True)
def test_read_back_reaches_the_model_without_entering_state():
    chunk = _seed_chunks(reps=70, count=1)[0]
    assert len(chunk.text) > int(settings.HARNESS["spill_max_inline_chars"])

    run = _run("他最近对市场怎么看")
    chat = ReadBackChat(chunk.pk)
    saver = MemorySaver()

    state = graph.run_question(
        run, chat=chat, adjudicate=lambda _q: "retrieval", checkpointer=saver
    )

    # 检索结果只给到预览，模型这才需要按 ref 取回
    assert len(chat.specialist_calls) == 3
    assert chunk.text not in json.dumps(chat.specialist_calls[1], ensure_ascii=False)
    assert "已外置" in json.dumps(chat.specialist_calls[1], ensure_ascii=False)

    # 取回的原文必须真的进到下一次请求：把取回结果再外置一次等于没取到
    assert chunk.text in json.dumps(chat.specialist_calls[2], ensure_ascii=False)

    # 但它不写回执行状态
    assert chunk.text not in json.dumps(state, ensure_ascii=False)
    assert SpilledResult.objects.filter(run=run, tool=tools.TOOL_READ).count() == 0

    read = RunEvent.objects.filter(
        run=run, kind=RunEvent.Kind.TOOL_RESULT, payload__tool=tools.TOOL_READ
    ).first()
    assert read is not None
    assert read.payload["spilled"] is False
    assert read.payload["inline_chars"] == read.payload["chars"]
