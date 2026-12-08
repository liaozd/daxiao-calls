"""执行替身的公共件（第 4 / 5 组用例共用）。

5.8 之后「无引用不发布」是硬约束：作答者给出的引用必须能定位回源文本，
否则任何走完闸门的用例都得自己造一遍语料行。这里把「造一条可定位的原文」和
「按契约作答」两件事收在一处，替身才不会各写各的、各自写错。
"""

import json
import uuid

from apps.kb.models import Chunk
from tests.test_retrieval_db import _chunk, _corpus, _document

# 引用原文的三条约束：不含点位数字（免得被别的检索用例召回成多一条命中）、
# 不含操作建议（不会被内容边界网关拦）、带第一人称（语义标签能判成本人宣称）
QUOTE = "李大霄在直播里说：我一直认为这个位置是钻石底"
SPECIALIST_MARK = "你是检索专员"
ANSWERER_MARK = "你是作答者"
VERIFIER_MARK = "你是结论校验者"


def source(text: str = QUOTE, *, external_id: str = "BV1fakes0000") -> Chunk:
    """一条能按 `chunk:<id>` 定位回去的原文。"""
    doc = _document(_corpus(f"fake-{uuid.uuid4().hex[:6]}"), external_id=external_id)
    return _chunk(doc, text)


def answer_json(answer: str, *, quote: str, ref: str, label: str = "self_assertion") -> str:
    """作答者的契约输出。"""
    return json.dumps(
        {
            "answer": answer,
            "citations": [{"quote": quote, "locator": ref, "label": label}],
        },
        ensure_ascii=False,
    )


def verified_plan(checks: list[dict] | None = None) -> str:
    """校验者的契约输出；默认空清单，让不关心校验的用例别触发格式自纠。"""
    return json.dumps({"checks": checks or []}, ensure_ascii=False)


def structured(messages: list, answer: str, origin: Chunk) -> str:
    """按角色给合契约的结构化输出：作答者交引用，校验者交核对清单。"""
    system = messages[0]["content"]
    if VERIFIER_MARK in system:
        return verified_plan()
    return answer_json(answer, quote=origin.text, ref=f"chunk:{origin.pk}")
