"""运行可归因（task 4.10）：任取一次运行都能查出五项指纹。

指纹的意义是「两次结果不同时必须能说清是哪一层变了」，所以缺项要显式标未知，
而不是整个不落 —— 部分可归因好于完全不可归因。
"""

import uuid

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run
from apps.agent.services import graph, llm, prompts, run_fingerprint
from apps.kb.models import IngestRun
from tests.agent_fakes import (
    ANSWERER_MARK,
    VERIFIER_MARK,
    answer_json,
    source,
)

pytestmark = pytest.mark.db

QUESTION = "李大霄说过3300点是底部吗"


class PlainChat:
    def __init__(self):
        self.origin = source()

    def __call__(self, messages, **kwargs):
        system = messages[0]["content"]
        if VERIFIER_MARK in system:
            text = '{"checks": []}'
        elif ANSWERER_MARK in system:
            text = answer_json(
                "他当时明确说三千三百点是底部",
                quote=self.origin.text,
                ref=f"chunk:{self.origin.pk}",
            )
        else:
            text = "他当时明确说三千三百点是底部"
        return llm.ChatResult(
            text=text,
            usage=llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42),
            model="configured-model",
        )


class BrokenChat(PlainChat):
    def __call__(self, messages, **kwargs):
        raise RuntimeError("网关 502")


@pytest.fixture
def llm_model(settings):
    """模型标识来自 LLM 配置：没配就是缺项，测试要有可对比的两态。"""
    settings.LLM = {**settings.LLM, "model": "configured-model"}
    return settings.LLM["model"]


@pytest.fixture
def ingest_batch():
    return IngestRun.objects.create(
        status=IngestRun.Status.OK,
        parsed=12,
        chunks_written=340,
        parser_version="md_transcript-test",
        embedding_model="text-embedding-3",
        source_fingerprint=["2026-01.md:aa11", "2026-02.md:bb22"],
    )


def _ask(chat=None) -> Run:
    user = get_user_model().objects.create_user(username=f"u-{uuid.uuid4().hex[:8]}")
    run = Run.objects.create(user=user, question=QUESTION, thread_id=uuid.uuid4().hex)
    graph.run_question(run, chat=chat or PlainChat(), checkpointer=MemorySaver())
    run.refresh_from_db()
    return run


@pytest.mark.django_db
def test_a_completed_run_answers_all_five_provenance_questions(llm_model, ingest_batch):
    run = _ask()

    fingerprint = run.fingerprint
    assert set(fingerprint) >= {"model", "prompt", "code", "corpus", "budget"}
    assert run_fingerprint.completeness(fingerprint) == ()

    assert fingerprint["model"]["model"] == llm_model
    assert fingerprint["model"]["temperature"] == settings.LLM["temperature"]
    assert fingerprint["prompt"]["prompt_version"]
    # 代码版本必须带工作区状态：脏树上的 commit 号不是可复现标识
    assert "dirty" in fingerprint["code"]
    assert fingerprint["corpus"]["ingest_run"] == ingest_batch.pk
    assert fingerprint["corpus"]["parser_version"] == "md_transcript-test"
    assert fingerprint["corpus"]["sources"] == 2
    assert len(fingerprint["corpus"]["source_digest"]) == 16


@pytest.mark.django_db
def test_missing_ingest_batch_is_marked_unknown_and_still_attributable(llm_model):
    run = _ask()

    assert run.fingerprint["corpus"] == {"known": False, "reason": "尚无入库批次"}
    assert run_fingerprint.completeness(run.fingerprint) == ("corpus",)
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED


@pytest.mark.django_db
def test_a_failed_run_keeps_the_fingerprint_of_what_it_ran(llm_model, ingest_batch):
    # 崩掉的运行也要能被归因：指纹在开跑时就落库，收尾的异常照原样抛出
    with pytest.raises(RuntimeError):
        _ask(chat=BrokenChat())

    run = Run.objects.get(question=QUESTION)
    assert run.status == Run.Status.FAILED
    assert "网关 502" in run.error
    assert run_fingerprint.completeness(run.fingerprint) == ()


@pytest.mark.django_db
def test_prompt_bump_and_unbumped_edit_are_both_visible_between_runs(
    llm_model, ingest_batch, monkeypatch
):
    before = _ask().fingerprint["prompt"]

    monkeypatch.setattr(prompts, "PROMPT_VERSION", "2026-12-99.1")
    bumped = _ask().fingerprint["prompt"]
    assert bumped["prompt_version"] != before["prompt_version"]

    # 有人改了正文却没升版本：靠代码算的摘要仍能区分新旧运行
    extra = prompts.Prompt(
        role="scratch", system="多了一条提示词", output_contract="{}"
    )
    monkeypatch.setattr(prompts, "PROMPTS", (*prompts.PROMPTS, extra))
    edited = _ask().fingerprint["prompt"]
    assert edited["prompt_version"] == bumped["prompt_version"]
    assert edited["prompt_digest"] != bumped["prompt_digest"]
