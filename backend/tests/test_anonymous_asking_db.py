"""匿名提问（specs/anonymous-asking）：归属、公开可见、每日额度与来源记录。

实时通道的场景沿用 ``test_run_push_db`` 的说明：``database_sync_to_async`` 在线程池里
用另一条连接读库，所以这些用例用 ``transaction=True``，场景内的写也走同一条路。
"""

import json
import threading
import uuid
from datetime import timedelta

import pytest
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import connection, connections
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.agent import consumers
from apps.agent.models import AnonymousAsk, Run, RunEvent
from apps.agent.services import access, anonymous_asking, push
from apps.site import views
from tests.conftest import FAKE_LLM
from tests.test_answer_page_db import _answered_run, _client, _user
from tests.test_run_push_db import (
    TIMEOUT,
    _nudge,
    _scenario,
    async_append,
    async_finish,
)

pytestmark = pytest.mark.db

# 测试文档专用的公网样例地址（RFC 5737），不会对应任何真实的访客
SAMPLE_IP = "203.0.113.7"


@pytest.fixture
def quiet_push(monkeypatch):
    """关掉真实投递：消费端场景自己发通知（见 test_run_push_db 的模块说明）。"""
    monkeypatch.setattr(push, "notify_seq", lambda run_id, seq: True)


def _anonymous_run(**overrides) -> Run:
    """一条匿名提问：没有账号，以来源记录为标记。"""
    fields = {
        "user": None,
        "question": "他在 2024 年是怎么看 3000 点的",
        "status": Run.Status.PENDING,
        "thread_id": uuid.uuid4().hex,
    } | overrides
    run = Run.objects.create(**fields)
    AnonymousAsk.objects.create(run=run, ip=SAMPLE_IP, region="未知")
    return run


def _anonymous_socket(run) -> WebsocketCommunicator:
    comm = WebsocketCommunicator(consumers.RunConsumer.as_asgi(), f"/ws/runs/{run.pk}/")
    # 真实中间件栈给未登录连接的就是 AnonymousUser；没有 user 键的 scope 也要认
    comm.scope["user"] = AnonymousUser()
    return comm


async def _seq_of(comm) -> int:
    frame = await comm.receive_json_from(timeout=TIMEOUT)
    assert frame["type"] == "run_event", frame
    return frame["seq"]


# ---------------------------------------------------------------- 归属


@pytest.mark.django_db
def test_an_anonymous_ask_has_no_account_and_is_marked_by_its_source_record():
    older = _anonymous_run(question="更早的提问")
    Run.objects.filter(pk=older.pk).update(created_at=timezone.now() - timedelta(minutes=1))
    newer = _anonymous_run(question="最近的提问")

    assert newer.user is None
    assert newer.anonymous.run_id == newer.pk
    # 「最近的匿名提问」按运行创建时间由近及远，不另存一列时间
    assert [ask.run_id for ask in AnonymousAsk.objects.all()] == [newer.pk, older.pk]


@pytest.mark.django_db
def test_a_run_with_an_account_carries_no_source_record():
    run = Run.objects.create(user=_user(), question="登录用户的提问", thread_id=uuid.uuid4().hex)

    assert run.user is not None
    assert not AnonymousAsk.objects.exists()
    assert not access.is_anonymous_ask(run)


# ---------------------------------------------------------------- 公开可见


@pytest.mark.django_db
def test_anyone_can_open_an_anonymous_ask_including_its_trace_and_sources():
    """真实图跑出的已作答运行：答案页、轨迹片段、节点详情与引用出处四类端点。"""
    run = _answered_run()
    Run.objects.filter(pk=run.pk).update(user=None)
    AnonymousAsk.objects.create(run=run, ip=SAMPLE_IP, region="未知")
    RunEvent.append(run, "answerer", RunEvent.Kind.MODEL_CALL, {"purpose": "answer"})
    citation = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION).first()
    call = RunEvent.objects.filter(run=run, kind=RunEvent.Kind.MODEL_CALL).first()

    paths = ["/", "/trace/", f"/steps/{call.seq}/", f"/sources/{citation.seq}/"]
    viewers = {
        "未登录访客": Client(),
        "从未提问的未登录访客": Client(),
        "登录用户": _client(_user()),
        "维护者": _client(_user(is_staff=True)),
    }
    for name, client in viewers.items():
        for path in paths:
            assert client.get(f"/runs/{run.pk}{path}").status_code == 200, (name, path)


