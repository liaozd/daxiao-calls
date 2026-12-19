"""年度统计（task 2.11，specs/insight-presentation「年度统计透明度」）。

与 scripts/insights.ts 逐行对应：窗口统计、代表案例评分与选取、年度主题、
确定性摘要。命中率与平均收益用 toFixed 语义舍入；主题并列按码点排序
（design D4 的有意差异，TS 侧已同步改为码点比较）。
"""

from dataclasses import dataclass, field
from typing import Any

from .constants import CLAIM_SCHEMA_VERSION, ClaimType
from .rounding import js_number_str, js_to_fixed
from .types import Call, IndexBarData, Verification
from .verification import call_public_id, is_public_semantic_call, is_verifiable_call, verify_call

__all__ = [
    "METHODOLOGY",
    "InsightCase",
    "InsightsFile",
    "ThemeInsight",
    "WindowInsight",
    "YearInsight",
    "build_insights",
    "deterministic_summary",
]

METHODOLOGY = (
    "仅统计李大霄本人、已通过校验且置信度≥0.6的语义观点；方向正确性只对无额外条件、"
    "可映射到上证指数的看多/看空观点计算。30/90日按交易日计，未成熟样本不计入命中率。"
)


@dataclass
class WindowInsight:
    matured: int = 0
    correct: int = 0
    incorrect: int = 0
    accuracy: float | None = None
    average_return: float | None = None

    def to_ts(self) -> dict[str, Any]:
        return {
            "matured": self.matured,
            "correct": self.correct,
            "incorrect": self.incorrect,
            "accuracy": self.accuracy,
            "averageReturn": self.average_return,
        }


@dataclass(frozen=True)
class InsightCase:
    id: str
    date: str
    bv: str
    quote: str
    type: str
    subject: str
    direction: str
    index_level: int | None
    horizon: str
    condition: str | None
    confidence: float
    verifiable: bool
    d30: float | None
    d90: float | None
    direction_correct30: bool | None
    direction_correct90: bool | None

    def to_ts(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "date": self.date,
            "bv": self.bv,
            "quote": self.quote,
            "type": self.type,
            "subject": self.subject,
            "direction": self.direction,
            "indexLevel": self.index_level,
            "horizon": self.horizon,
            "condition": self.condition,
            "confidence": self.confidence,
            "verifiable": self.verifiable,
            "d30": self.d30,
            "d90": self.d90,
            "directionCorrect30": self.direction_correct30,
            "directionCorrect90": self.direction_correct90,
        }


@dataclass(frozen=True)
class ThemeInsight:
    name: str
    count: int


@dataclass
class YearInsight:
    year: str
    candidate_count: int = 0
    semantic_count: int = 0
    verifiable_count: int = 0
    directions: dict[str, int] = field(default_factory=lambda: {"看多": 0, "看空": 0, "中性": 0})
    windows: dict[str, WindowInsight] = field(
        default_factory=lambda: {"d30": WindowInsight(), "d90": WindowInsight()}
    )
    themes: list[ThemeInsight] = field(default_factory=list)
    cases: list[InsightCase] = field(default_factory=list)
    summary: str = ""

    def to_ts(self) -> dict[str, Any]:
        return {
            "year": self.year,
            "candidateCount": self.candidate_count,
            "semanticCount": self.semantic_count,
            "verifiableCount": self.verifiable_count,
            "directions": self.directions,
            "windows": {key: value.to_ts() for key, value in self.windows.items()},
            "themes": [{"name": t.name, "count": t.count} for t in self.themes],
            "cases": [c.to_ts() for c in self.cases],
            "summary": self.summary,
        }


@dataclass
class InsightsFile:
    schema_version: int
    generated_at: str
    methodology: str
    years: list[YearInsight]

    def to_ts(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "generatedAt": self.generated_at,
            "methodology": self.methodology,
            "years": [y.to_ts() for y in self.years],
        }


def _empty_window() -> WindowInsight:
    return WindowInsight()


def _window_stats(rows: list[tuple[Call, Verification]], key: str) -> WindowInsight:
    out = _empty_window()
    returns: list[float] = []
    for _call, ver in rows:
        value = ver.d30 if key == "d30" else ver.d90
        if value is None:
            continue
        out.matured += 1
        returns.append(value)
        correct = ver.direction_correct30 if key == "d30" else ver.direction_correct90
        if correct is True:
            out.correct += 1
        if correct is False:
            out.incorrect += 1
    if out.matured > 0:
        out.accuracy = js_to_fixed(out.correct / out.matured * 100, 1)
        # 与 TS reduce 相同的从左到右浮点累加，保证位级一致
        total = 0.0
        for value in returns:
            total = total + value
        out.average_return = js_to_fixed(total / len(returns), 2)
    return out


