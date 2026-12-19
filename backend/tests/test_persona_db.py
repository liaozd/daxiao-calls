"""分身层的数据层与图执行（persona-qa-mode tasks 1.1 / 1.3 / 3.1 / 3.4 / 3.5 / 4.1–4.3 / 5.1）。

分身层嵌入五角色流水线之后：模式只改变呈现层自由度，路由与拒答判定不变；
降级链保证任何润色层问题都不改变「这次运行有正确结论」。事件与成本的归属
沿用既有口径 —— persona 事件按全局 seq 追加，成本计入同一运行。
"""

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, persona_eval, projection
from apps.agent.tasks import run_question_task
from tests.agent_fakes import ANSWERER_MARK, VERIFIER_MARK, source
from tests.test_agent_graph import ANSWER, STRUCTURED_QUESTION

pytestmark = pytest.mark.django_db

PERSONA_MARK = "【保护片段协议】"


def _run(mode: Run.Mode = Run.Mode.PERSONA, question: str = STRUCTURED_QUESTION) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    return Run.objects.create(
        user=user, question=question, mode=mode, thread_id=uuid.uuid4().hex
    )


def persona_json(*, prose: str, quote: str, cite: int = 1) -> str:
    """按保护片段协议的润色输出。"""
    styled = f"{prose}⟦引{cite}⟧{quote}⟦/引⟧"
    return json.dumps({"styled": styled, "spans": [{"cite": cite}]}, ensure_ascii=False)


