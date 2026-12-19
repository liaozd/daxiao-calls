"""答案页的声明、来源与引用跳转（task 5.7）。

规格要的是「任一答案（含拒答）页面都看得到两条声明与检索时间」，以及「点开引用能到
逐字上下文与原始出处」。这两件事都是页面级契约，所以用测试客户端真的渲染一遍，
而不是只查投影字典 —— 模板漏掉一处，用户就看到一个没有出处的结论。
"""

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone
from langgraph.checkpoint.memory import MemorySaver

from apps.agent.models import Run, RunEvent
from apps.agent.services import graph, tools
from apps.kb.models import IngestRun
from tests.test_run_fingerprint_db import PlainChat

pytestmark = pytest.mark.db

ORIGIN_URL = "https://www.bilibili.com/video/BV1fakes0000"


def _user(**kwargs):
    return get_user_model().objects.create_user(
        username=f"u-{uuid.uuid4().hex[:8]}", **kwargs
    )


def _answered_run(user=None) -> Run:
    user = user or _user()
    run = Run.objects.create(
        user=user, question="李大霄说过3300点是底部吗", thread_id=uuid.uuid4().hex
    )
    chat = PlainChat()
    document = chat.origin.document
    document.meta = {**document.meta, "url": ORIGIN_URL}
    document.save(update_fields=["meta"])
    graph.run_question(
        run,
        chat=chat,
        adjudicate=lambda _q: "retrieval",
        checkpointer=MemorySaver(),
        registry=tools.build_registry(),
    )
    run.refresh_from_db()
    return run


def _refused_run(user=None) -> Run:
    user = user or _user()
    run = Run.objects.create(
        user=user, question="明天大盘会涨吗", thread_id=uuid.uuid4().hex
    )
    graph.run_question(
        run,
        chat=PlainChat(),
        adjudicate=lambda _q: "refuse",
        checkpointer=MemorySaver(),
        registry=tools.build_registry(),
    )
    run.refresh_from_db()
    return run


def _client(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def ingest_batch(db):
    return IngestRun.objects.create(
        status=IngestRun.Status.OK,
        parsed=3,
        chunks_written=120,
        parser_version="md_transcript-test",
        embedding_model="",
        source_fingerprint=["2026-01.md:aa11"],
    )


@pytest.mark.django_db(transaction=True)
def test_an_answered_run_states_both_disclaimers_and_the_retrieval_time(ingest_batch):
    run = _answered_run()

    page = _client(run.user).get(f"/runs/{run.pk}/")

    assert page.status_code == 200
    body = page.content.decode()
    assert "AI 从公开口播转录中抽取" in body
    assert "不构成投资建议" in body
    # 检索时间是具体时刻，不是「最近」这类无法核对的说法
    # 页面按站点时区显示（Asia/Shanghai），断言要用同一个时区换算，否则差八小时
    assert timezone.localtime(run.started_at).strftime("%Y-%m-%d %H:%M") in body
    assert "本次检索" in body
    assert "120 块" in body, "语料入库规模要写清，读者才知道结论覆盖到哪"


@pytest.mark.django_db(transaction=True)
def test_a_refused_run_carries_the_same_disclosures(ingest_batch):
    run = _refused_run()

    assert run.status == Run.Status.REFUSED
    page = _client(run.user).get(f"/runs/{run.pk}/")

    body = page.content.decode()
    assert "AI 从公开口播转录中抽取" in body
    assert "不构成投资建议" in body
    assert timezone.localtime(run.started_at).strftime("%Y-%m-%d %H:%M") in body
    assert "未能给出结论" in body
    assert run.refusal_reason in body, "拒答依据要与声明同屏，否则只是换了个空页"


@pytest.mark.django_db(transaction=True)
def test_each_citation_links_to_its_context_and_original_source(ingest_batch):
    run = _answered_run()

    page = _client(run.user).get(f"/runs/{run.pk}/")

    body = page.content.decode()
    seqs = [
        e.seq
        for e in RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION).order_by("seq")
        if (e.payload or {}).get("verdict")
    ]
    assert seqs, "闸门至少要留下一条通过判定，否则这一页没什么可点的"
    for seq in seqs:
        assert f"/runs/{run.pk}/sources/{seq}/" in body
    assert ORIGIN_URL in body
    assert "BV1fakes0000" in body