@pytest.mark.django_db
def test_the_run_page_of_an_anonymous_ask_links_back_to_the_ask_page():
    run = _anonymous_run(status=Run.Status.ANSWERED, answer="他说过这个位置附近是底部。")

    page = Client().get(f"/runs/{run.pk}/")
    assert page.status_code == 200
    content = page.content.decode()
    assert 'href="/ask/"' in content
    assert "我的提问" not in content, "访客没有「我的提问」这个入口"


@pytest.mark.django_db
def test_a_logged_in_users_private_run_stays_invisible_to_everyone_else():
    run = _answered_run()
    path = f"/runs/{run.pk}/"

    assert _client(_user()).get(path).status_code == 404
    # 未登录：302 回登录页，与运行不存在时同形
    assert Client().get(path).status_code == 302
    assert Client().get("/runs/999999/").status_code == 302


@pytest.mark.django_db(transaction=True)
def test_an_unauthenticated_visitor_can_watch_an_anonymous_ask_live(quiet_push):
    run = _anonymous_run()

    async def case():
        first = await async_append(run, "router", "stage_start")
        comm = _anonymous_socket(run)
        connected, _ = await comm.connect()
        assert connected, "匿名提问对未登录连接开放实时通道"
        assert await _seq_of(comm) == first

        second = await async_append(run, "router", "model_call")
        await _nudge(run.pk, second)
        assert await _seq_of(comm) == second

        await async_finish(run.pk, Run.Status.ANSWERED)
        await _nudge(run.pk, second)
        frame = await comm.receive_json_from(timeout=TIMEOUT)
        assert frame["type"] == "run_terminal"
        closed = await comm.receive_output(timeout=TIMEOUT)
        assert closed["type"] == "websocket.close" and closed["code"] == 1000

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_an_unauthenticated_socket_without_a_user_object_is_also_accepted(quiet_push):
    """测试通信器的 scope 本来没有 user 键；判定不能因为「没有用户对象」就拒绝公开运行。"""
    run = _anonymous_run()

    async def case():
        comm = WebsocketCommunicator(consumers.RunConsumer.as_asgi(), f"/ws/runs/{run.pk}/")
        assert (await comm.connect())[0]
        await comm.disconnect()

    _scenario(case())


@pytest.mark.django_db(transaction=True)
def test_a_private_run_keeps_its_socket_closed_to_outsiders(quiet_push):
    run = Run.objects.create(user=_user(), question="登录用户的提问", thread_id=uuid.uuid4().hex)

    async def case():
        comm = _anonymous_socket(run)
        connected, code = await comm.connect()
        assert (connected, code) == (False, 4403)

    _scenario(case())


@pytest.mark.django_db
def test_access_predicate_covers_the_four_visibility_classes():
    owner = _user()
    staff = _user(is_staff=True)
    stranger = _user()
    private = Run.objects.create(user=owner, question="私有", thread_id=uuid.uuid4().hex)
    anonymous = _anonymous_run()
    example = Run.objects.create(
        user=owner, question="示例", thread_id=uuid.uuid4().hex, is_showcase=True
    )

    assert access.can_view(private, owner) and access.can_view(private, staff)
    assert not access.can_view(private, stranger)
    assert not access.can_view(private, AnonymousUser())
    assert not access.can_view(private, None)

    for viewer in (owner, staff, stranger, AnonymousUser(), None):
        assert access.can_view(anonymous, viewer), viewer
        assert access.can_view(example, viewer), viewer

    assert access.public_run_exists(anonymous.pk)
    assert not access.public_run_exists(private.pk)
    assert not access.public_run_exists(999999)


# ---------------------------------------------------------------- 每日额度