def _case_from(call: Call, ver: Verification) -> InsightCase:
    verifiable = is_verifiable_call(call)
    return InsightCase(
        id=call_public_id(call),
        date=call.date,
        bv=call.bv,
        quote=call.quote,
        type=call.type.value,
        subject=call.subject.value,
        direction=call.direction.value,
        index_level=call.index_level,
        horizon=call.horizon.value,
        condition=call.condition,
        confidence=call.confidence,
        verifiable=verifiable,
        d30=ver.d30 if verifiable else None,
        d90=ver.d90 if verifiable else None,
        direction_correct30=ver.direction_correct30,
        direction_correct90=ver.direction_correct90,
    )


def _case_score(call: Call, ver: Verification) -> float:
    specificity = (
        30 if call.index_level is not None else 20 if call.type is ClaimType.TOP_BOTTOM else 10
    )
    verifiable = is_verifiable_call(call)
    if verifiable:
        maturity = 6 if ver.d90 is not None else 3 if ver.d30 is not None else 0
        magnitude = max(abs(ver.d30 or 0.0), abs(ver.d90 or 0.0))
    else:
        maturity = 0
        magnitude = 0.0
    return specificity + call.confidence * 10 + maturity + min(magnitude, 30)


def _select_cases(rows: list[tuple[Call, Verification]], limit: int = 8) -> list[InsightCase]:
    # TS 比较器：分数降序 → 日期降序 → bv 升序。三段稳定排序组合出同序。
    scored = [(call, ver, _case_score(call, ver)) for call, ver in rows]
    ordered = sorted(scored, key=lambda row: row[0].bv)
    ordered = sorted(ordered, key=lambda row: row[0].date, reverse=True)
    ordered = sorted(ordered, key=lambda row: -row[2])

    picked: list[tuple[Call, Verification, float]] = []
    per_video: dict[str, int] = {}
    per_theme: dict[str, int] = {}
    for call, ver, _score in ordered:
        theme = call.canonical_claim_key or f"{call.subject.value}-{call.type.value}"
        if per_video.get(call.bv, 0) >= 2 or per_theme.get(theme, 0) >= 3:
            continue
        picked.append((call, ver, _score))
        per_video[call.bv] = per_video.get(call.bv, 0) + 1
        per_theme[theme] = per_theme.get(theme, 0) + 1
        if len(picked) >= limit:
            break
    return [_case_from(call, ver) for call, ver, _ in picked]


def deterministic_summary(year: YearInsight) -> str:
    if year.semantic_count == 0:
        return (
            f"本年暂无已确认的语义观点（当前 {year.candidate_count} 条待复核条目）；"
            "观点数据生成后，这里会呈现可验证的年度复盘。"
        )
    d30 = year.windows["d30"]
    d90 = year.windows["d90"]

    def accuracy(stats: WindowInsight) -> str:
        if stats.matured > 0:
            # 模板串内插数字按 JS String 语义渲染（100.0 → "100"）
            return f"{stats.correct}/{stats.matured}（{js_number_str(stats.accuracy)}%）"
        return "暂无成熟样本"

    return (
        f"本年确认 {year.semantic_count} 条本人语义观点，"
        f"其中 {year.verifiable_count} 条可映射到上证指数验证。"
        f"30 个交易日方向判断 {accuracy(d30)}；"
        f"90 个交易日方向判断 {accuracy(d90)}。"
        "未成熟、条件性和其他标的观点不纳入方向命中率。"
    )


def build_insights(calls: list[Call], index: list[IndexBarData], generated_at: str) -> InsightsFile:
    by_year: dict[str, list[Call]] = {}
    for call in calls:
        by_year.setdefault(call.date[:4], []).append(call)

    years: list[YearInsight] = []
    for year_key in sorted(by_year.keys()):
        year_calls = by_year[year_key]
        semantic = [c for c in year_calls if is_public_semantic_call(c)]
        rows = [
            (claim, verify_call(claim, index))
            for claim in semantic
        ]
        rows = [
            (claim, ver)
            for claim, ver in rows
            if ver.close_at_call is not None and is_verifiable_call(claim)
        ]
        directions = {"看多": 0, "看空": 0, "中性": 0}
        themes: dict[str, int] = {}
        for call in semantic:
            directions[call.direction.value] += 1
            theme = call.canonical_claim_key or f"{call.subject.value}·{call.type.value}"
            themes[theme] = themes.get(theme, 0) + 1
        insight = YearInsight(
            year=year_key,
            candidate_count=len(year_calls),
            semantic_count=len(semantic),
            verifiable_count=len(rows),
            directions=directions,
            windows={"d30": _window_stats(rows, "d30"), "d90": _window_stats(rows, "d90")},
            themes=[
                ThemeInsight(name=name, count=count)
                for name, count in sorted(themes.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
            ],
            cases=_select_cases([(call, verify_call(call, index)) for call in semantic]),
            summary="",
        )
        insight.summary = deterministic_summary(insight)
        years.append(insight)

    return InsightsFile(
        schema_version=CLAIM_SCHEMA_VERSION,
        generated_at=generated_at,
        methodology=METHODOLOGY,
        years=years,
    )
