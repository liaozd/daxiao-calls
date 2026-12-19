"""意图路由：确定性门优先，模型只在规则不足时裁决。

顺序是有意的。模型裁决慢、要花钱、且同一问题换个措辞可能给出不同路径；
能用文本结构定下来的就不给它机会。只有真的判不出时才调模型，
模型失败则回退到检索路径并标记降级——回退到检索而不是拒答，是因为
「搜了没找到」由证据层给出可解释拒答，比路由层直接拒更准确。
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from apps.agent.services.refusal import Refusal, not_covered, out_of_scope
from apps.kb.services.levels import POINT_RE

# BV 号与 bilibili 链接：出现即说明问题指向某个具体视频，无需模型判断
BV_RE = re.compile(r"BV[0-9A-Za-z]{5,}")
BV_URL_RE = re.compile(r"bilibili\.com/video/(BV[0-9A-Za-z]{5,})", re.IGNORECASE)
# 日期信号分三档匹配，长式在前：完整日期、年月、仅年份。「2026年3月」这种
# 只到月份的说法在提问里很常见，漏掉它会把本可结构化核对的问题推给模型裁决。
DATE_RE = re.compile(
    r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?" r"|\d{4}[-/年]\d{1,2}月?" r"|\d{4}年"
)

# 与语料明显无关的领域信号：命中即不进检索
OFF_DOMAIN = (
    "天气", "气温", "下雨", "台风", "菜谱", "做饭", "食谱", "快递", "物流",
    "翻译", "语法", "代码", "编程", "python", "java", "报错", "bug", "函数",
    "彩票", "中奖", "卦", "风水", "星座", "运势", "打游戏", "攻略", "电影票",
    "挂号", "驾照", "违章", "房价多少", "学区房",
)

# 要求平台自身作前瞻判断：这类问题必须拒答，且不必浪费一次检索
ASKS_PLATFORM_FORECAST = (
    "你建议", "你觉得买", "你推荐", "该买", "该卖", "该不该", "要不要买", "要不要卖",
    "仓位怎么", "仓位如何", "能买吗", "可以买吗", "买入价", "卖点在哪",
    "帮我预测", "你给我预测", "你能预测", "明天涨还是跌", "下周走势",
)

# 语境还原信号：与点位/时间信号同时出现时走混合路径
CONTEXT_MARKERS = (
    "为什么", "为啥", "理由", "逻辑", "依据是", "根据什么", "怎么看待", "怎么看",
    "原话", "怎么说的", "说了什么", "观点", "态度", "上下文", "背景",
)

# 核验信号：问的是「说没说 / 准不准 / 到没到」
VERIFY_MARKERS = (
    "说过", "提过", "讲过", "预测过", "判断过", "喊过", "有没有", "是否",
    "准不准", "对不对", "兑现", "触及", "站上", "跌破", "到没到", "验证",
)


class Route(StrEnum):
    UNROUTED = "unrouted"
    STRUCTURED = "structured"
    RETRIEVAL = "retrieval"
    HYBRID = "hybrid"
    NONE = "none"


Adjudicator = Callable[[str], "str | None"]


@dataclass(frozen=True)
class Extracted:
    """路由阶段顺手抽出的结构化线索，交给后续角色复用。"""

    bv: tuple[str, ...] = ()
    levels: tuple[int, ...] = ()
    dates: tuple[str, ...] = ()


@dataclass(frozen=True)
class RouteDecision:
    route: Route
    reason: str
    deterministic: bool
    extracted: Extracted = Extracted()
    # 模型裁决失败或被跳过时置为真，调用方据此落降级事件
    degraded: bool = False
    # 路由阶段就要求模型裁决过（用于断言「带编号的问题不消耗裁决调用」）
    asked_model: bool = False
    # 命中的是哪一道门：事件日志与拒答分类都要靠它，而不是靠解析 reason 文本
    gate: str = ""

    @property
    def refuses(self) -> bool:
        return self.route is Route.NONE

    def as_payload(self) -> dict[str, object]:
        """写进事件日志的形态。"""
        return {
            "route": self.route.value,
            "reason": self.reason,
            "deterministic": self.deterministic,
            "degraded": self.degraded,
            "gate": self.gate,
            "bv": list(self.extracted.bv),
            "levels": list(self.extracted.levels),
            "dates": list(self.extracted.dates),
        }


def extract(question: str) -> Extracted:
    bv = tuple(dict.fromkeys(BV_URL_RE.findall(question) + BV_RE.findall(question)))
    levels = tuple(int(m) for m in POINT_RE.findall(question))
    dates = tuple(dict.fromkeys(DATE_RE.findall(question)))
    return Extracted(bv=bv, levels=levels, dates=dates)


def _contains(question: str, markers: tuple[str, ...]) -> tuple[str, ...]:
    lowered = question.lower()
    return tuple(m for m in markers if m in lowered)


def decide(question: str, *, adjudicate: Adjudicator | None = None) -> RouteDecision:
    """决定处理路径。

    ``adjudicate`` 是模型裁决的注入点：返回路径字符串，抛异常或返回无法识别的值
    都按「裁决失败」处理。做成参数而不是直接调用模型网关，是为了让这套优先级
    规则可测——路由逻辑不该依赖凭据才能验证。
    """
    text = question.strip()
    found = extract(text)

    if not text:
        return RouteDecision(Route.NONE, "问题为空", True, found, gate="empty")

    # 门 1：越界优先判。语料无关的问题不进检索，省一次开销也避免瞎召回
    off = _contains(text, OFF_DOMAIN)
    if off:
        return RouteDecision(
            Route.NONE, f"与观点语料无关：命中 {', '.join(off)}", True, found, gate="off_domain"
        )

    # 门 2：要平台自己作前瞻。这不是「他没说过」，而是「本平台不作答」
    forecast = _contains(text, ASKS_PLATFORM_FORECAST)
    if forecast:
        return RouteDecision(
            Route.NONE,
            f"要求平台自身给出前瞻判断：命中 {', '.join(forecast)}",
            True,
            found,
            gate="platform_forecast",
        )

    # 门 3：点名视频。这是最强的结构化信号，直接定路径且不问模型
    if found.bv:
        return RouteDecision(
            Route.STRUCTURED,
            f"问题点名视频编号 {', '.join(found.bv)}",
            True,
            found,
            gate="bv",
        )

    has_point = bool(found.levels)
    has_date = bool(found.dates)
    verify = _contains(text, VERIFY_MARKERS)
    context = _contains(text, CONTEXT_MARKERS)

    # 门 4：具体点位/日期 + 核验意图 → 结构化查询即可回答
    if (has_point or has_date) and verify:
        return RouteDecision(
            Route.STRUCTURED,
            "含具体点位或日期且问的是是否说过/是否兑现",
            True,
            found,
            gate="point_verify",
        )

    # 门 5：既要定位又要还原说法 → 混合
    if (has_point or has_date) and context:
        return RouteDecision(
            Route.HYBRID, "既要定位某次宣目又要还原当时说法", True, found, gate="point_context"
        )

    # 规则不足：交给模型裁决
    if adjudicate is None:
        return RouteDecision(
            Route.RETRIEVAL,
            "规则无法定性且未提供裁决入口，按检索处理",
            True,
            found,
            degraded=True,
            gate="no_adjudicator",
        )

    try:
        raw = adjudicate(text)
    except Exception as exc:  # 裁决失败是运维状态，不是用户错误：回退并留痕
        return RouteDecision(
            Route.RETRIEVAL, f"模型裁决失败（{type(exc).__name__}），回退检索路径", False, found,
            degraded=True, asked_model=True, gate="adjudicator_failed",
        )

    route = _coerce_route(raw)
    if route is None:
        return RouteDecision(
            Route.RETRIEVAL, f"模型返回无法识别的路径 {raw!r}，回退检索路径", False, found,
            degraded=True, asked_model=True, gate="adjudicator_unrecognized",
        )

    return RouteDecision(route, "模型裁决", False, found, asked_model=True, gate="model")


def _coerce_route(raw: object) -> Route | None:
    if isinstance(raw, Route):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        return Route(raw.strip().lower())
    except ValueError:
        return None


def refusal_for(
    decision: RouteDecision, question: str, *, scope: str = "李大霄观点语料"
) -> Refusal | None:
    """把拒答路由转成有依据的拒答。

    两类拒答的文案与后续动作不同：越界问题不该提示「换个说法再问」，
    未收录问题则应当。因此这里区分 out_of_scope 与 not_covered。
    """
    if not decision.refuses:
        return None
    if "前瞻" in decision.reason or "平台自身" in decision.reason:
        return out_of_scope(reason=decision.reason)
    return not_covered(scope=scope, query=question.strip() or "（空问题）")
