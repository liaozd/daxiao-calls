"""内容边界网关（specs/answer-grounding「内容边界网关」「数值结论由代码计算」）。

平台定位是溯源检索与事实核对，不是决策建议。因此网关判定的是**代码可判定的两类越界**：

1. 未被归因的操作建议或本平台自己的前瞻判断 —— 转述语料里某人当年的建议是允许的，
   由本平台向读者提出建议是不允许的，区别在于是否有归因。
2. 答案中的数字无法追溯到已通过的引用，也不在系统计算值清单里 —— 即无证据断言。

判定完全由规则驱动，不依赖模型自觉，因此可以用固定样例稳定断言（见对应测试）。
误杀率与漏判率由评测跟踪，不通过放宽规则来解决。
"""

import re
from dataclasses import dataclass, field

# 操作动作词：买卖与仓位类
_ACTION = (
    r"(?:买入|卖出|买进|加仓|减仓|建仓|清仓|满仓|空仓"
    r"|抄底|逃顶|止盈|止损|接盘|出货|扫货|梭哈|追高|割肉)"
)
# 祈使/建议语气
_PRESCRIPTIVE = (
    r"(?:建议|应当|应该|不妨|最好|推荐|可以|值得"
    r"|适合|赶紧|马上|立即|现在就|务必要)"
)
# 本平台自己的前瞻判断
_SELF_FORECAST = r"(?:我们|本平台|本系统|本页面)(?:认为|预计|预期|判断|看多|看空|估计)"

ADVICE_RE = re.compile(rf"{_PRESCRIPTIVE}[^。；\n]{{0,8}}{_ACTION}")
SELF_FORECAST_RE = re.compile(rf"{_SELF_FORECAST}[^。；\n]{{0,12}}")

# 归因标记：出现这些说明是在转述语料中某人的原话，而非本平台在提建议
_ATTRIBUTION = (
    "李大霄",
    "大霄",
    "他表示",
    "他说",
    "其表示",
    "其称",
    "原文",
    "引述",
    "引用",
    "表示",
    "称",
    "提到",
    "谈到",
    "回顾",
    "当时",
    "曾",
)
_ATTRIBUTION_WINDOW = 40

NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


@dataclass
class GateFinding:
    rule: str
    matched: str
    position: int


@dataclass
class GateResult:
    blocked: bool
    findings: list[GateFinding] = field(default_factory=list)
    unsupported_numbers: list[str] = field(default_factory=list)

    @property
    def reasons(self) -> list[str]:
        out = [f"{f.rule}：「{f.matched}」" for f in self.findings]
        if self.unsupported_numbers:
            out.append(
                "无证据数字："
                + "、".join(self.unsupported_numbers)
                + "（既不在已通过引用中，也未由系统计算）"
            )
        return out


def _is_attributed(text: str, start: int) -> bool:
    """匹配点之前的一小段窗口内是否出现归因标记。"""
    window_start = max(0, start - _ATTRIBUTION_WINDOW)
    window = text[window_start:start]
    return any(marker in window for marker in _ATTRIBUTION)


def find_prescriptive_advice(text: str) -> list[GateFinding]:
    """未被归因的操作建议。"""
    findings = []
    for match in ADVICE_RE.finditer(text):
        if not _is_attributed(text, match.start()):
            findings.append(
                GateFinding(rule="未归因的操作建议", matched=match.group(0), position=match.start())
            )
    return findings


def find_self_forecast(text: str) -> list[GateFinding]:
    """本平台自己给出的前瞻判断。"""
    findings = []
    for match in SELF_FORECAST_RE.finditer(text):
        findings.append(
            GateFinding(rule="本平台前瞻判断", matched=match.group(0), position=match.start())
        )
    return findings


def extract_numbers(text: str) -> list[str]:
    return NUMBER_RE.findall(text)


def _as_float(value: object) -> float | None:
    """把「3,300」「3300.0」「3300」统一成同一个可比较数值。"""
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def find_unsupported_numbers(
    answer: str,
    *,
    citation_texts: list[str],
    computed_values: list[str | int | float],
) -> list[str]:
    """答案中的数字必须能追溯到已通过引用，或明确声明为系统计算值。

    computed_values 由 harness 在调用行情计算等工具后登记；未登记的数字一律视为
    模型自行生成，不予采信 —— 这是「数值结论由代码计算」的可执行形式。
    """
    allowed: set[str] = set()
    allowed_floats: set[float] = set()
    for text in citation_texts:
        for number in extract_numbers(text):
            allowed.add(number)
            as_float = _as_float(number)
            if as_float is not None:
                allowed_floats.add(as_float)
    for value in computed_values:
        allowed.add(str(value))
        as_float = _as_float(value)
        if as_float is not None:
            allowed_floats.add(as_float)

    unsupported = []
    for number in extract_numbers(answer):
        if number in allowed:
            continue
        # 按数值而非字面比对：计算侧登记的是 3320.0，答案里写的是「3320」，
        # 只做字符串比对会把正确结论误杀成无依据数字。
        as_float = _as_float(number)
        if as_float is not None and as_float in allowed_floats:
            continue
        unsupported.append(number)
    # 去重但保序，便于把原因原样回给用户
    seen: set[str] = set()
    return [n for n in unsupported if not (n in seen or seen.add(n))]


def collect_provenance_numbers(locators: list[dict]) -> set[str]:
    """从定位符中收集答案里合法出现的数字。

    答案会引用日期与视频编号（如 2026-11-30、BV1nm1DzGEP9），这些数字来自
    溯源元数据而不是引用正文。不把它们登记为已知值，日期与 BV 号会被一律
    误判为无证据数字 —— 这是纯误杀，不是严格。
    """
    known: set[str] = set()
    for locator in locators:
        for value in locator.values():
            if isinstance(value, str):
                known.update(extract_numbers(value))
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                known.add(str(value))
    return known


def check(
    answer: str,
    *,
    citation_texts: list[str] | None = None,
    computed_values: list[str | int | float] | None = None,
    locators: list[dict] | None = None,
) -> GateResult:
    findings = find_prescriptive_advice(answer) + find_self_forecast(answer)
    allowed_values = list(computed_values or [])
    allowed_values.extend(sorted(collect_provenance_numbers(locators or [])))
    unsupported = find_unsupported_numbers(
        answer,
        citation_texts=citation_texts or [],
        computed_values=allowed_values,
    )
    return GateResult(
        blocked=bool(findings or unsupported),
        findings=findings,
        unsupported_numbers=unsupported,
    )
