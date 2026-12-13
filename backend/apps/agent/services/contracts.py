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
    # 模型成帧的断言清单（specs/evidence-judgment「断言成帧」）：缺省即无断言，
    # 不构成契约违规 —— 多数问题本来就没有可核对的说法
    claims: tuple[dict, ...] = ()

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


def _claim_entry(item: Any) -> dict | None:
    """一条模型成帧断言的最小形状：quote 必有，其余可选。"""
    if not isinstance(item, dict):
        return None
    quote = _text(item.get("quote"))
    if not quote:
        return None
    entry: dict[str, Any] = {"quote": quote}
    ref = _text(item.get("ref"))
    if ref and _LOCATOR_RE.match(ref):
        entry["ref"] = ref
    date_value = _text(item.get("date"))
    if date_value:
        entry["date"] = date_value
    level = item.get("level")
    if isinstance(level, int) and not isinstance(level, bool):
        entry["level"] = level
    direction = item.get("direction")
    if direction in ("up", "down"):
        entry["direction"] = direction
    return entry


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

    # claims 可整体缺省；一旦给出，条目就要有 quote —— 模型显然没理解契约时
    # 回灌自纠，与 citations 的处理同一逻辑
    claims: list[dict] = []
    raw_claims = payload.get("claims")
    malformed_claims = 0
    if raw_claims not in (None, []):
        if not isinstance(raw_claims, list):
            violations.append("claims 必须是数组")
            raw_claims = []
        for item in raw_claims:
            entry = _claim_entry(item)
            if entry is None:
                malformed_claims += 1
            else:
                claims.append(entry)
        if malformed_claims:
            violations.append(f"claims 里有 {malformed_claims} 条不是带 quote 的对象")

    if violations:
        return SpecialistReport(None, "", (), unknown, tuple(violations))
    return SpecialistReport(found, notes.strip(), tuple(refs), unknown, (), tuple(claims))


# ------------------------------------------------------------------ 分身润色契约
#
# 保护片段协议（specs/persona-answer「引用逐字保持」）：润色稿里每条已接受的引用
# 以成对标记包裹，标记内部必须是逐字原文。标记语法刻意选用正文中不会出现的
# 全角括号字符，模型照抄引用时不会与中文标点混淆：
#
#   ⟦引1⟧引用原文⟦/引⟧
#
# n 是引用清单里的 1 起始序号。复核器按标记抽取片段做**逐字节比对**，不走编辑
# 距离纠偏 —— 那等于给「改写引用」开口子，与「一字不改」的承诺矛盾。


_PERSONA_OPEN_RE = re.compile(r"⟦引(\d+)⟧")
_PERSONA_CLOSE = "⟦/引⟧"
# 两种标记本身：plain_text 只去语法，不动引用正文
_PERSONA_MARK_GLYPHS = re.compile(r"⟦引\d+⟧|⟦/引⟧")


@dataclass(frozen=True)
class PersonaDraft:
    """润色契约的产物。`styled is None` 表示这份输出不可用（转降级）。

    segments 是 (引用序号, 标记内文本) 的出现序元组；prose 是剥离全部标记
    （连同其内部引用）后的散文，供复核网关做边界与数字检查。
    """

    styled: str | None
    segments: tuple[tuple[int, str], ...]
    prose: str
    violations: tuple[str, ...]

    @property
    def usable(self) -> bool:
        return self.styled is not None and not self.violations

    def event_payload(self, excerpt: str = "") -> dict:
        return {
            "violations": list(self.violations),
            "unknown_refs": 0,
            "excerpt": excerpt[:200],
        }

    def plain_text(self) -> str:
        """去掉标记语法后的成稿：引用留在原位，只是不再显示标记本身。"""
        if not self.styled:
            return ""
        return _PERSONA_MARK_GLYPHS.sub("", self.styled)


def _strip_markers(styled: str) -> str:
    """按标记切分成 [散文, 片段, 散文, 片段, ...]，重组时只留散文段。"""
    parts = _PERSONA_OPEN_RE.split(styled)
    # split 结果：[前导散文, n1, 内文1, 散文, n2, 内文2, ...]，内文里再按闭合标记切开
    prose_parts = [parts[0]]
    for i in range(1, len(parts) - 1, 2):
        _, _, after_close = parts[i + 1].partition(_PERSONA_CLOSE)
        prose_parts.append(after_close)
    if len(parts) % 2 == 0:
        # 最后一个开放标记没有闭合标记，剩余部分也属于散文候选
        prose_parts.append(parts[-1])
    return "".join(prose_parts)


def persona_draft(payload: dict | None, parse_error: str = "") -> PersonaDraft:
    """按保护片段协议解析润色稿。

    形状不合规时整份作废：一段「引用少包了标记」的润色稿无法与「分身在引用之外
    说了什么」划清界限，这正是第一人称边界要挡的东西，不能靠复核器猜。
    """
    if payload is None:
        return PersonaDraft(None, (), "", (parse_error or "输出无法解析",))

    violations: list[str] = []
    styled = payload.get("styled")
    if not isinstance(styled, str) or not styled.strip():
        return PersonaDraft(None, (), "", ("styled 必须是非空字符串",))

    # 标记配对：逐个开放标记找最近的闭合标记，禁止嵌套与悬空
    segments: list[tuple[int, str]] = []
    position = 0
    while True:
        opened = _PERSONA_OPEN_RE.search(styled, position)
        if opened is None:
            if _PERSONA_CLOSE in styled[position:]:
                violations.append("出现没有配对开放标记的闭合标记")
            break
        prose_before = styled[position : opened.start()]
        if _PERSONA_CLOSE in prose_before:
            violations.append("出现没有配对开放标记的闭合标记")
            break
        closed = styled.find(_PERSONA_CLOSE, opened.end())
        if closed < 0:
            violations.append(f"⟦引{opened.group(1)}⟧ 缺少闭合标记")
            break
        inner = styled[opened.end() : closed]
        if _PERSONA_OPEN_RE.search(inner):
            violations.append("标记不允许嵌套")
            break
        if not inner.strip():
            violations.append(f"⟦引{opened.group(1)}⟧ 内的引用为空")
            break
        segments.append((int(opened.group(1)), inner))
        position = closed + len(_PERSONA_CLOSE)

    if not segments and not violations:
        violations.append("styled 中没有任何引用标记：引用必须按序号包裹")

    # spans 与标记序列互相印证：两边都必须按出现顺序给出同一串序号
    raw_spans = payload.get("spans")
    if not isinstance(raw_spans, list):
        violations.append("spans 必须是数组")
    else:
        span_indexes: list[int] = []
        for item in raw_spans:
            cite = item.get("cite") if isinstance(item, dict) else None
            if not isinstance(cite, int) or isinstance(cite, bool) or cite < 1:
                span_indexes = []
                violations.append("spans 里的 cite 必须是正整数")
                break
            span_indexes.append(cite)
        if span_indexes and [n for n, _ in segments] != span_indexes:
            violations.append("spans 的顺序与 styled 中的标记顺序不一致")

    if violations:
        return PersonaDraft(None, (), "", tuple(violations))
    return PersonaDraft(styled, tuple(segments), _strip_markers(styled), ())