@pytest.mark.django_db
def test_only_asks_that_used_the_model_count_against_the_quota():
    """排队、执行中、中断待续跑、拒答与产生用量后的失败占名额；零用量的失败不占。"""
    _anonymous_run(status=Run.Status.PENDING)
    _anonymous_run(status=Run.Status.RUNNING)
    _anonymous_run(status=Run.Status.INTERRUPTED)
    _anonymous_run(status=Run.Status.REFUSED, refusal_kind=Run.Refusal.OUT_OF_SCOPE)
    _anonymous_run(status=Run.Status.FAILED, error="LLM 未配置，缺少 LLM_API_KEY。")
    _anonymous_run(status=Run.Status.FAILED, token_in=120, token_out=30, error="上下文溢出")
    # 前一天的匿名提问、登录用户的提问都不落在今天的名额里
    yesterday = _anonymous_run(status=Run.Status.RUNNING)
    Run.objects.filter(pk=yesterday.pk).update(created_at=timezone.now() - timedelta(days=1))
    Run.objects.create(user=_user(), question="登录用户的提问", thread_id=uuid.uuid4().hex)

    assert anonymous_asking.occupied() == 5
    assert anonymous_asking.remaining() == 10 - 5


@pytest.mark.django_db
def test_zero_quota_and_an_exhausted_day_are_the_same_state():
    with override_settings(ANONYMOUS_ASK={"daily_quota": 0}, LLM=FAKE_LLM):
        assert anonymous_asking.state() == anonymous_asking.STATE_EXHAUSTED

    for _ in range(10):
        _anonymous_run()
    with override_settings(ANONYMOUS_ASK={"daily_quota": 10}, LLM=FAKE_LLM):
        assert anonymous_asking.remaining() == 0
        assert anonymous_asking.state() == anonymous_asking.STATE_EXHAUSTED
    # 调整总量后，之后的判断按新总量来
    with override_settings(ANONYMOUS_ASK={"daily_quota": 11}, LLM=FAKE_LLM):
        assert anonymous_asking.state() == anonymous_asking.STATE_READY


# ---------------------------------------------------------------- 提交路径

READY = {"ANONYMOUS_ASK": {"daily_quota": 10}, "LLM": FAKE_LLM}
NO_LLM = {**FAKE_LLM, "api_key": ""}


@pytest.fixture
def no_dispatch(monkeypatch):
    """不投递队列：这些用例只验提交路径本身。"""
    monkeypatch.setattr(views.run_question_task, "delay", lambda run_pk: None)


def _post(client, question="他对 3300 点是怎么看的", mode="grounded", **extra):
    return client.post("/ask/", {"question": question, "mode": mode}, **extra)


def _post_under(settings_override, **extra):
    """在给定的配置下提交一次匿名提问。"""
    with override_settings(**settings_override):
        return _post(Client(), **extra)


@pytest.mark.django_db
def test_anonymous_submissions_are_accepted_until_the_daily_quota_is_used_up(no_dispatch):
    client = Client()
    with override_settings(**READY):
        for _ in range(10):
            page = _post(client)
            assert page.status_code == 302 and page.url.startswith("/runs/")
        assert Run.objects.filter(user=None).count() == 10
        assert AnonymousAsk.objects.count() == 10, "每次被接受的提交都留下一条来源记录"

        rejected = _post(client)
        assert rejected.status_code == 429
        assert Run.objects.filter(user=None).count() == 10, "被拒的提交不创建运行"


@pytest.mark.django_db
def test_a_page_without_quota_or_without_credentials_accepts_no_submission(no_dispatch):
    client = Client()
    with override_settings(ANONYMOUS_ASK={"daily_quota": 0}, LLM=FAKE_LLM):
        assert _post(client).status_code == 429
    with override_settings(ANONYMOUS_ASK={"daily_quota": 10}, LLM=NO_LLM):
        assert _post(client).status_code == 503

    assert Run.objects.count() == 0
    assert AnonymousAsk.objects.count() == 0


@pytest.mark.django_db
def test_a_blank_anonymous_question_is_rejected_without_touching_the_quota(no_dispatch):
    with override_settings(**READY):
        page = _post(Client(), question="   ")

    assert page.status_code == 400
    assert Run.objects.count() == 0


