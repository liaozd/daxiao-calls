"""解析降级接到角色图上（task 4.8）。

格式错误是可恢复的控制流：回灌错误让模型自纠；连续到达上限则以可解释拒答结束，
MUST NOT 抛穿整轮，也 MUST NOT 让作答者对着不可信的输出编一段。
"""

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, llm, tools
from tests.agent_fakes import VERIFIER_MARK, answer_json, source

pytestmark = pytest.mark.db

SPECIALIST_MARK = "你是检索专员"
OPEN_QUESTION = "他最近对市场怎么看"
GARBAGE = "我查了两轮，找到了不少关于底部的说法，具体你自己看吧"
VALID = json.dumps(
    {"found": True, "notes": "两条候选片段都提到三千三百点", "refs": ["chunk:7", "大概是第一期"]},
    ensure_ascii=False,
)


def _run() -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(user=user, question=OPEN_QUESTION, thread_id=uuid.uuid4().hex)


def _registry() -> dict:
    def hits(args, ctx):
        return tools.ToolResult(
            "[1] ref=chunk:7 bv=BV1aaaa 2026-01-05\n他反复说三千三百点是钻石底",
            {
                "hits": [
                    {
                        "ref": "chunk:7",
                        "chunk_id": 7,
                        "preview": "他反复说三千三百点是钻石底",
                        "chars": 24,
                        "locator": {"corpus": "lidaxiao", "bv": "BV1aaaa"},
                        "external_id": "BV1aaaa",
                        "title": "标题",
                        "published_at": "2026-01-05",
                        "score": 0.3,
                        "channels": ["keyword"],
                    }
                ],
                "vector_available": False,
                "low_relevance": 0,
            },
        )

    registry = tools.build_registry()
    registry[tools.TOOL_SEARCH] = tools.ToolSpec(
        name=tools.TOOL_SEARCH, description="测试检索", parameters={}, handler=hits
    )
    return registry


class ChattyLoop:
    """先要一次工具，然后按 `terminal_texts` 依次给出终末输出。"""

    def __init__(self, terminal_texts: list[str]):
        self.terminal_texts = terminal_texts
        self.specialist_calls: list = []
        self.terminal_turns = 0
        self.origin = source()

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if SPECIALIST_MARK not in system:
            text = (
                '{"checks": []}'
                if VERIFIER_MARK in system
                else answer_json(
                    "他反复说三千三百点是钻石底",
                    quote=self.origin.text,
                    ref=f"chunk:{self.origin.pk}",
                )
            )
            return llm.ChatResult(
                text=text,
                usage=llm.Usage(input_tokens=30, output_tokens=9, cost_micros=5),
                model="fake-model",
            )
        self.specialist_calls.append(list(messages))
        if self.terminal_turns == 0:
            self.terminal_turns += 1
            return llm.ChatResult(
                text="",
                tool_calls=[
                    llm.ToolCall(
                        call_id="call-1", name=tools.TOOL_SEARCH, arguments='{"query": "底部"}'
                    )
                ],
                usage=llm.Usage(input_tokens=20, output_tokens=4, cost_micros=3),
                model="fake-model",
            )
        text = self.terminal_texts[min(self.terminal_turns - 1, len(self.terminal_texts) - 1)]
        self.terminal_turns += 1
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=25, output_tokens=10, cost_micros=4),
            model="fake-model",
        )


def _events(run: Run, kind: str) -> list[RunEvent]:
    return list(RunEvent.objects.filter(run=run, kind=kind).order_by("seq"))


def _specialist_end(run: Run) -> dict:
    return RunEvent.objects.get(
        run=run, stage="specialist", kind=RunEvent.Kind.STAGE_END
    ).payload


@pytest.mark.django_db
def test_first_format_error_is_fed_back_for_self_correction(settings):
    run = _run()
    chat = ChattyLoop([GARBAGE, VALID])

    state = graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_registry(),
    )

    invalid = _events(run, RunEvent.Kind.INVALID_FORMAT)
    assert len(invalid) == 1
    payload = invalid[0].payload
    assert payload["attempt"] == 1
    assert payload["max_retries"] == int(settings.HARNESS["max_format_retries"])
    assert payload["violations"] == ["输出不是合法 JSON"]
    assert payload["excerpt"] == GARBAGE

    # 错误说明进了下一次请求：模型据此自纠，而不是被静默重试
    feedback = json.dumps(chat.specialist_calls[2], ensure_ascii=False)
    assert "输出不是合法 JSON" in feedback
    assert GARBAGE in feedback  # 上一条原样留在历史里，自纠不是抹掉重来

    assert state["retrieval_notes"] == "两条候选片段都提到三千三百点"
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert _specialist_end(run)["format_retries"] == 1


@pytest.mark.django_db
def test_repeated_format_failures_end_in_a_refusal_not_an_exception(settings):
    settings.HARNESS = {**settings.HARNESS, "max_format_retries": 1}
    run = _run()
    chat = ChattyLoop([GARBAGE])

    graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_registry(),
    )

    # 上限 1 次自纠：第 2 次失败即收尾，不会一路问到底
    assert len(_events(run, RunEvent.Kind.INVALID_FORMAT)) == 2
    assert chat.terminal_turns == 3

    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == Run.Refusal.INSUFFICIENT
    assert "不合契约" in run.refusal_reason
    assert run.answer == ""

    refused = _events(run, RunEvent.Kind.REFUSAL)
    assert refused and refused[0].stage == "specialist"
    assert refused[0].payload["evidence"]["missing"] == "符合输出契约的检索结论"

    # 已经没法可信了，就不必再让作答者与校验者编一段
    stages = [
        (event.stage, event.kind)
        for event in RunEvent.objects.filter(
            run=run, kind__in=[RunEvent.Kind.STAGE_START, RunEvent.Kind.STAGE_END]
        ).order_by("seq")
    ]
    assert ("answerer", "stage_start") not in stages
    assert stages[-1] == ("specialist", "stage_end")


@pytest.mark.django_db
def test_unjudgeable_refs_are_recorded_as_explicit_unknowns(settings):
    run = _run()

    graph.run_question(
        run,
        chat=ChattyLoop([VALID]),
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=_registry(),
    )

    payload = _specialist_end(run)
    assert payload["refs"] == 1
    assert payload["unknown_refs"] == 1
    assert payload["found"] is True
    assert payload["format_retries"] == 0
