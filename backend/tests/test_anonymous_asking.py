"""匿名提问里不碰数据库的部分：日界、状态优先级、凭据判定的共用。

额度口径与占位的数据库层用例见 ``test_anonymous_asking_db``。
"""

from datetime import UTC, datetime

import pytest
from django.conf import settings
from django.test import RequestFactory, override_settings

from apps.agent.services import anonymous_asking, geo, llm, source
from apps.kb.management.commands.doctor import WARN, Command
from tests.conftest import FAKE_LLM

NO_LLM = {**FAKE_LLM, "base_url": "", "api_key": "", "model": ""}


def test_day_window_is_the_local_calendar_day():
    """北京时间 23:59:59 与 00:00:00 分属两天；窗口落在站点时区而不是 UTC。"""
    before = datetime(2026, 12, 19, 15, 59, 59, tzinfo=UTC)  # 北京时间 23:59:59
    after = datetime(2026, 12, 19, 16, 0, 0, tzinfo=UTC)  # 北京时间次日 00:00:00

    start, end = anonymous_asking.day_window(before)
    assert (start.hour, start.minute, start.second, start.microsecond) == (0, 0, 0, 0)
    assert start.utcoffset().total_seconds() == 8 * 3600
    assert start.date().isoformat() == "2026-12-19"
    assert end == anonymous_asking.day_window(after)[0]
    assert anonymous_asking.reset_time((start, end)) == end


def test_the_lock_key_is_the_calendar_date():
    start, _ = anonymous_asking.day_window(datetime(2026, 12, 19, 16, 30, tzinfo=UTC))
    assert anonymous_asking._lock_key(start) == 20261220


def test_state_prefers_unavailable_then_exhausted(monkeypatch):
    monkeypatch.setattr(anonymous_asking, "remaining", lambda window=None: 0)
    with override_settings(LLM=NO_LLM):
        assert anonymous_asking.state() == anonymous_asking.STATE_UNAVAILABLE
    with override_settings(LLM=FAKE_LLM):
        assert anonymous_asking.state() == anonymous_asking.STATE_EXHAUSTED

    monkeypatch.setattr(anonymous_asking, "remaining", lambda window=None: 3)
    with override_settings(LLM=FAKE_LLM):
        assert anonymous_asking.state() == anonymous_asking.STATE_READY


def test_the_credential_check_is_shared_by_gateway_doctor_and_ask_page(monkeypatch):
    """三处读同一份判定：凭据一配上，提问页与 doctor 同时改变结论。"""
    # 名额本身不在这条用例里：不连库，直接给一个有剩余的数
    monkeypatch.setattr(anonymous_asking, "remaining", lambda window=None: 1)
    with override_settings(LLM=NO_LLM):
        assert llm.missing_chat_keys() == ["base_url", "api_key", "model"]
        assert not llm.chat_configured()
        assert Command()._check_llm()[0] == WARN
        assert anonymous_asking.state() == anonymous_asking.STATE_UNAVAILABLE

    with override_settings(LLM=FAKE_LLM):
        assert llm.missing_chat_keys() == []
        assert llm.chat_configured()
        assert anonymous_asking.state() != anonymous_asking.STATE_UNAVAILABLE


def test_the_quota_is_a_constant_in_settings():
    """每日总量配在 settings 里，不读环境变量。"""
    assert settings.ANONYMOUS_ASK == {"daily_quota": 10}
    with override_settings(ANONYMOUS_ASK={"daily_quota": 3}):
        assert anonymous_asking.daily_quota() == 3


# ---------------------------------------------------------------- 访客地址

SAMPLE_IP = "203.0.113.7"


def _request(**meta):
    return RequestFactory().post("/ask/", **meta)


def test_the_visitor_address_comes_from_x_real_ip_only_behind_a_proxy():
    request = _request(
        HTTP_X_REAL_IP=SAMPLE_IP, REMOTE_ADDR="10.0.0.1"  # 代理自己的地址
    )

    with override_settings(BEHIND_REVERSE_PROXY=True):
        assert source.client_ip(request) == SAMPLE_IP
    # 不在反向代理后面：代理头是客户端可以随便写的，只认对端地址
    with override_settings(BEHIND_REVERSE_PROXY=False):
        assert source.client_ip(request) == "10.0.0.1"


