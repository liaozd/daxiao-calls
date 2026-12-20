"""公开页面的数据库层测试（unify-django-app tasks 5.5 / 5.8 / 5.9 / 5.10 / 6.1）。

页面要说什么的事实来自投影；这里的用例钉住：公开访问边界、空态收缩、
四类页面的核心文本、内嵌载荷与 Astro 参考渲染一致、错误页共用外壳。
"""

import json
import re

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from tests.conftest import DATASET

pytestmark = pytest.mark.django_db


def _payload_from_html(html: str, payload_id: str):
    match = re.search(
        rf'<script id="{payload_id}" type="application/json">([\s\S]*?)</script>', html
    )
    return json.loads(match.group(1)) if match else None


@pytest.fixture
def loaded(fake_llm):
    call_command("update", "--skip-gate")
    return fake_llm


@pytest.fixture
def reader_corpus(db):
    """一份小语料：最新口播与名场面回顾读的是它，不依赖观点数据（fan-corpus-pages）。"""
    from tests.corpus_helpers import seed_reader_corpus

    return seed_reader_corpus()


def test_home_is_public_and_empty_state_collapses():
    client = Client()
    response = client.get("/")
    assert response.status_code == 200
    html = response.content.decode()
    assert "观点数据生成中" in html
    # 空态收缩：依赖观点数据的板块不渲染
    assert "观点时间线" not in html
    assert "filter-search" not in html
    # 语料也没有：读语料的板块同样不渲染（fan-corpus-pages）
    assert "名场面回顾" not in html
    assert "最新口播" not in html
    assert 'name="q"' not in html
    assert "提取条目" not in html
    # 指数图与关于区保留
    assert "上证指数与预测标注" in html
    assert "关于数据" in html
    # 正文没有维护者指引
    assert "manage.py" not in html and "npm" not in html


def test_home_with_data_renders_all_sections(loaded, reader_corpus):
    client = Client()
    html = client.get("/").content.decode()
    for marker in (
        "观点时间线",
        "点位验证",
        "名场面回顾",
        "最新口播",
        "关于数据",
        "上证指数与预测标注",
    ):
        assert marker in html
    # 统计条只放有真实数据的指标
    assert "提取条目" in html and "已确认预测" in html
    # 最新口播排在观点区块之前；名场面卡片来自词条索引而不是观点
    assert html.index("最新口播") < html.index("观点时间线")
    assert "原文提及" in html and "仅为原文提及，不构成对点位成立的判断" in html
    # 平局锚点出现在内嵌载荷
    slim = _payload_from_html(html, "calls-slim")
    assert slim is not None
    anchor = next(entry for entry in slim if entry["d"] == "2024-06-03" and entry["lvl"] == 4000)
    assert anchor["hs"] == "confirmed"


def test_home_payloads_match_astro_reference(loaded):
    """内嵌 JSON 载荷与 Astro 参考渲染逐项相等（task 5.5 的等价验收）。"""
    client = Client()
    html = client.get("/").content.decode()
    render = json.loads((DATASET.parent / "render/with-data.json").read_text())
    home_ref = next(page for page in render["pages"] if page["path"] == "/")
    ref_keys = {
        "chart-data": "chart-data",
        "points-data": None,
        "sentiment-data": "sentiment-data",
        "cadence-data": "cadence-data",
        "scatter-data": "scatter-data",
        "calls-slim": "calls-slim",
        "status-labels": "status-labels",
    }
    for payload_id, ref_key in ref_keys.items():
        got = _payload_from_html(html, payload_id)
        if ref_key is None:
            continue  # point_layer 单独有 parity 夹具比对（test_point_layer_parity）
        assert got == home_ref["payloads"][ref_key], payload_id


def test_report_index_lists_years(loaded):
    client = Client()
    html = client.get("/report/").content.decode()
    for year in ("2019", "2020", "2021", "2023", "2024", "2026"):
        assert f"/report/{year}/" in html
    assert "启发式命中率（90 日口径）" in html
    assert "统计口径" in html


def test_report_year_detail_and_404(loaded):
    client = Client()
    response = client.get("/report/2024/")
    assert response.status_code == 200
    html = response.content.decode()
    assert "代表案例" in html and "方向分布" in html and "验证结果" in html
    assert "观点卡 →" in html
    # 空年度：只有待复核条目
    html_2023 = client.get("/report/2023/").content.decode()
    assert "本年暂无可展示的已确认语义观点。" in html_2023
    # 不存在的年度 → 404
    assert client.get("/report/2099/").status_code == 404


def test_card_page_and_boundaries(loaded, reader_corpus):
    """观点卡只给公开语义观点；待复核与不存在的 ID 一律 404。"""
    client = Client()
    html = client.get("/").content.decode()
    slim = _payload_from_html(html, "calls-slim")
    public = next(entry for entry in slim if entry["pub"])
    review = next(entry for entry in slim if not entry["pub"])

    detail = client.get(f"/cards/{public['i']}/")
    assert detail.status_code == 200
    detail_html = detail.content.decode()
    # 观点卡页自带的导航同样随语料出现搜索与口播入口
    # 观点卡页的桌面导航是它自己的一份，窄屏菜单用外壳的：各一处
    assert detail_html.count(">搜索</a>") == 2 and detail_html.count(">口播</a>") == 2
    assert public["q"][:20] in detail_html
    from apps.agent.services.projection import DISCLAIMER_EXTRACTION, DISCLAIMER_NOT_ADVICE

    assert DISCLAIMER_EXTRACTION in detail_html
    assert DISCLAIMER_NOT_ADVICE in detail_html
    assert "在 B 站验证原视频" in detail_html

    assert client.get(f"/cards/{review['i']}/").status_code == 404
    assert client.get("/cards/claim-nonexistent0000/").status_code == 404


def test_error_pages_use_shell():
    client = Client()
    html = client.get("/cards/claim-nonexistent0000/").content.decode()
    assert "大霄市场预测追踪" in html  # 页眉来自共享外壳
    assert "404" in html
    assert "返回首页" in html


@pytest.mark.django_db
def test_ask_page_moved_off_root_and_is_open_to_visitors():
    client = Client()
    # 未登录访客也进得了提问页，不再跳登录（specs/anonymous-asking）
    response = client.get("/ask/")
    assert response.status_code == 200
    assert not response.has_header("Location"), "未登录访客不再被引到登录页"
    # 登录后可访问
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.create_user(username="asker", password="pw-12345678")
    client.force_login(user)
    assert client.get("/ask/").status_code == 200
    # 登录后的默认去向是提问页
    assert reverse("site:ask") == "/ask/"


def test_home_without_a_corpus_hides_corpus_sections(loaded):
    """有观点、没语料：观点板块照常，读语料的板块不渲染。"""
    html = Client().get("/").content.decode()
    for present in ("观点时间线", "点位验证", "上证指数与预测标注"):
        assert present in html, present
    for absent in ("最新口播", "名场面回顾", ">搜索</a>", ">口播</a>", ">名场面</a>"):
        assert absent not in html, absent
