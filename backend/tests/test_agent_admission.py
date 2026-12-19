"""准入与校验接入角色图（task 5.8）。

直通桩换成真实闸门后必须看得见的几件事：每条引用的判定单独落事件、被剔除的引用
不能发布、越界表述在逐字校验通过后仍会被拦、数字与系统计算不符时以计算为准、
未经代码确认的宣目不进统计口径。
"""

import json
import uuid
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, llm, tools
from apps.kb.models import IndexBar
from tests.agent_fakes import QUOTE, VERIFIER_MARK, source

pytestmark = pytest.mark.db

ANSWER = "他说过这个位置是钻石底"
FABRICATED = "他说明天一定会涨到一万点，全仓买入别犹豫"


def _run(question: str = "李大霄说过3300点是底部吗") -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=question, thread_id=uuid.uuid4().hex)


class ScriptedChat:
    def __init__(self, *, citations: list[dict], answer: str = ANSWER, checks=None):
        self.answer = answer
        self.citations = citations
        self.checks = checks
        self.verifier_calls: list = []

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            self.verifier_calls.append(messages)
            text = json.dumps({"checks": self.checks or []}, ensure_ascii=False)
        else:
            text = json.dumps(
                {"answer": self.answer, "citations": self.citations}, ensure_ascii=False
            )
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=12, output_tokens=8, cost_micros=25),
            model="fake-model",
        )


def _citation(quote: str, origin, **extra) -> dict:
    return {"quote": quote, "locator": f"chunk:{origin.pk}", **extra}


def _ask(run: Run, chat: ScriptedChat):
    return graph.run_question(
        run, chat=chat, adjudicate=lambda _q: "retrieval", checkpointer=MemorySaver()
    )


@pytest.fixture(autouse=True)
def _single_pass(settings):
    """本文件的主体是准入与校验的判定机制；修订回边会把每轮断言翻倍。

    在这里显式关掉修订 —— 回边自身的行为（触发、轮次、上限、预算共享）
    在 test_agent_revision_db.py 里单独验。
    """
    settings.HARNESS = {
        **settings.HARNESS,
        "answerer": {**settings.HARNESS["answerer"], "max_revisions": 0},
    }


def _gate_verdicts(run: Run) -> list[tuple[str, str]]:
    return [
        (event.payload["verbatim"][:6], event.payload["verdict"])
        for event in RunEvent.objects.filter(run=run, stage="gate", kind="citation").order_by(
            "seq"
        )
    ]


@pytest.mark.django_db
def test_each_citation_gets_its_own_verdict_and_only_verbatim_ones_are_kept():
    origin = source()
    rewritten = QUOTE.replace("钻石底", "黄金底")  # 一字之差，落在 ASR 容差内
    run = _run()
    chat = ScriptedChat(
        citations=[
            _citation(QUOTE, origin, label="self_assertion"),
            _citation(rewritten, origin, label="self_assertion"),
            _citation(FABRICATED, origin, label="self_assertion"),
        ]
    )

    state = _ask(run, chat)

    verdicts = _gate_verdicts(run)
    assert len(verdicts) == 3
    assert sorted(verdict for _, verdict in verdicts) == [
        "asr_corrected",
        "not_verbatim",
        "verbatim",
    ]
    # 逐字命中的那条原样保留；被纠正的那条原文回填、模型写法另存为修正
    as_is = [c for c in state["citations"] if not c["corrected"]]
    corrected_kept = [c for c in state["citations"] if c["corrected"]]
    assert len(as_is) == 1 and as_is[0]["verbatim"] == QUOTE
    assert len(corrected_kept) == 1
    assert corrected_kept[0]["corrected"] == rewritten
    # 纠正的依据只能是源文本：回填后的原文与逐字命中那条一致
    assert corrected_kept[0]["verbatim"] == QUOTE
    assert all(c["verbatim"] != FABRICATED for c in state["citations"])

    end = RunEvent.objects.get(run=run, stage="gate", kind="stage_end").payload
    assert end["accepted"] == 2
    assert end["dropped"] == 1
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED


@pytest.mark.django_db
def test_all_citations_dropped_refuses_instead_of_publishing_an_ungrounded_answer():
    origin = source()
    run = _run()

    _ask(run, ScriptedChat(citations=[_citation(FABRICATED, origin)]))

    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.CITATIONS_DROPPED
    assert run.answer == ""
    refusal_event = RunEvent.objects.get(run=run, stage="gate", kind="refusal")
    assert "改写" in refusal_event.payload["evidence"]["dropped_reasons"][0]
    # 没通过准入就不必再核对数字
    assert not RunEvent.objects.filter(run=run, stage="verifier", kind="stage_start")


@pytest.mark.django_db
def test_prescriptive_advice_is_blocked_even_when_the_citation_is_verbatim():
    origin = source()
    run = _run()

    _ask(
        run,
        ScriptedChat(
            answer="综合判断，建议满仓买入不要犹豫。",
            citations=[_citation(QUOTE, origin)],
        ),
    )

    blocked = RunEvent.objects.filter(run=run, stage="gate", kind="grounding_block")
    assert blocked and blocked[0].payload["rule"] == "未归因的操作建议"
    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.OUT_OF_SCOPE
    assert not RunEvent.objects.filter(run=run, stage="verifier", kind="stage_start")


@pytest.mark.django_db(transaction=True)
def test_numbers_are_recomputed_by_code_and_contradicted_claims_are_marked():
    origin = source()
    IndexBar.objects.create(
        date=date(2026, 1, 5),
        open=Decimal("3300.00"),
        high=Decimal("3350.00"),
        low=Decimal("3280.00"),
        close=Decimal("3310.00"),
    )
    run = _run()
    chat = ScriptedChat(
        answer="他说这个位置是钻石底，区间收盘报3400点。",
        citations=[_citation(QUOTE, origin)],
        checks=[
            {
                "claim": "区间收盘报3400点",
                "tool": tools.TOOL_MARKET,
                "args": {"date_from": "2026-01-01", "date_to": "2026-01-31"},
            },
            {
                "claim": "当日收盘3310点",
                "tool": tools.TOOL_MARKET,
                "args": {"date_from": "2026-01-05", "date_to": "2026-01-05"},
            },
        ],
    )

    state = _ask(run, chat)

    assert chat.verifier_calls, "校验角色真的被问过"
    contradicted = RunEvent.objects.filter(
        run=run, stage="verifier", kind="grounding_block", payload__gate="numeric"
    )
    assert len(contradicted) == 1
    assert contradicted[0].payload["numbers"] == ["3400"]

    verdicts = {c["claim"]: c["verdict"] for c in state["checks"]}
    assert verdicts["区间收盘报3400点"] == "contradicted"
    assert verdicts["当日收盘3310点"] == "confirmed"

    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    # 被代码否掉的结论从答案正文里剔除，只在系统核算的痕迹里留得住
    body, _, note = run.answer.partition("（系统核算）")
    assert "3400" not in body
    assert body.strip() == "他说这个位置是钻石底"
    assert "3400" in note
    assert "已从答案中剔除" in run.answer


@pytest.mark.django_db
def test_a_claim_the_code_cannot_confirm_stays_out_of_the_statistics():
    """「站上了」是描述已发生的行情，不是本人宣目：模型标签被代码否决。"""
    origin = source("大盘成功站上了3300点")
    run = _run()

    claim = "大盘成功站上了3300点"
    state = _ask(run, ScriptedChat(citations=[_citation(claim, origin, label="self_assertion")]))

    citation = state["citations"][0]
    assert citation["label"] == "market_description"
    assert citation["label_overridden"] is True
    assert citation["label_counted"] is False

    labelled = RunEvent.objects.get(run=run, stage="verifier", kind="citation")
    assert labelled.payload["model_label"] == "self_assertion"
    assert labelled.payload["label"] == "market_description"
    assert "站上了" in labelled.payload["signals"]
