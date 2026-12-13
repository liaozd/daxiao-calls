"""角色图骨架（task 4.2）。

验证对象是结构而不是模型质量：五个阶段按序落事件、检查点线程与运行一一对应。
模型与检索都用替身，否则「阶段顺序」这件事会被凭据缺失绑住，没法在无凭据环境验证。
"""

import uuid

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, llm
from tests.agent_fakes import ANSWERER_MARK, VERIFIER_MARK, answer_json, source

pytestmark = pytest.mark.db

# 带点位 + 核验意图：路由走确定性门，检索角色只做一次确定性检索
STRUCTURED_QUESTION = "李大霄说过3300点是底部吗"
# 规则判不出：路由问模型，检索角色进入工具循环
OPEN_QUESTION = "他最近对市场怎么看"

SPECIALIST_MARK = "你是检索专员"


def _run(question: str = STRUCTURED_QUESTION) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


ANSWER = "三千三百点是他当时说的底部"


class FakeChat:
    """按角色给合契约的输出：作答者交引用，校验者交核对清单。"""

    def __init__(self, *, fail_specialist: bool = False):
        self.fail_specialist = fail_specialist
        self.calls: list = []
        self.origin = None

    def __call__(self, messages, **kwargs):
        self.calls.append(messages)
        system = messages[0]["content"]
        if self.fail_specialist and SPECIALIST_MARK in system:
            raise RuntimeError("检索层炸了")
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
            usage=llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42),
            model="fake-model",
        )


def _stage_events(run: Run) -> list[tuple[str, str]]:
    return [
        (event.stage, event.kind)
        for event in RunEvent.objects.filter(
            run=run, kind__in=[RunEvent.Kind.STAGE_START, RunEvent.Kind.STAGE_END]
        ).order_by("seq")
    ]


@pytest.mark.django_db
def test_structured_question_walks_six_stages_in_order():
    """带点位的问题先进核对再作答：判断必须先于作答（specs/evidence-judgment）。

    空语料下规则成帧找不到含点位读法的原话行，核对零断言直通作答 ——
    但阶段仍然发生：问题里有点位这件事本身就该被日志看见。
    """
    run = _run()
    chat = FakeChat()
    chat.origin = source()

    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert _stage_events(run) == [
        ("router", "stage_start"),
        ("router", "stage_end"),
        ("specialist", "stage_start"),
        ("specialist", "stage_end"),
        ("adjudicate", "stage_start"),
        ("adjudicate", "stage_end"),
        ("answerer", "stage_start"),
        ("answerer", "stage_end"),
        ("gate", "stage_start"),
        ("gate", "stage_end"),
        ("verifier", "stage_start"),
        ("verifier", "stage_end"),
    ]

    events = list(RunEvent.objects.filter(run=run).order_by("seq"))
    assert [event.seq for event in events] == list(range(len(events)))
    # 阶段事件之外只有收尾的 final：检索阶段的事件由 4.4 的用例覆盖
    assert [(event.stage, event.kind) for event in events][-1] == ("verifier", "final")

    assert state["answer"] == ANSWER
    # 作答与校验各一次模型调用；核对是纯代码角色，不花钱
    assert len(chat.calls) == 2

    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert run.answer == ANSWER
    # 准入判定由真实闸门产出：引用逐字命中，无需修正
    verdicts = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION)
    assert [e.payload["verdict"] for e in verdicts if e.stage == "gate"] == ["verbatim"]
    assert run.model_name == "fake-model"
    assert run.started_at is not None and run.finished_at is not None
    assert run.route != Run.Route.UNROUTED


@pytest.mark.django_db
def test_open_question_skips_adjudication():
    """不含点位、也没有模型断言的问题不进核对：不给它凭空增加一对阶段事件。"""
    run = _run(OPEN_QUESTION)
    chat = FakeChat()
    chat.origin = source()

    graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                       checkpointer=MemorySaver())

    assert "adjudicate" not in [stage for stage, _ in _stage_events(run)]


@pytest.mark.django_db
def test_stage_end_carries_usage_and_real_gate_markers():
    """用量落在事件里（第 6 组据此归集成本），准入与校验必须是真判定。"""
    run = _run()
    chat = FakeChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    ends = {
        event.stage: event.payload
        for event in RunEvent.objects.filter(run=run, kind=RunEvent.Kind.STAGE_END)
    }
    assert ends["answerer"]["input_tokens"] == 11
    assert ends["answerer"]["output_tokens"] == 7
    assert ends["answerer"]["cost_micros"] == 42
    assert ends["answerer"]["purpose"] == "answer"
    # 空库下语义通道不可用，与「没找到」必须能分开
    assert ends["specialist"]["vector_available"] is False
    # 直通桩已被真实闸门替换：桩标记不再出现，判定改由引用与核对结果说话
    assert "stub" not in ends["gate"]
    assert "stub" not in ends["verifier"]
    assert ends["gate"]["accepted"] == 1
    assert ends["verifier"]["purpose"] == "verify"


