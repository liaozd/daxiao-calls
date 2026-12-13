"""闸门反馈修订（specs/answer-grounding「闸门反馈修订」「修订留痕」）。

修订回边让「发布得了但不够干净」的答案被打回重做，而不是只在定稿上删字。
三类触发（部分引用被剔除 / 裁定措辞不一致 / 部分数字不符）各有一条用例；
拒答路径（全部引用被剔除）不触发修订 —— 拒答语义不因修订机制改变。
"""

import json
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, llm
from apps.kb.models import IndexBar
from tests.agent_fakes import ANSWERER_MARK, VERIFIER_MARK, answer_json, source

pytestmark = pytest.mark.db

QUESTION = "李大霄说过3300点是底部吗"
ANSWER = "三千三百点是他当时说的底部"


def _run(question: str = QUESTION) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


def _bars():
    """一小段行情：3300 在第 31 个交易日被触及（3310），随后回落到 3100。"""
    start = date(2024, 6, 3)
    rows = []
    day = start
    for index in range(45):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        close = "3200.00" if index < 30 else ("3310.00" if index < 40 else "3100.00")
        rows.append(
            IndexBar(
                date=day,
                open=Decimal(close),
                high=Decimal(close),
                low=Decimal(close),
                close=Decimal(close),
            )
        )
        day += timedelta(days=1)
    return IndexBar.objects.bulk_create(rows)


def _stage_starts(run: Run) -> list[tuple[str, int]]:
    return [
        (event.stage, event.payload.get("attempt") or 1)
        for event in RunEvent.objects.filter(run=run, kind=RunEvent.Kind.STAGE_START)
        .order_by("seq")
    ]


def _answer_payload(answer: str, chat: "ScriptedChat") -> str:
    return json.dumps(
        {
            "answer": answer,
            "citations": [
                {"quote": chat.origin.text, "locator": f"chunk:{chat.origin.pk}",
                 "label": "self_assertion"}
            ],
        },
        ensure_ascii=False,
    )


class ScriptedChat:
    """作答者第一稿按脚本给，修订稿起给干净答案；校验者交空清单。"""

    def __init__(self, first_draft: str):
        self.origin = source()
        self.first_draft = first_draft
        self.answer_turns = 0
        self.prompts_seen: list[str] = []

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        # 记 system + user：修订要求写在 user 内容里，只记 system 会漏掉它
        user = str(messages[1]["content"]) if len(messages) > 1 else ""
        self.prompts_seen.append(system + "\n" + user)
        if VERIFIER_MARK in system:
            text = json.dumps({"checks": []}, ensure_ascii=False)
        elif ANSWERER_MARK in system:
            self.answer_turns += 1
            text = self.first_draft if self.answer_turns == 1 else self.clean_draft()
        else:
            text = json.dumps(
                {"found": True, "notes": "一轮即够", "refs": [f"chunk:{self.origin.pk}"]},
                ensure_ascii=False,
            )
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42),
            model="fake-model",
        )

    def clean_draft(self) -> str:
        return answer_json(ANSWER, quote=self.origin.text, ref=f"chunk:{self.origin.pk}")


@pytest.mark.django_db
def test_partial_citation_drop_triggers_a_revision():
    """部分引用被剔除：打回重做，首稿判定事件保留，修订稿逐条重新判定。"""
    run = _run()
    chat = ScriptedChat("")
    chat.first_draft = json.dumps(
        {
            "answer": ANSWER,
            "citations": [
                {"quote": chat.origin.text, "locator": f"chunk:{chat.origin.pk}",
                 "label": "self_assertion"},
                {"quote": "这是一句不在语料里的话", "locator": "chunk:999999",
                 "label": "self_assertion"},
            ],
        },
        ensure_ascii=False,
    )
    state = graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                               checkpointer=MemorySaver())

    # 两轮作答，轮次落在阶段事件上
    starts = _stage_starts(run)
    assert ("answerer", 1) in starts and ("answerer", 2) in starts

    revisions = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION)
    assert revisions.count() == 1
    payload = revisions.first().payload
    assert payload["attempt"] == 2
    assert payload["triggers"][0]["kind"] == "partial_citations_dropped"

    # 首稿与修订稿的引用判定事件都在：首稿 unlocatable，修订稿 verbatim
    verdicts = [
        event.payload.get("verdict")
        for event in RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION, stage="gate")
    ]
    assert "unlocatable" in verdicts
    assert "verbatim" in verdicts

    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert state["answer"] == ANSWER