@pytest.mark.django_db(transaction=True)
def test_the_context_page_marks_the_cited_span_in_its_surroundings():
    from tests.agent_fakes import QUOTE

    run = _answered_run()
    seq = (
        RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION)
        .order_by("seq")
        .first()
        .seq
    )

    page = _client(run.user).get(f"/runs/{run.pk}/sources/{seq}/")

    body = page.content.decode()
    assert page.status_code == 200
    assert f"<mark>{QUOTE}</mark>" in body
    assert ORIGIN_URL in body
    assert "不构成投资建议" in body


@pytest.mark.django_db(transaction=True)
def test_a_dropped_citation_is_not_offered_as_a_link():
    """被闸门剔除的引用不进页面：它没能核对回原文，摆出来只会冒充证据。"""
    run = Run.objects.create(
        user=_user(), question="李大霄说过什么", thread_id=uuid.uuid4().hex
    )
    RunEvent.append(
        run,
        RunEvent.Stage.GATE,
        RunEvent.Kind.CITATION,
        {
            "verbatim": "凭印象的一句话",
            "verdict": "not_verbatim",
            "locator": {"ref": "chunk:999999"},
        },
    )
    Run.objects.filter(pk=run.pk).update(
        status=Run.Status.REFUSED,
        refusal_kind=Run.Refusal.CITATIONS_DROPPED,
        refusal_reason="引用无法逐字核对",
    )

    page = _client(run.user).get(f"/runs/{run.pk}/")

    assert page.status_code == 200
    content = page.content.decode()
    # 引用区不存在：没有一条引用通过校验，页面上没有任何溯源链接入口
    assert "/sources/" not in content
    # 但执行轨迹如实呈现这条判定（specs/execution-visualization「执行时间线」：
    # 被拒的尝试也留痕）——带「与原文不符」标注，不会被读成证据
    assert "凭印象的一句话" in content


@pytest.mark.django_db(transaction=True)
def test_a_rebuilt_corpus_says_the_citation_cannot_be_read_back():
    from tests.agent_fakes import QUOTE

    run = _answered_run()
    seq = (
        RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION)
        .order_by("seq")
        .first()
        .seq
    )
    chunk = RunEvent.objects.get(run=run, seq=seq).payload["locator"]["ref"].split(":")[1]
    from apps.kb.models import Chunk

    Chunk.objects.filter(pk=int(chunk)).update(text="整段语料后来被重建了，原话不在这里。")

    body = _client(run.user).get(f"/runs/{run.pk}/sources/{seq}/").content.decode()

    assert "无法在源文本中定位" in body, "定位失败要说明，而不是悄悄换一段上下文"
    assert QUOTE in body, "引用原文照原样保留：它是运行当时的事实"


@pytest.mark.django_db(transaction=True)
def test_another_users_run_is_not_found_rather_than_forbidden():
    run = _answered_run()

    page = _client(_user()).get(f"/runs/{run.pk}/")

    assert page.status_code == 404, "403 会把「这个运行存在」泄露给猜测 id 的人"


@pytest.mark.django_db(transaction=True)
def test_anonymous_is_sent_to_login():
    run = _answered_run()

    page = Client().get(f"/runs/{run.pk}/", follow=False)

    assert page.status_code == 302
    assert page.url.startswith("/login/")


@pytest.mark.django_db(transaction=True)
def test_maintainer_sees_any_run_to_audit_it():
    run = _answered_run()

    assert _client(_user(is_staff=True)).get(f"/runs/{run.pk}/").status_code == 200


