"""结构化输出的解析与降级（task 4.8）。

模型的自由文本不进结论：先按契约解析。解析不了是**格式错误**（回灌给模型自纠，
连续到达上限转可解释拒答）；解析得了但某个字段无法判定是**明确未知值**（记下来）。
两者是不同事实 —— 把「没说」当成「说了没有」，或把坏定位符静默丢掉，都会让后续的
逐字校验失去抓手。
"""

import json
import re
from dataclasses import dataclass
from typing import Any

# 可追溯的定位符形状：片段、外置结果、视频编号（可带分段）。除此之外一律算未知。
_LOCATOR_RE = re.compile(r"^(?:chunk:\d+|spill:[0-9a-f]+|BV[0-9A-Za-z]+(?:#\d+)?)$")


def parse_object(text: str) -> tuple[dict | None, str]:
    """从模型输出里取一个 JSON 对象，容忍代码块围栏。

    取不到就返回可回灌给模型的说明 —— 「取不到就是取不到」，不猜、不从散文里抠字段。
    """
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        body = lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]
        cleaned = "\n".join(body).strip()
    if not cleaned:
        return None, "输出为空"
    try:
        payload = json.loads(cleaned)
    except ValueError:
        return None, "输出不是合法 JSON"
    if not isinstance(payload, dict):
        return None, f"输出应为 JSON 对象，实为 {type(payload).__name__}"
    return payload, ""


@dataclass(frozen=True)
class SpecialistReport:
    """检索角色的契约产物。`found is None` 表示「没判定」，不等于 `False`。"""

    found: bool | None
    notes: str
    refs: tuple[str, ...]
    unknown_refs: int
    violations: tuple[str, ...]

    @property
    def usable(self) -> bool:
        return not self.violations

    def event_payload(self, excerpt: str = "") -> dict:
        return {
            "violations": list(self.violations),
            "unknown_refs": self.unknown_refs,
            "excerpt": excerpt[:200],
        }


@dataclass(frozen=True)
class AnswerReport:
    """作答契约的产物。`answer is None` 表示这份输出不可用。"""

    answer: str | None
    citations: tuple[dict, ...]
    violations: tuple[str, ...]

    @property
    def usable(self) -> bool:
        return not self.violations

    def event_payload(self, excerpt: str = "") -> dict:
        return {
            "violations": list(self.violations),
            "unknown_refs": 0,
            "excerpt": excerpt[:200],
        }


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _locator(value: Any) -> dict:
    """定位符按契约可以写成字符串，统一成 dict 交给闸门，模板与校验都只看一种形状。"""
    if isinstance(value, dict):
        return value
    text = _text(value)
    return {"ref": text} if text else {}


def answer_report(payload: dict | None, parse_error: str = "") -> AnswerReport:
    """只做形状校验（每条引用要有 quote 与 locator），逐字交给准入闸门。

    在契约层判逐字会把「剔除哪条」和「为什么剔除」混成一个返回值，
    而剔除原因是拒答可解释性的组成部分。
    """
    if payload is None:
        return AnswerReport(None, (), (parse_error or "输出无法解析",))

    violations: list[str] = []
    answer = payload.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        violations.append("answer 必须是非空字符串")

    raw = payload.get("citations")
    if not isinstance(raw, list):
        violations.append("citations 必须是数组")
        raw = []

    citations: list[dict] = []
    malformed = 0
    for item in raw:
        quote = _text(item.get("quote")) if isinstance(item, dict) else ""
        if not quote:
            malformed += 1
            continue
        citations.append(
            {
                "quote": quote,
                "locator": _locator(item.get("locator")),
                "label": _text(item.get("label")),
            }
        )
    if malformed:
        # 缺 quote 的条目不是「少一条引用」：模型显然没理解契约，必须回灌自纠
        violations.append(f"citations 里有 {malformed} 条不是带 quote 的对象")

    if violations:
        return AnswerReport(None, (), tuple(violations))
    return AnswerReport(answer.strip(), tuple(citations), ())


@dataclass(frozen=True)
class VerifierPlan:
    """校验角色提出的核对清单：每条是一个「断言 + 用哪个工具怎么查」。"""

    checks: tuple[dict, ...]
    violations: tuple[str, ...]

    @property
    def usable(self) -> bool:
        return not self.violations

    def event_payload(self, excerpt: str = "") -> dict:
        return {"violations": list(self.violations), "unknown_refs": 0, "excerpt": excerpt[:200]}


def verifier_plan(payload: dict | None, parse_error: str = "") -> VerifierPlan:
    if payload is None:
        return VerifierPlan((), (parse_error or "输出无法解析",))
    raw = payload.get("checks")
    if not isinstance(raw, list):
        return VerifierPlan((), ("checks 必须是数组",))

    checks: list[dict] = []
    malformed = 0
    for item in raw:
        claim = _text(item.get("claim")) if isinstance(item, dict) else ""
        tool = _text(item.get("tool")) if isinstance(item, dict) else ""
        args = item.get("args") if isinstance(item, dict) else None
        if not claim or not tool or not isinstance(args, dict):
            malformed += 1
            continue
        checks.append({"claim": claim, "tool": tool, "args": args})
    if malformed:
        return VerifierPlan((), (f"checks 里有 {malformed} 条缺 claim/tool 或 args 不是对象",))
    return VerifierPlan(tuple(checks), ())


def specialist_report(payload: dict | None, parse_error: str = "") -> SpecialistReport:
    """按契约校验检索报告。

    有硬违规时整份作废（返回的 notes/refs 为空）：一份「一半可信」的报告最危险，
    它会让后面的准入闸门以为证据已经点齐。
    """
    if payload is None:
        return SpecialistReport(None, "", (), 0, (parse_error or "输出无法解析",))

    violations: list[str] = []
    found = payload.get("found")
    if not isinstance(found, bool):
        violations.append("found 必须是 true 或 false")
    notes = payload.get("notes")
    if not isinstance(notes, str):
        violations.append("notes 必须是字符串")
    raw_refs = payload.get("refs", [])
    if not isinstance(raw_refs, list):
        violations.append("refs 必须是字符串数组")
        raw_refs = []

    refs: list[str] = []
    unknown = 0
    for item in raw_refs:
        value = item.strip() if isinstance(item, str) else ""
        if _LOCATOR_RE.match(value):
            refs.append(value)
        else:
            unknown += 1

    if violations:
        return SpecialistReport(None, "", (), unknown, tuple(violations))
    return SpecialistReport(found, notes.strip(), tuple(refs), unknown, ())