@pytest.mark.django_db
def test_verdict_wording_trigger_revises_toward_the_computed_verdict():
    """裁定措辞与计算不符：打回修订，修订要求里带着触发依据。

    语料不含点位 → 无核对 → 无已兑现裁定 → 「说对了」没有极性支持。
    """
    run = _run()
    chat = ScriptedChat("")
    chat.first_draft = _answer_payload("他当时说对了。", chat)
    graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                       checkpointer=MemorySaver())

    revisions = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION)
    assert revisions.count() == 1
    triggers = revisions.first().payload["triggers"]
    assert triggers[0]["kind"] == "verdict_wording"
    # 修订稿的提示词里带着回灌依据
    assert any("verdict_wording" in prompt for prompt in chat.prompts_seen[1:])

    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED


@pytest.mark.django_db(transaction=True)
def test_numbers_mismatch_trigger_comes_from_the_verifier():
    """答案数字与工具计算不符：verifier 记触发，剔除安全网照旧先发生。

    transaction=True：核对工具在自己的线程与连接里读行情，看不见外层测试
    事务里未提交的行 —— 与 test_tracing.py 同一约束。
    """
    _bars()
    run = _run()
    plan = json.dumps(
        {
            "checks": [
                {
                    "claim": "30个交易日内涨了10%",
                    "tool": "market_change",
                    "args": {"date": "2024-06-03", "trading_days": 30},
                },
                {
                    "claim": "区间最低3200",
                    "tool": "query_market",
                    "args": {"date_from": "2024-06-03", "date_to": "2024-06-30"},
                },
            ]
        },
        ensure_ascii=False,
    )

    class NumbersChat(ScriptedChat):
        """校验者只在首轮交含不符数字的计划：修订稿是干净答案，重排后无核对。"""

        def __init__(self, first_draft: str):
            super().__init__(first_draft)
            self.verifier_turns = 0

        def __call__(self, messages, **kwargs):
            if VERIFIER_MARK in messages[0]["content"]:
                self.verifier_turns += 1
                text = plan if self.verifier_turns == 1 else '{"checks": []}'
                return llm.ChatResult(
                    text=text,
                    usage=llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42),
                    model="fake-model",
                )
            return super().__call__(messages, **kwargs)

    chat = NumbersChat("")
    chat.first_draft = _answer_payload(f"{ANSWER}，30个交易日内涨了10%。", chat)
    graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                       checkpointer=MemorySaver())

    revisions = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION)
    assert revisions.count() == 1
    kinds = [t["kind"] for t in revisions.first().payload["triggers"]]
    assert "numbers_mismatch" in kinds
    # 首稿的不符数字已按安全网剔除；修订稿是干净答案
    run.refresh_from_db()
    assert "10%" not in run.answer
    assert run.status == Run.Status.ANSWERED


@pytest.mark.django_db
def test_all_citations_dropped_refuses_without_revision():
    """全部引用被剔除：既有拒答语义，不进入修订。"""
    run = _run()
    chat = ScriptedChat(
        json.dumps(
            {
                "answer": ANSWER,
                "citations": [
                    {"quote": "这句不在语料里", "locator": "chunk:999999",
                     "label": "self_assertion"}
                ],
            },
            ensure_ascii=False,
        )
    )
    graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                       checkpointer=MemorySaver())

    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.CITATIONS_DROPPED
    assert RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION).count() == 0


@pytest.mark.django_db
def test_revision_limit_and_annotation_when_wording_persists():
    """修订上限用尽仍不一致：追加系统标注后照常发布，不出现第三轮。"""
    run = _run()
    chat = ScriptedChat("")
    chat.first_draft = _answer_payload("他当时说对了。", chat)
    chat.clean_draft = lambda: _answer_payload("他当时说对了。", chat)  # 修订永远修不好
    state = graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                               checkpointer=MemorySaver())

    assert RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION).count() == 1
    starts = _stage_starts(run)
    assert ("answerer", 1) in starts and ("answerer", 2) in starts
    assert ("answerer", 3) not in starts
    # 残留问题写进 FINAL，评测据此计不一致
    final = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.FINAL).order_by("-seq").first()
    assert final.payload["revisions"] == 1
    assert final.payload["residual_issues"] == 1
    assert "以系统核对结论为准" in state["answer"]
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED


@pytest.mark.django_db
def test_revision_shares_the_answerer_budget(settings):
    """修订调用共享作答者预算：请求数用尽时修订终止，保留上一稿照常发布。"""
    settings.HARNESS = {
        **settings.HARNESS,
        "answerer": {"max_requests": 1, "max_input_tokens": 40_000, "max_revisions": 1},
    }
    run = _run()
    chat = ScriptedChat("")
    chat.first_draft = _answer_payload("他当时说对了。", chat)
    state = graph.run_question(run, chat=chat, adjudicate=lambda _q: "retrieval",
                               checkpointer=MemorySaver())

    # 首稿用掉唯一的一次请求；修订轮的请求被预算拦下 → 保留上一稿
    assert RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION).count() == 1
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert state["answer"].startswith("他当时说对了")
    # 上一稿带着措辞问题进入终稿：修订没跑成，系统标注必须补上
    assert "以系统核对结论为准" in state["answer"]