@pytest.mark.django_db
def test_verdict_cards_render_computed_verdicts_with_caliber(ingest_batch):
    """核对结论卡：裁定取自计算结果，链上环节带口径与出处（specs/evidence-judgment）。

    正文与计算相左时卡片照常亮计算的结论 —— 正文的偏差抢不过卡片。
    """
    from apps.agent.services import market_evidence

    user = _user()
    run = Run.objects.create(
        user=user, question="3300点他说过吗", thread_id=uuid.uuid4().hex
    )
    RunEvent.append(
        run, "adjudicate", RunEvent.Kind.CHECK,
        {
            "claim": "我认为这个位置是底部的区域",
            "ref": "chunk:999999",
            "bv": "BV1fakes0000",
            "claim_date": "2024-06-15",
            "date_source": "video_published",
            "date_note": "",
            "kind": "level",
            "level": 3300,
            "verdict": "fulfilled",
            "reason": "",
            "caliber": market_evidence.CALIBER_LEVEL,
            "windows": [
                {"window": 30, "status": "fulfilled", "first_touch": "2024-07-01"},
                {"window": 90, "status": "unfulfilled"},
            ],
        },
    )
    run.answer = "他其实说错了。"
    run.save(update_fields=["answer"])

    page = _client(user).get(f"/runs/{run.pk}/")
    content = page.content.decode()
    assert "系统核对" in content
    assert "已触及（首次 2024-07-01）" in content
    assert "未兑现" in content  # 90 日窗口的计算结果，不是正文的措辞
    # 口径随卡片呈现：读者能看出问答数字与站点观点卡的差异来自口径
    assert "口径：" in content and "问答口径" in content
    # 正文相左不改变卡片裁定
    assert "说错了" in content


@pytest.mark.django_db
def test_verdict_card_marks_an_unreadable_source():
    """出处无法回读：卡片标明，而不是渲染一个点开就 404 的链接。"""
    user = _user()
    run = Run.objects.create(
        user=user, question="3300点他说过吗", thread_id=uuid.uuid4().hex
    )
    RunEvent.append(
        run, "adjudicate", RunEvent.Kind.CHECK,
        {
            "claim": "我认为这个位置是底部的区域",
            "ref": "chunk:999999",
            "bv": "",
            "claim_date": None,
            "date_source": "unknown",
            "date_note": "提问与视频信息都没有可解析的日期",
            "kind": "level",
            "level": 3300,
            "verdict": "unverifiable",
            "reason": "缺少点位或宣称日期，无法核对",
            "caliber": "",
            "windows": [],
        },
    )

    page = _client(user).get(f"/runs/{run.pk}/")
    content = page.content.decode()
    assert "已无法回读" in content
    assert "原始出处" not in content.split("系统核对")[1].split("逐字引用")[0]


@pytest.mark.django_db
def test_revision_section_shows_both_drafts_and_trigger_reasons():
    """修订留痕（specs/answer-grounding「修订留痕」）：原因来自 revision 事件，
    各轮草稿来自该轮作答的模型调用记录。"""
    from apps.agent.models import ModelCallRecord

    user = _user()
    run = Run.objects.create(user=user, question="3300点他说过吗", thread_id=uuid.uuid4().hex)
    RunEvent.append(
        run, "answerer", RunEvent.Kind.REVISION,
        {"attempt": 2, "triggers": [
            {"kind": "verdict_wording", "detail": "裁定表述与计算结果不一致：「说对了」"}
        ]},
    )
    ModelCallRecord.objects.create(
        run=run, seq=0, stage="answerer", purpose="answer", messages=[],
        output_text='{"answer": "第一稿"}', model="m", input_tokens=1, output_tokens=1,
    )
    ModelCallRecord.objects.create(
        run=run, seq=1, stage="answerer", purpose="answer", messages=[],
        output_text='{"answer": "第二稿"}', model="m", input_tokens=1, output_tokens=1,
    )
    run.answer = "最终答案"
    run.save(update_fields=["answer"])

    page = _client(user).get(f"/runs/{run.pk}/")
    content = page.content.decode()
    assert "修订（1 次）" in content
    assert "裁定表述与计算结果不一致" in content
    assert "第 2 稿被打回" in content
    assert "第一稿" in content and "第二稿" in content
