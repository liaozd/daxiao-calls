"""脚本化演示（design D11）：没有模型凭据也能走通真实编排。

替身从工具返回的观测里读出 ref 与原文行，据此构造合契约的输出 ——
真实图、真实工具、真实闸门，只有「模型」是脚本。产出的运行标 ``origin=demo``，
可直接发布为公开示例（specs/execution-visualization「公开示例」）。

演示刻意包含一次修订：第一稿带一条不在语料里的引用，被闸门打回后重做 ——
回放里能看到完整的环线。``--pace`` 在每次模型调用之间停顿，事件照常经渠道层
推送，可以当场在浏览器里看实时点亮。
"""

import json
import re
import time
import uuid

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.agent.models import Run
from apps.agent.services import graph, llm, tools
from apps.kb.models import Chunk, IndexBar

QUESTION = "他对3300点是怎么看的"
DEMO_ANSWER = "他确实谈过这个点位，原话见下方引用。"
# 第一稿里故意放一条不在语料中的引用：闸门部分剔除 → 修订回边 → 干净的第二稿
DEMO_FAKE_QUOTE = "这句演示用引用并不在语料里，它应该被逐字校验剔除"

_MARKS = {
    "specialist": "你是检索专员",
    "answerer": "你是作答者",
    "verifier": "你是结论校验者",
}

_LEVEL_FORMS = ("3300点", "三千三百点", "三千三百", "3300")


def _usage() -> llm.Usage:
    return llm.Usage(input_tokens=11, output_tokens=7, cost_micros=42)


class DemoChat:
    """按角色给合契约的固定输出；素材从真实工具观测里现取。"""

    def __init__(self, *, pace_seconds: float = 0.0):
        self.pace_seconds = pace_seconds
        self.answer_turns = 0
        self.specialist_turns = 0

    def __call__(self, messages, **kwargs):
        if self.pace_seconds > 0:
            time.sleep(self.pace_seconds)
        system = messages[0]["content"]
        user = messages[1]["content"] if len(messages) > 1 else ""
        for role, mark in _MARKS.items():
            if mark in system:
                return getattr(self, f"_{role}")(user, messages)
        # 路由不落到这里（演示注入了确定性裁决入口）
        return self._result(QUESTION)

    def _result(self, text, **kwargs) -> llm.ChatResult:
        return llm.ChatResult(
            text=text, usage=_usage(), model="demo-script", **kwargs
        )

    # ---------------------------------------------------------------- 检索

    def _specialist(self, user, messages):
        self.specialist_turns += 1
        if self.specialist_turns == 1:
            # 第一轮：发一次工具调用（演示工具循环）
            call = llm.ToolCall(
                call_id="demo-search-1",
                name=tools.TOOL_SEARCH,
                arguments=json.dumps({"query": "3300点 底部"}, ensure_ascii=False),
            )
            return self._result("", tool_calls=[call])

        ref, quote = self._evidence_from(messages)
        claims = []
        if ref and quote:
            # 模型成帧：原话取自观测里的逐字行，日期留给规则侧（视频发布日期）
            claims = [{"quote": quote, "ref": ref}]
        return self._result(
            json.dumps(
                {
                    "found": bool(ref),
                    "notes": "演示脚本：一轮工具调用即收尾",
                    "refs": [ref] if ref else [],
                    "claims": claims,
                },
                ensure_ascii=False,
            )
        )

    def _evidence_from(self, messages) -> tuple[str | None, str | None]:
        """从工具观测里解析 (ref, 含点位写法的原文行)。"""
        for message in reversed(messages):
            if message.get("role") != "tool":
                continue
            text = str(message.get("content") or "")
            match = re.search(r"ref=chunk:(\d+)", text)
            if not match:
                continue
            ref = f"chunk:{match.group(1)}"
            for line in text.splitlines():
                stripped = line.strip()
                if stripped and any(form in stripped for form in _LEVEL_FORMS):
                    return ref, stripped
            return ref, None
        return None, None

    # ---------------------------------------------------------------- 作答

    def _answerer(self, user, messages):
        self.answer_turns += 1
        citation = self._citation_from(messages)
        if "修订要求" in user or self.answer_turns > 1:
            # 修订稿：干净的一稿
            return self._result(self._answer_json([citation]))
        # 首稿：带一条假引用，让闸门部分剔除并触发修订
        fake = {"quote": DEMO_FAKE_QUOTE, "locator": "chunk:999999", "label": "self_assertion"}
        return self._result(self._answer_json([citation, fake]))

    def _citation_from(self, messages) -> dict:
        ref, quote = self._evidence_from(messages)
        if not (ref and quote):
            # 观测里没拿到（检索未命中时）：直接找一块含点位写法的语料作素材
            chunk = (
                Chunk.objects.filter(text__icontains="3300点").first()
                or Chunk.objects.filter(text__icontains="三千三百").first()
            )
            if chunk is None:
                chunk = Chunk.objects.first()
            if chunk is not None:
                line = next(
                    (
                        stripped
                        for raw in chunk.text.splitlines()
                        for stripped in [raw.strip()]
                        if stripped and any(form in stripped for form in _LEVEL_FORMS)
                    ),
                    chunk.text[:60],
                )
                return {"quote": line, "locator": f"chunk:{chunk.pk}", "label": "self_assertion"}
            return {"quote": DEMO_FAKE_QUOTE, "locator": "chunk:999999", "label": "self_assertion"}
        return {"quote": quote, "locator": ref, "label": "self_assertion"}

    def _answer_json(self, citations: list[dict]) -> str:
        return json.dumps(
            {"answer": DEMO_ANSWER, "citations": citations}, ensure_ascii=False
        )

    # ---------------------------------------------------------------- 校验

    def _verifier(self, user, messages):
        return self._result(json.dumps({"checks": []}, ensure_ascii=False))


class Command(BaseCommand):
    help = "脚本化演示：无模型凭据走通真实编排（真实图 / 工具 / 闸门），产出 origin=demo 的运行"

    def add_arguments(self, parser):
        parser.add_argument("--pace", type=float, default=0.0, help="每次模型调用之间的停顿秒数")
        parser.add_argument("--password", default=None, help="演示账号密码（默认随机生成并打印）")

    def handle(self, *args, **options):
        if not Chunk.objects.exists():
            raise CommandError("语料为空：先运行 manage.py ingest")
        if not IndexBar.objects.exists():
            raise CommandError("行情为空：先运行 manage.py ingest")

        password = options["password"] or uuid.uuid4().hex[:12]
        user = self._demo_user(password)

        run = Run.objects.create(
            user=user,
            question=QUESTION,
            mode=Run.Mode.GROUNDED,
            origin="demo",
            thread_id=uuid.uuid4().hex,
        )
        chat = DemoChat(pace_seconds=float(options["pace"]))
        graph.run_question(
            run, chat=chat, adjudicate=lambda _q: "retrieval", registry=tools.build_registry()
        )
        run.refresh_from_db()
        self.stdout.write(
            self.style.SUCCESS(f"演示运行 #{run.pk}：{run.get_status_display()}")
        )
        self.stdout.write(f"以 demo / {password} 登录后打开 /runs/{run.pk}/ 观看轨迹")

    def _demo_user(self, password: str):
        User = get_user_model()
        user, created = User.objects.get_or_create(username="demo")
        if created or not user.has_usable_password():
            user.set_password(password)
            user.save(update_fields=["password"])
        return user