def test_a_forged_forwarded_chain_does_not_choose_the_recorded_address():
    """X-Forwarded-For 的第一段由客户端控制，不采信。"""
    request = _request(
        HTTP_X_FORWARDED_FOR="9.9.9.9",
        HTTP_X_REAL_IP=SAMPLE_IP,
        REMOTE_ADDR="10.0.0.1",
    )
    with override_settings(BEHIND_REVERSE_PROXY=True):
        assert source.client_ip(request) == SAMPLE_IP


def test_an_invalid_proxy_header_falls_back_to_the_peer_address():
    request = _request(HTTP_X_REAL_IP="not-an-address", REMOTE_ADDR="198.51.100.4")
    with override_settings(BEHIND_REVERSE_PROXY=True):
        assert source.client_ip(request) == "198.51.100.4"


def test_an_ipv4_mapped_ipv6_address_is_normalised_to_ipv4():
    request = _request(REMOTE_ADDR="::ffff:203.0.113.7")
    assert source.client_ip(request) == SAMPLE_IP


def test_an_unreadable_address_is_recorded_as_missing():
    assert source.client_ip(_request(REMOTE_ADDR="")) is None
    assert source.client_ip(_request(REMOTE_ADDR="2001:db8::1")) == "2001:db8::1"


def test_the_source_record_truncates_the_user_agent():
    request = _request(REMOTE_ADDR=SAMPLE_IP, HTTP_USER_AGENT="ua-" + "x" * 500)

    recorded = source.record(request)
    assert recorded["ip"] == SAMPLE_IP
    assert len(recorded["user_agent"]) == source.USER_AGENT_MAX


# ---------------------------------------------------------------- 归属地

# 真实解析依赖不入库的数据文件（python backend/tools/fetch_ip2region.py 下载）。没有它时
# 下面两条明确跳过：默认输出带 -ra，跳过原因会列出来，不会被读成「通过了」
needs_data_file = pytest.mark.skipif(
    not geo.DATA.is_file(),
    reason=f"归属地离线库缺失：{geo.DATA}（执行 python backend/tools/fetch_ip2region.py）",
)


@needs_data_file
def test_a_public_address_resolves_to_its_region_and_carrier():
    """用数据文件真实解析；样例地址的结论钉在手册所记的那一版数据上。"""
    assert geo.resolve("114.114.114.114") == ("中国 江苏省 南京市", "南京新锋信息")
    assert geo.resolve("223.5.5.5") == ("中国 浙江省 杭州市", "阿里")
    assert geo.resolve("8.8.8.8") == ("United States California Mountain View", "Google LLC")
    # 直辖市的省份与城市同名，只留一个；没有运营商信息的记空
    assert geo.resolve("1.2.4.8") == ("中国 北京市", "")


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "192.168.31.100",
        "203.0.113.7",
        "::1",
        "2001:db8::1",
        "",
        None,
        "x.y",
    ],
)
def test_addresses_that_cannot_be_resolved_are_unknown(ip):
    """内网、文档专用、IPv6、非法或缺失的地址一律「未知」，不抛错。"""
    assert geo.resolve(ip) == (geo.UNKNOWN, "")


def test_a_missing_data_file_is_unknown_rather_than_an_error(monkeypatch):
    monkeypatch.setattr(geo, "DATA", geo.DATA.with_name("missing.xdb"))
    geo._open.cache_clear()
    try:
        assert geo.resolve("114.114.114.114") == (geo.UNKNOWN, "")
    finally:
        geo._open.cache_clear()


@needs_data_file
def test_the_source_record_carries_the_resolved_region():
    request = _request(REMOTE_ADDR="223.5.5.5", HTTP_USER_AGENT="ua")

    recorded = source.record(request)
    assert (recorded["ip"], recorded["region"], recorded["isp"]) == (
        "223.5.5.5",
        "中国 浙江省 杭州市",
        "阿里",
    )