@pytest.mark.django_db
def test_failed_stage_leaves_a_marker_then_propagates():
    """阶段炸了也要留 stage_end，否则回放时会出现一段「进去了没出来」的黑洞。"""
    run = _run(OPEN_QUESTION)

    with pytest.raises(RuntimeError):
        graph.run_question(
            run,
            chat=FakeChat(fail_specialist=True),
            adjudicate=lambda _question: "retrieval",
            checkpointer=MemorySaver(),
        )

    events = list(RunEvent.objects.filter(run=run).order_by("seq"))
    assert [(event.stage, event.kind) for event in events][-3:] == [
        ("specialist", "stage_start"),
        ("specialist", "stage_end"),
        ("router", "final"),
    ]
    assert events[-2].payload["error_type"] == "RuntimeError"
    assert events[-1].payload["outcome"] == "failed"

    # 崩掉的运行必须落到终态，留在「执行中」会让队列与界面都以为它还活着
    run.refresh_from_db()
    assert run.status == Run.Status.FAILED
    assert "RuntimeError" in run.error


@pytest.mark.django_db
def test_stage_events_carry_the_answer_attempt():
    """修订让同一阶段经过多次：阶段事件带轮次，回放据此区分首稿与修订稿。

    未进入修订的状态缺 attempt 字段，按 1 处理 —— 默认路径的事件形状不变。
    """
    run = _run()

    def passthrough(state, **deps):
        return {}, {"passed": True}

    node = graph._node("gate", passthrough)
    node({"run_id": run.pk})
    node({"run_id": run.pk, "answer_attempt": 2})

    starts = list(RunEvent.objects.filter(run=run, kind=RunEvent.Kind.STAGE_START).order_by("seq"))
    ends = list(RunEvent.objects.filter(run=run, kind=RunEvent.Kind.STAGE_END).order_by("seq"))
    assert [event.payload["attempt"] for event in starts] == [1, 2]
    assert [event.payload["attempt"] for event in ends] == [1, 2]


@pytest.mark.django_db
@pytest.mark.usefixtures("close_checkpoint_pools")
def test_checkpoint_thread_is_bound_to_the_run():
    run = _run()
    saver = graph.make_checkpointer()
    chat = FakeChat()
    chat.origin = source()

    graph.run_question(run, chat=chat, checkpointer=saver)

    checkpoint = saver.get_tuple({"configurable": {"thread_id": run.thread_id}})
    assert checkpoint is not None
    assert checkpoint.config["configurable"]["thread_id"] == run.thread_id
    assert checkpoint.checkpoint["channel_values"]["answer"] == ANSWER

    # 另一条运行不会出现在这条线程里：一一对应是续跑（4.9）的前提
    other = _run("他怎么看三千点")
    assert saver.get_tuple({"configurable": {"thread_id": other.thread_id}}) is None


def test_answerer_content_carries_verdicts_and_numbers_pass_reconcile():
    """核对结果进入作答上下文（specs/evidence-judgment「裁定先于作答」）；
    答案复述裁定数字时不被数字网关剔除。"""
    state = {
        "question": "3300点他说过吗",
        "hits": [],
        "verdicts": [
            {
                "claim": "我认为这个位置是底部的区域",
                "kind": "level",
                "level": 3300,
                "claim_date": "2024-06-15",
                "verdict": "fulfilled",
                "reason": "",
                "caliber": "问答口径",
                "windows": [
                    {"window": 30, "status": "fulfilled", "first_touch": "2024-07-01"},
                    {"window": 90, "status": "unfulfilled"},
                ],
            }
        ],
    }

    content = graph._answerer_content(state)
    assert "系统核对结果" in content
    assert "3300" in content and "已触及（首次 2024-07-01）" in content
    assert "尚未到期不得说成未兑现" in content

    # 复述裁定事实的断言：数字全部落在核对计算值里 → confirmed 而非 contradicted
    verdict, unmatched = graph._reconcile(
        "3300点在30个交易日内被触及，90个交易日内未兑现",
        graph._verdict_numbers(state),
    )
    assert verdict == "confirmed" and unmatched == []