class PersonaChat:
    """五角色 + 分身润色的替身：按系统提示词的标记分发合契约的输出。

    persona_mode 控制润色层交什么：ok（合法）、no_marker（缺标记）、
    advice（散文带操作建议）、raise（润色阶段抛错，验降级不炸运行）。
    """

    def __init__(self, *, persona_mode: str = "ok"):
        self.persona_mode = persona_mode
        self.origin = None
        self.persona_calls = 0

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            return _result('{"checks": []}')
        if ANSWERER_MARK in system:
            return _result(
                json.dumps(
                    {
                        "answer": ANSWER,
                        "citations": [
                            {
                                "quote": self.origin.text,
                                "locator": f"chunk:{self.origin.pk}",
                                "label": "self_assertion",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
            )
        if PERSONA_MARK in system:
            self.persona_calls += 1
            if self.persona_mode == "no_marker":
                return _result(
                    json.dumps({"styled": "纯散文没有引用标记", "spans": [{"cite": 1}]})
                )
            if self.persona_mode == "advice":
                return _result(
                    persona_json(
                        prose="朋友们，我建议你现在买入。",
                        quote=self.origin.text,
                    )
                )
            return _result(
                persona_json(prose="朋友们，这个位置的道理当年讲过。", quote=self.origin.text)
            )
        return _result(ANSWER)


def _result(text: str):
    from apps.agent.services import llm

    return llm.ChatResult(
        text=text,
        usage=llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42),
        model="fake-model",
    )


def _last_gate(run: Run) -> RunEvent:
    return (
        RunEvent.objects.filter(run=run, kind=RunEvent.Kind.PERSONA_GATE)
        .order_by("-seq")
        .first()
    )


def _stage_events(run: Run) -> list[tuple[str, str]]:
    return [
        (event.stage, event.kind)
        for event in RunEvent.objects.filter(
            run=run, kind__in=[RunEvent.Kind.STAGE_START, RunEvent.Kind.STAGE_END]
        ).order_by("seq")
    ]


# ============================================================== 模式与事件归属


def test_mode_defaults_to_grounded_and_persists():
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    grounded = Run.objects.create(user=user, question="q", thread_id=uuid.uuid4().hex)
    assert grounded.mode == Run.Mode.GROUNDED
    persona_run = _run()
    persona_run.refresh_from_db()
    assert persona_run.mode == Run.Mode.PERSONA


def test_grounded_mode_has_identical_event_sequence_and_no_persona_calls():
    """默认模式不进润色节点、不发生任何润色调用；阶段序列即判断链路的默认形状。"""
    run = _run(mode=Run.Mode.GROUNDED)
    chat = PersonaChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())
    assert chat.persona_calls == 0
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
    assert not RunEvent.objects.filter(run=run, kind__in=[
        RunEvent.Kind.PERSONA_REWRITE,
        RunEvent.Kind.PERSONA_GATE,
    ]).exists()


def test_persona_mode_appends_rewrite_and_gate_events_with_continuous_seq():
    run = _run()
    chat = PersonaChat()
    chat.origin = source()
    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    events = list(RunEvent.objects.filter(run=run).order_by("seq"))
    kinds = [event.kind for event in events]
    assert RunEvent.Kind.PERSONA_REWRITE in kinds
    assert RunEvent.Kind.PERSONA_GATE in kinds
    # 全局 seq 连续无断号：断线重放不缺段的前提
    assert [event.seq for event in events] == list(range(len(events)))
    # 润色阶段发生在校验之后、终局之前
    stage_order = [event.stage for event in events if event.kind == RunEvent.Kind.STAGE_START]
    assert stage_order[-1] == "persona"
    # 复核裁定为「应用润色稿」，答案替换为去标记的成稿
    gate = _last_gate(run)
    assert gate.payload["outcome"] == "applied"
    assert "⟦引" not in state["answer"]
    assert chat.origin.text in state["answer"]
    assert state["persona_applied"] is True
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED


def test_persona_cost_is_collected_into_the_same_run():
    run = _run()
    chat = PersonaChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())
    run.refresh_from_db()
    # 结构化路由走确定性门不问模型；检索角色在结构化路径上也是确定性查询。
    # 三次模型调用：作答、校验、润色，全部计入同一运行
    assert run.token_in == 33


# ============================================================== 降级链


def test_degrades_to_original_answer_on_invalid_marker_protocol():
    # 请求数放宽到 4：让格式自纠跑完，验「协议不合规的产物」这条降级路
    harness = dict(__import__("django.conf", fromlist=["settings"]).settings.HARNESS)
    harness["persona"] = {"max_requests": 4, "max_input_tokens": 40_000}
    with override_settings(HARNESS=harness):
        run = _run()
        chat = PersonaChat(persona_mode="no_marker")
        chat.origin = source()
        state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert state["answer"] == ANSWER  # 原溯源答案原样发布
    assert "persona_applied" not in state
    gate = _last_gate(run)
    assert gate.payload["outcome"] == "degraded"
    assert gate.payload["reason"] == "润色稿不符合保护片段协议"
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED


def test_budget_exhaustion_mid_retries_also_degrades_with_template_reason():
    """默认请求数 2 意味着反复格式错误会在预算处被截断：同样降级，留痕原因不同。"""
    run = _run()
    chat = PersonaChat(persona_mode="no_marker")
    chat.origin = source()
    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert state["answer"] == ANSWER
    gate = _last_gate(run)
    assert gate.payload["outcome"] == "degraded"
    assert gate.payload["reason"] == "润色调用预算耗尽"


def test_degrades_on_first_person_advice_even_after_valid_styling():
    run = _run()
    chat = PersonaChat(persona_mode="advice")
    chat.origin = source()
    state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert state["answer"] == ANSWER
    gate = _last_gate(run)
    assert gate.payload["outcome"] == "degraded"
    assert gate.payload["reason"] == "复核未通过"
    assert any("散文操作建议" in finding for finding in gate.payload["findings"])


def test_degrades_when_persona_budget_exhausted_without_extra_calls():
    harness = dict(__import__("django.conf", fromlist=["settings"]).settings.HARNESS)
    harness["persona"] = {"max_requests": 0, "max_input_tokens": 0}
    with override_settings(HARNESS=harness):
        run = _run()
        chat = PersonaChat()
        chat.origin = source()
        state = graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    assert chat.persona_calls == 0  # 超限拦在请求前：不产生额外模型调用
    assert state["answer"] == ANSWER
    gate = _last_gate(run)
    assert gate.payload["outcome"] == "degraded"


def test_persona_layer_failure_never_fails_the_run():
    """润色阶段抛错只影响润色本身：运行终态仍是已作答。"""
    run = _run()
    chat = PersonaChat()
    chat.origin = source()

    def exploding(messages, **kwargs):
        if PERSONA_MARK in messages[0]["content"]:
            raise RuntimeError("润色网关超时")
        return chat(messages, **kwargs)

    state = graph.run_question(run, chat=exploding, checkpointer=MemorySaver())
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert state["answer"] == ANSWER


# ============================================================== 拒答保真


def test_refusal_in_persona_mode_keeps_template_and_skips_persona_stage():
    run = _run(question="明天北京天气怎么样")
    chat = PersonaChat()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == "not_covered"
    assert run.refusal_reason.startswith("语料未收录：")
    assert not RunEvent.objects.filter(run=run, kind__in=[
        RunEvent.Kind.PERSONA_REWRITE,
        RunEvent.Kind.PERSONA_GATE,
    ]).exists()
    assert not RunEvent.objects.filter(run=run, stage="persona").exists()


def test_gate_refusal_in_persona_mode_also_skips_persona_stage():
    """引用被全部剔除的拒答同样不进润色层：拒答没有分身口吻。"""

    class NoCitationChat(PersonaChat):
        def __call__(self, messages, **kwargs):
            system = messages[0]["content"]
            if ANSWERER_MARK in system:
                return _result(
                    json.dumps(
                        {
                            "answer": ANSWER,
                            "citations": [
                                {
                                    "quote": "语料里没有的话",
                                    "locator": "chunk:999999",
                                    "label": "self_assertion",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    )
                )
            if VERIFIER_MARK in system:
                return _result('{"checks": []}')
            if PERSONA_MARK in system:
                self.persona_calls += 1
                return _result(persona_json(prose="x", quote="y"))
            return _result(ANSWER)

    run = _run()
    chat = NoCitationChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())
    run.refresh_from_db()
    assert run.status == Run.Status.REFUSED
    assert run.refusal_kind == "citations_dropped"
    assert chat.persona_calls == 0


# ============================================================== 呈现投影


def test_run_view_persona_fields_and_disclaimers():
    run = _run()
    chat = PersonaChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    view = projection.run_view(Run.objects.get(pk=run.pk))
    assert view["persona"]["enabled"] is True
    assert view["persona"]["applied"] is True
    assert view["persona"]["fallback"] is False
    assert projection.DISCLAIMER_PERSONA in view["disclaimers"]


def test_run_view_marks_fallback_after_degradation():
    run = _run()
    chat = PersonaChat(persona_mode="no_marker")
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    view = projection.run_view(Run.objects.get(pk=run.pk))
    assert view["persona"]["enabled"] is True
    assert view["persona"]["applied"] is False
    assert view["persona"]["fallback"] is True
    assert view["persona"]["fallback_note"] == projection.PERSONA_FALLBACK_NOTE


def test_grounded_view_has_no_persona_surface():
    run = _run(mode=Run.Mode.GROUNDED)
    chat = PersonaChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    view = projection.run_view(Run.objects.get(pk=run.pk))
    assert view["persona"]["enabled"] is False
    assert projection.DISCLAIMER_PERSONA not in view["disclaimers"]


# ============================================================== 提问页与回放


def test_ask_page_creates_run_with_chosen_mode(monkeypatch):
    dispatched = []
    monkeypatch.setattr(run_question_task, "delay", lambda pk: dispatched.append(pk))
    client = _logged_in_client()
    response = client.post(
        reverse("site:ask"), {"question": "他怎么看这个位置", "mode": "persona"}
    )
    assert response.status_code == 302
    run = Run.objects.get(pk=dispatched[0])
    assert run.mode == Run.Mode.PERSONA
    assert run.question == "他怎么看这个位置"


def test_ask_page_defaults_to_grounded_mode(monkeypatch):
    dispatched = []
    monkeypatch.setattr(run_question_task, "delay", lambda pk: dispatched.append(pk))
    client = _logged_in_client()
    client.post(reverse("site:ask"), {"question": "3300点他说过吗"})
    run = Run.objects.get(pk=dispatched[0])
    assert run.mode == Run.Mode.GROUNDED


def test_ask_page_rejects_blank_question(monkeypatch):
    monkeypatch.setattr(run_question_task, "delay", lambda pk: None)
    client = _logged_in_client()
    response = client.post(reverse("site:ask"), {"question": "   "})
    assert response.status_code == 400


def test_ask_page_no_longer_requires_login():
    """匿名提问之后未登录访客直接进提问页；凭据未配置时页面说明暂未开放
    （specs/anonymous-asking「问答未就绪时不接受匿名提问」）。"""
    from django.conf import settings
    from django.test import Client, override_settings

    with override_settings(LLM={**settings.LLM, "api_key": ""}):
        response = Client().get(reverse("site:ask"))
    assert response.status_code == 200
    assert "问答暂未开放" in response.content.decode()


def test_run_page_renders_persona_badge_and_disclaimer():
    run = _run()
    chat = PersonaChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    client = _logged_in_client(run.user)
    html = client.get(reverse("site:run-detail", args=[run.pk])).content.decode()
    assert "AI 分身问答" in html
    assert projection.DISCLAIMER_PERSONA in html


def test_run_page_renders_fallback_note_after_degradation():
    run = _run()
    chat = PersonaChat(persona_mode="no_marker")
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    client = _logged_in_client(run.user)
    html = client.get(reverse("site:run-detail", args=[run.pk])).content.decode()
    assert projection.PERSONA_FALLBACK_NOTE in html


def test_consumer_replay_passes_persona_events_through_with_seq():
    """回放查询对事件类型透明：persona 段按序进入，断线重放不缺段。"""
    run = _run()
    chat = PersonaChat()
    chat.origin = source()
    graph.run_question(run, chat=chat, checkpointer=MemorySaver())

    rows = list(
        RunEvent.objects.filter(run_id=run.pk, seq__gt=-1)
        .order_by("seq")
        .values("seq", "stage", "kind", "payload")
    )
    kinds = [row["kind"] for row in rows]
    assert "persona_rewrite" in kinds and "persona_gate" in kinds
    assert [row["seq"] for row in rows] == list(range(len(rows)))


# ============================================================== 评测聚合


def test_persona_eval_aggregates_metrics():
    applied = _run()
    chat = PersonaChat()
    chat.origin = source()
    graph.run_question(applied, chat=chat, checkpointer=MemorySaver())

    degraded = _run()
    chat = PersonaChat(persona_mode="advice")
    chat.origin = source()
    graph.run_question(degraded, chat=chat, checkpointer=MemorySaver())

    refused = _run(question="明天北京天气怎么样")
    graph.run_question(refused, chat=PersonaChat(), checkpointer=MemorySaver())

    report = persona_eval.evaluate(Run.objects.all())
    assert report.runs_total == 3
    assert report.answered_total == 2
    assert report.applied == 1
    assert report.degraded == 1
    assert report.out_of_bounds_blocked == 1
    assert report.citation_preservation_rate == 1.0
    assert report.refused_total == 1
    assert report.refusal_fidelity_violations == []


def test_refusal_fidelity_flags_deviation():
    assert persona_eval.refusal_is_faithful("not_covered", "语料未收录：没有找到。")
    assert not persona_eval.refusal_is_faithful("not_covered", "这位朋友问得好，不过……")
    assert not persona_eval.refusal_is_faithful("nope", "任何文本")


def _logged_in_client(user=None):
    from django.test import Client

    user = user or get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    client = Client()
    client.force_login(user)
    return client
