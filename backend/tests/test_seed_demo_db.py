"""脚本化演示（specs/execution-visualization + design D11）。

用替身驱动真实图、真实工具、真实闸门：运行到终态、事件含成帧与核对判定、
修订回边被走一次、origin 为 demo。transaction=True：检索工具在自己的线程里
读语料，看不见外层测试事务里未提交的行。
"""

from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.core.management import call_command

from apps.agent.models import AnonymousAsk, Run, RunEvent
from apps.kb.models import IndexBar
from tests.test_retrieval_db import _chunk, _corpus, _document

pytestmark = [pytest.mark.db, pytest.mark.django_db(transaction=True)]

DEMO_TEXT = (
    "今天大盘在三千三百点附近反复争夺。我认为这个位置就是底部的区域，"
    "大家不要被短期波动吓住。"
)


@pytest.fixture
def corpus_and_bars(db):
    corpus = _corpus("seed-demo")
    document = _document(corpus, external_id="BV1demoseed")
    chunk = _chunk(document, DEMO_TEXT)
    start = date(2024, 6, 3)
    day = start
    rows = []
    for _ in range(40):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        rows.append(
            IndexBar(date=day, open=Decimal("3200.00"), high=Decimal("3210.00"),
                     low=Decimal("3190.00"), close=Decimal("3200.00"))
        )
        day += timedelta(days=1)
    IndexBar.objects.bulk_create(rows)
    return chunk


def _seed():
    out = StringIO()
    call_command("seed_demo", "--password", "demo-pass-1234", stdout=out)
    return out.getvalue()


def test_seed_demo_walks_the_real_graph_to_terminal(corpus_and_bars):
    output = _seed()
    run = Run.objects.filter(origin=Run.Origin.DEMO).order_by("-pk").first()

    assert run is not None
    assert "演示运行" in output and str(run.pk) in output
    run.refresh_from_db()
    assert run.status == Run.Status.ANSWERED
    assert run.question == "他对3300点是怎么看的"
    # 归属改成可空之后（specs/anonymous-asking）：演示运行照常带账号，不是匿名提问
    assert run.user == get_user_model().objects.get(username="demo")
    assert not AnonymousAsk.objects.exists()

    # 事件含成帧与核对判定：真实闸门产出，不是脚本直填
    assert RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CLAIM_FRAME).exists()
    assert RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CHECK).exists()
    # 修订回边被走一次：第一稿的假引用被闸门剔除并打回
    revision = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION).first()
    assert revision is not None
    assert revision.payload["triggers"][0]["kind"] == "partial_citations_dropped"
    assert RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION).count() >= 3

    # 终稿不含假引用
    assert "并不在语料里" not in run.answer


def test_seed_demo_creates_a_working_account(corpus_and_bars):
    _seed()
    user = get_user_model().objects.get(username="demo")
    assert user is not None
    assert authenticate(username="demo", password="demo-pass-1234") == user


def test_seed_demo_reports_empty_corpus_cleanly(db):
    """语料为空时明确报错退出，不产出半截运行。"""
    from django.core.management.base import CommandError

    with pytest.raises(CommandError) as excinfo:
        call_command("seed_demo", stdout=StringIO())
    assert "语料为空" in str(excinfo.value)
    assert not Run.objects.filter(origin=Run.Origin.DEMO).exists()