@pytest.mark.django_db
def test_a_logged_in_user_is_not_subject_to_the_anonymous_quota(no_dispatch):
    with override_settings(ANONYMOUS_ASK={"daily_quota": 0}, LLM=NO_LLM):
        page = _post(_client(_user()), mode="persona")

    assert page.status_code == 302
    run = Run.objects.get()
    assert run.user is not None and run.mode == Run.Mode.PERSONA
    assert not AnonymousAsk.objects.exists()


@pytest.mark.django_db
def test_an_accepted_submission_records_where_it_came_from(no_dispatch):
    with override_settings(**READY), override_settings(BEHIND_REVERSE_PROXY=True):
        _post(
            Client(),
            HTTP_X_REAL_IP=SAMPLE_IP,
            REMOTE_ADDR="127.0.0.1",
            HTTP_USER_AGENT="test-agent/1.0",
        )

    ask = AnonymousAsk.objects.get()
    assert ask.ip == SAMPLE_IP
    assert ask.user_agent == "test-agent/1.0"
    assert ask.run.user is None
    assert ask.run.anonymous == ask


@pytest.mark.django_db
def test_reserving_takes_the_advisory_lock_before_counting():
    """结构上的保证：先排同一条队，再数数；没有名额时什么都不写。"""
    with override_settings(ANONYMOUS_ASK={"daily_quota": 1}):
        with CaptureQueriesContext(connection) as captured:
            anonymous_asking.reserve("第一条", Run.Mode.GROUNDED, source={"ip": SAMPLE_IP})
        statements = [query["sql"] for query in captured.captured_queries]
        lock_at = next(i for i, sql in enumerate(statements) if "pg_advisory_xact_lock" in sql)
        count_at = next(i for i, sql in enumerate(statements) if "COUNT(" in sql)
        assert lock_at < count_at

        with pytest.raises(anonymous_asking.QuotaExhausted):
            anonymous_asking.reserve("第二条", Run.Mode.GROUNDED, source={"ip": SAMPLE_IP})
    assert Run.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_submissions_for_the_last_slot_admit_exactly_one():
    """真实 Postgres、多连接：八个请求同时抢最后一个名额，恰有一个被接受。"""
    anonymous_asking.reserve("先到", Run.Mode.GROUNDED, source={"ip": SAMPLE_IP})
    anonymous_asking.reserve("先到", Run.Mode.GROUNDED, source={"ip": SAMPLE_IP})

    outcomes: list[str] = []
    barrier = threading.Barrier(8)

    def attempt():
        try:
            barrier.wait(timeout=TIMEOUT)
            anonymous_asking.reserve("争抢", Run.Mode.GROUNDED, source={"ip": SAMPLE_IP})
            outcomes.append("accepted")
        except anonymous_asking.QuotaExhausted:
            outcomes.append("exhausted")
        except Exception as exc:  # pragma: no cover - 只为让失败可读
            outcomes.append(f"error: {exc!r}")
        finally:
            # 线程结束不会自己归还连接：不关就会挡住测试库销毁
            connections.close_all()

    with override_settings(ANONYMOUS_ASK={"daily_quota": 3}):
        threads = [threading.Thread(target=attempt) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(TIMEOUT + 5)

    assert outcomes.count("accepted") == 1, outcomes
    assert outcomes.count("exhausted") == 7, outcomes
    assert AnonymousAsk.objects.count() == 3


# ---------------------------------------------------------------- 提问页的状态


def _page(**settings_override):
    with override_settings(**settings_override):
        response = Client().get("/ask/")
    assert response.status_code == 200
    return response.content.decode()


@pytest.mark.django_db
def test_an_unconfigured_site_tells_visitors_asking_is_not_open():
    html = _page(LLM=NO_LLM)

    assert "问答暂未开放" in html
    assert "<form" not in html, "暂未开放时不给表单"


@pytest.mark.django_db
def test_an_exhausted_day_tells_visitors_to_wait_for_the_reset():
    for _ in range(10):
        _anonymous_run()
    html = _page(**READY)

    assert "今天的匿名提问额度已经用完" in html
    assert "明天 0 点" in html and "每天共 10 次" in html
    assert "<form" not in html, "额度用完时不给表单"


@pytest.mark.django_db
def test_a_ready_page_shows_the_form_after_the_remaining_count_and_the_notices():
    _anonymous_run()  # 用掉一个名额

    html = _page(**READY)
    form_at = html.index("<form")
    assert "今天还剩" in html and "<strong>9</strong>" in html
    # 两处告知在表单之前：提交前就看得到
    assert html.index("问题与答案会公开展示") < form_at
    assert html.index("会记录 IP 与归属地") < form_at


@pytest.mark.django_db
def test_a_post_on_a_page_that_cannot_ask_returns_the_same_explanation(no_dispatch):
    page = _post_under({"ANONYMOUS_ASK": {"daily_quota": 0}, "LLM": FAKE_LLM})
    assert page.status_code == 429
    assert "明天 0 点" in page.content.decode()

    page = _post_under({"ANONYMOUS_ASK": {"daily_quota": 10}, "LLM": NO_LLM})
    assert page.status_code == 503
    assert "问答暂未开放" in page.content.decode()

    assert Run.objects.count() == 0


# ---------------------------------------------------------------- 最近的匿名提问


@pytest.mark.django_db
def test_the_ask_page_lists_recent_anonymous_asks_newest_first():
    older = _anonymous_run(question="更早的匿名问题")
    Run.objects.filter(pk=older.pk).update(created_at=timezone.now() - timedelta(hours=1))
    newer = _anonymous_run(
        question="最近的匿名问题",
        status=Run.Status.REFUSED,
        refusal_kind=Run.Refusal.OUT_OF_SCOPE,
    )
    Run.objects.create(
        user=_user(), question="登录用户的提问不应出现在这里", thread_id=uuid.uuid4().hex
    )

    html = _page(LLM=NO_LLM)

    assert "最近的匿名提问" in html
    assert "最近的匿名问题" in html and "更早的匿名问题" in html
    assert html.index("最近的匿名问题") < html.index("更早的匿名问题"), "由近及远"
    assert "登录用户的提问不应出现在这里" not in html
    assert f'href="/runs/{newer.pk}/"' in html, "可逐条打开"
    assert "内容越界" in html, "拒答的提问带着拒答原因"


@pytest.mark.django_db
def test_the_recent_list_is_hidden_when_nothing_was_asked():
    assert "最近的匿名提问" not in _page(LLM=NO_LLM)


@pytest.mark.django_db
def test_the_recent_list_stays_visible_when_asking_is_not_possible():
    for _ in range(2):
        _anonymous_run()

    for settings_override in (
        {"ANONYMOUS_ASK": {"daily_quota": 0}, "LLM": FAKE_LLM},
        {"LLM": NO_LLM},
    ):
        html = _page(**settings_override)
        assert "最近的匿名提问" in html, settings_override
        assert "<form" not in html


# ---------------------------------------------------------------- 外壳


@pytest.mark.django_db
def test_the_shell_offers_asking_to_everyone_and_no_login_entry():
    """桌面与窄屏两套导航都在同一份页面里：未登录时都有提问入口，都没有登录入口。"""
    for path in ("/ask/", "/"):
        html = Client().get(path).content.decode()
        assert 'href="/ask/"' in html, path
        assert 'href="/login/"' not in html and ">登录<" not in html, path
        assert "我的提问" not in html, path


@pytest.mark.django_db
def test_the_logged_in_shell_keeps_its_entries():
    user = _user()
    html = _client(user).get("/ask/").content.decode()

    assert 'href="/ask/"' in html
    assert 'href="/runs/"' in html and "我的提问" in html
    assert user.username in html and "退出" in html
    assert 'href="/login/"' not in html


@pytest.mark.django_db
def test_the_forbidden_page_offers_no_login_entry():
    """没有权限的页面也不把访客引去登录（维护者身份但没有新增权限 → 403）。"""
    page = _client(_user(is_staff=True)).get("/admin/agent/run/add/")

    assert page.status_code == 403
    html = page.content.decode()
    assert 'href="/login/"' not in html
    assert 'href="/ask/"' in html


# ---------------------------------------------------------------- 来源记录的可见面

# 一条能被真实解析、也能在页面上被认出来的来源记录
SECRETS = ("114.114.114.114", "中国 江苏省 南京市", "南京新锋信息", "secret-agent/9.9")


def _tag(run, ip="114.114.114.114", region="中国 江苏省 南京市", isp="南京新锋信息"):
    AnonymousAsk.objects.filter(run=run).update(
        ip=ip, region=region, isp=isp, user_agent="secret-agent/9.9"
    )


@pytest.mark.django_db
def test_the_source_record_never_reaches_a_page():
    run = _anonymous_run(status=Run.Status.ANSWERED, answer="他说过这个位置附近是底部。")
    _tag(run)
    call = RunEvent.append(run, "answerer", RunEvent.Kind.MODEL_CALL, {"purpose": "answer"})

    client = Client()
    pages = {
        "运行页": f"/runs/{run.pk}/",
        "轨迹片段": f"/runs/{run.pk}/trace/",
        "节点详情": f"/runs/{run.pk}/steps/{call.seq}/",
        "提问页（最近的匿名提问）": "/ask/",
    }
    for name, path in pages.items():
        response = client.get(path)
        assert response.status_code == 200, name
        for secret in SECRETS:
            assert secret not in response.content.decode(), (name, secret)


@pytest.mark.django_db(transaction=True)
def test_the_source_record_never_reaches_a_socket(quiet_push):
    run = _anonymous_run()
    _tag(run)

    async def case():
        first = await async_append(run, "router", "stage_start")
        last = await async_append(run, "answerer", "model_call")
        comm = _anonymous_socket(run)
        assert (await comm.connect())[0]
        frames = [await comm.receive_json_from(timeout=TIMEOUT) for _ in range(2)]
        assert [frame["seq"] for frame in frames] == [first, last]

        await async_finish(run.pk, Run.Status.ANSWERED)
        await _nudge(run.pk, last)
        frames.append(await comm.receive_json_from(timeout=TIMEOUT))
        await comm.disconnect()
        return frames

    frames = _scenario(case())
    assert frames[-1]["type"] == "run_terminal"
    dumped = json.dumps(frames, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in dumped, secret


# ---------------------------------------------------------------- 后台


def _root():
    return get_user_model().objects.create_superuser(
        username=f"root-{uuid.uuid4().hex[:6]}", password="root-pass-123"
    )


@pytest.mark.django_db
def test_the_admin_lists_source_records_newest_first_and_reads_only():
    older = _anonymous_run(question="更早的匿名问题")
    _tag(older, ip="114.114.114.114", region="中国 江苏省 南京市", isp="南京新锋信息")
    Run.objects.filter(pk=older.pk).update(created_at=timezone.now() - timedelta(hours=1))
    newer = _anonymous_run(question="最近的匿名问题")
    _tag(newer, ip="223.5.5.5", region="中国 浙江省 杭州市", isp="阿里")

    client = _client(_root())
    page = client.get("/admin/agent/anonymousask/")
    assert page.status_code == 200
    html = page.content.decode()
    assert html.index("223.5.5.5") < html.index("114.114.114.114"), "由近及远"
    assert "中国 浙江省 杭州市" in html and "阿里" in html
    assert "secret-agent/9.9" in html

    found = client.get("/admin/agent/anonymousask/", {"q": "114.114.114.114"}).content.decode()
    assert "114.114.114.114" in found and "223.5.5.5" not in found
    # 只读：没有新增入口
    assert client.get("/admin/agent/anonymousask/add/").status_code == 403


@pytest.mark.django_db
def test_only_staff_can_see_source_records():
    assert _client(_user()).get("/admin/agent/anonymousask/").status_code == 302
    assert Client().get("/admin/agent/anonymousask/").status_code == 302


@pytest.mark.django_db
def test_the_run_admin_names_anonymous_asks_and_finds_them_by_ip():
    run = _anonymous_run(question="后台里按地址找得到的提问")
    _tag(run)

    client = _client(_root())
    listing = client.get("/admin/agent/run/").content.decode()
    assert "匿名提问" in listing, "没有账号的运行在归属一栏写明是匿名提问"
    found = client.get("/admin/agent/run/", {"q": "114.114.114.114"}).content.decode()
    assert "后台里按地址找得到的提问" in found

    detail = client.get(f"/admin/agent/run/{run.pk}/change/").content.decode()
    assert "114.114.114.114" in detail and "中国 江苏省 南京市" in detail
