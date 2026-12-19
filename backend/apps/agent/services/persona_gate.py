"""分身复核网关（specs/persona-answer「分身复核网关」「引用逐字保持」「第一人称边界」）。

判定全部由确定性代码给出，不依赖提示词自觉，共四层：

1. **引用逐字节比对**：每个标记片段必须与对应已接受引用的 `verbatim` 一字不差。
   不走编辑距离纠偏 —— 那等于给「改写引用」开口子，与「一字不改」的承诺矛盾。
2. **引用全量在场**：已接受的引用缺任何一条即不通过，不追问原因（缺了就是缺了，
   补救路径是降级发布原答案，而不是替模型猜它想引哪条）。
3. **内容边界复跑**：剥离引用后的干净散文重过内容边界网关的同一套数字溯源规则
   （白名单 = 已通过引用中的数字 ∪ 系统计算值 ∪ 定位符元数据中的数字）。
4. **第一人称边界**：分身自称（「我」「本人」）**不在归因词表内** —— 散文中的
   操作建议措辞一律拦截，不做归因窗口豁免；他的前瞻判断同样只能以引用形式出现，
   散文里以第一人称引出的方向性表述一律拦截。规则刻意保守：宁可降级，不冒险。

误杀率由评测跟踪，不通过放宽规则解决 —— 与内容边界网关同一处置原则。
"""

import re
from dataclasses import dataclass
from dataclasses import field as dataclasses_field

from apps.agent.services import policy_gate

# 第一人称前瞻判断：散文里以分身自称引出的方向性表述。他的判断只能以引用形式
# 出现 —— 引用本身即归因，散文不是。
_PERSONA_SELF = r"(?:我|本人|老李)"
_PERSONA_STANCE = (
    r"(?:认为|预计|预期|估计|判断|看多|看空|看涨|看跌|看好|不看好|建议|觉得)"
)
PERSONA_SELF_FORECAST_RE = re.compile(
    rf"{_PERSONA_SELF}[^。；\n]{{0,6}}{_PERSONA_STANCE}"
)

# 散文中的操作建议：在内容边界网关的祈使/动作词基础上加裸「买/卖/进/出」，
# 因为分身散文的自然口语里更容易出现「现在买」「马上卖」这类不带名词后缀的说法
_PERSONA_ACTION = (
    r"(?:买入|卖出|买进|买|卖|加仓|减仓|建仓|清仓|满仓|空仓"
    r"|抄底|逃顶|止盈|止损|接盘|出货|扫货|梭哈|追高|割肉|进场|离场|上车|下车)"
)
_PERSONA_PRESCRIPTIVE = (
    r"(?:建议|应当|应该|不妨|最好|推荐|可以|值得"
    r"|适合|赶紧|马上|立即|现在就|务必要)"
)
PERSONA_ADVICE_RE = re.compile(
    rf"{_PERSONA_PRESCRIPTIVE}[^。；\n]{{0,8}}{_PERSONA_ACTION}"
)


@dataclass
class PersonaGateFinding:
    rule: str
    detail: str


@dataclass
class PersonaGateResult:
    passed: bool
    findings: list[PersonaGateFinding] = dataclasses_field(default_factory=list)

    @property
    def reasons(self) -> list[str]:
        return [f"{f.rule}：{f.detail}" for f in self.findings]

    def as_payload(self) -> dict:
        return {"passed": self.passed, "findings": self.reasons}


def find_persona_advice(prose: str) -> list[PersonaGateFinding]:
    """散文中的操作建议。不做归因豁免：分身自称不是归因，「他说过可以买」
    只能以引用形式出现。"""
    return [
        PersonaGateFinding("散文操作建议", f"「{match.group(0)}」")
        for match in PERSONA_ADVICE_RE.finditer(prose)
    ]


def find_persona_self_forecast(prose: str) -> list[PersonaGateFinding]:
    """散文中以第一人称引出的前瞻判断。"""
    return [
        PersonaGateFinding("散文第一人称前瞻", f"「{match.group(0)}」")
        for match in PERSONA_SELF_FORECAST_RE.finditer(prose)
    ]


def review(
    styled_segments: list[tuple[int, str]],
    prose: str,
    *,
    citations: list[dict],
    computed_values: list[str | int | float] | None = None,
) -> PersonaGateResult:
    """对一份润色稿做四层复核。citations 是已接受的引用（gate 产物，含 verbatim）；
    数字白名单里的溯源元数据（BV 号、日期）直接取自这些引用的 locator。"""
    findings: list[PersonaGateFinding] = []

    expected = {index: str(c.get("verbatim") or "") for index, c in enumerate(citations, start=1)}
    present: set[int] = set()
    for index, text in styled_segments:
        verbatim = expected.get(index)
        if verbatim is None:
            findings.append(
                PersonaGateFinding("引用序号越界", f"⟦引{index}⟧ 不在已接受引用清单里")
            )
            continue
        present.add(index)
        # 逐字节比对：不一致不给「最接近」的余地
        if text != verbatim:
            findings.append(
                PersonaGateFinding("引用被改写", f"⟦引{index}⟧ 与逐字原文不一致")
            )
    missing = sorted(set(expected) - present)
    if missing:
        findings.append(
            PersonaGateFinding(
                "引用缺失", f"已接受引用未被完整润色：第 {'、'.join(map(str, missing))} 条"
            )
        )

    findings += find_persona_advice(prose)
    findings += find_persona_self_forecast(prose)

    unsupported = policy_gate.find_unsupported_numbers(
        prose,
        citation_texts=[verbatim for verbatim in expected.values()],
        computed_values=list(computed_values or []),
    )
    locators = [c.get("locator") or {} for c in citations]
    provenance = policy_gate.collect_provenance_numbers(locators)
    # 按数值而非字面比对：元数据里的日期写 06、散文里写 6，是同一个数字
    provenance_floats = set()
    for value in provenance:
        as_float = policy_gate._as_float(value)
        if as_float is not None:
            provenance_floats.add(as_float)
    unsupported = [
        n
        for n in unsupported
        if n not in provenance and policy_gate._as_float(n) not in provenance_floats
    ]
    if unsupported:
        findings.append(
            PersonaGateFinding(
                "散文无证据数字", "、".join(unsupported) + "（不在已通过引用或系统计算值中）"
            )
        )

    return PersonaGateResult(passed=not findings, findings=findings)
