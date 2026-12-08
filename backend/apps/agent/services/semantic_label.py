"""宣目语义类型标注与代码侧交叉校验。

模型给出标签，代码负责两件事：

1. **可否决**：境外标的、行情描述、第三人称转述这三类有确定性文本信号，
   信号命中时以代码为准。按项目约定，内容边界不得只依赖提示词约束。
2. **决定计入**：只有「本人明确宣称」进入命中率与年度确认统计。
   未经确认的宣目一律不计，宁少勿错——多算一条会把一个描述句变成一次「预测失败」。

否决只朝一个方向生效：把疑似「本人宣称」降级，绝不把其他类升级为宣称。
"""

from dataclasses import dataclass
from enum import StrEnum

from apps.kb.services.levels import POINT_RE

# 境外/非 A 股标的。本项目的行情只有上证综指，这些点位无法用 IndexBar 验证，
# 因此必须排除在命中率之外——理由是「不可验证」，不是内容取舍。
_OVERSEAS_INDEX = (
    "纳斯达克", "纳指", "标普", "道琼斯", "道指", "恒生", "恒指", "港股",
    "日经", "德国", "dax", "富时", "斯托克", "欧洲", "kospi", "韩国",
    "台股", "加权指数", "印度", "sensex", "越南", "俄罗斯", "美股", "美债",
    "美元指数", "比特币", "原油", "黄金", "外盘", "隔夜",
)

# 境内标的：出现这些词时不按境外处理
_DOMESTIC_INDEX = (
    "上证", "沪指", "沪深", "深证", "创业板", "科创", "中证", "北证", "a股", "大盘",
)

# 完成体/已然：说明在描述已经发生的行情，而不是预测
_DESCRIPTIVE = (
    "站上了", "突破了", "冲破了", "收复了", "回到了", "跌破了", "失守了",
    "收在", "收于", "已经", "成功", "终于", "目前", "现在", "当前",
    "刚刚", "刚才", "昨天", "今天", "早上", "盘中", "截止", "截至",
)

# 前瞻标记：出现即否决「行情描述」降级——「会成功站上3300」是预测不是描述。
# 不放「看到」这类既可用于感知又可用于预期的词：留着它会让真实描述句被当成预测。
_FORWARD = (
    "会", "将", "预计", "预期", "有望", "应该", "可能", "估计", "判断",
    "预测", "目标", "要到", "能到", "冲上", "挑战", "考验",
    "接下来", "后市", "未来", "明年", "下半年", "上半年",
)

# 历史回顾：讲过去的事，不构成对未来的宣目
_HISTORICAL = (
    "当年", "那年", "几年前", "年前", "回顾", "历史上", "曾经", "过去",
    "记得", "想起", "2007", "2008", "2015", "2016", "2018", "2019",
    "2020", "2021", "2022", "2023", "2024",
)

# 第三人称转述：说的是别人的话
_THIRD_PARTY = (
    "有人说", "有人问", "网友", "投资者说", "大家都说", "据说", "媒体报道",
    "有人说我", "他们讲", "别人说", "外界",
)

# 第一人称宣目：模型标为「本人宣称」时要求同时出现，否则降级为未分类
_FIRST_PERSON = (
    "我认为", "我觉得", "我判断", "我预测", "我说", "我讲", "我告诉",
    "我坚持", "我依然", "我仍然", "我一直", "我的看法", "我的判断", "我们",
)


class SemanticLabel(StrEnum):
    """宣目的语义类型。只有 SELF_ASSERTION 计入统计。"""

    SELF_ASSERTION = "self_assertion"
    HISTORICAL_REVIEW = "historical_review"
    MARKET_DESCRIPTION = "market_description"
    THIRD_PARTY_RELAY = "third_party_relay"
    OVERSEAS_TARGET = "overseas_target"
    UNCLASSIFIED = "unclassified"

    @property
    def counted(self) -> bool:
        """是否进入命中率与年度确认统计。

        未分类不计入：一条没把握的宣目算进分母，会让命中率变成一个
        看起来精确、实际无法解释的数字。
        """
        return self is SemanticLabel.SELF_ASSERTION

    @property
    def display(self) -> str:
        return {
            "self_assertion": "本人明确宣称",
            "historical_review": "历史回顾",
            "market_description": "行情描述",
            "third_party_relay": "第三人称转述",
            "overseas_target": "境外标的",
            "unclassified": "未分类",
        }[self.value]


@dataclass(frozen=True)
class LabelVerdict:
    label: SemanticLabel
    reason: str
    signals: tuple[str, ...] = ()
    # 模型原本给的标签；与最终标签不同时说明代码行使了否决
    model_label: SemanticLabel | None = None

    @property
    def counted(self) -> bool:
        return self.label.counted

    @property
    def overridden(self) -> bool:
        return self.model_label is not None and self.model_label != self.label


def _hits(text: str, markers: tuple[str, ...]) -> tuple[str, ...]:
    lowered = text.lower()
    return tuple(m for m in markers if m in lowered)


def detect_overseas(text: str) -> tuple[str, ...]:
    """境外/非 A 股标的信号。同时提到境内指数时不算——「美股涨了，A股会跟」讲的是 A 股。"""
    overseas = _hits(text, _OVERSEAS_INDEX)
    if not overseas:
        return ()
    if _hits(text, _DOMESTIC_INDEX):
        return ()
    return overseas


def detect_market_description(text: str) -> tuple[str, ...]:
    """已然/完成体信号；被前瞻标记否决。"""
    if _hits(text, _FORWARD):
        return ()
    return _hits(text, _DESCRIPTIVE)


def coerce(value: str | SemanticLabel | None) -> SemanticLabel | None:
    """把模型给的字符串收敛成已知标签，未知值一律当未分类处理。

    模型可能编造标签名；此时不能抛错中断（解析永不崩溃），也不能默认成
    「本人宣称」（那会把噪声算进命中率）。
    """
    if value is None:
        return None
    try:
        return SemanticLabel(value)
    except ValueError:
        return None


def classify(
    text: str,
    *,
    model_label: str | SemanticLabel | None = None,
) -> LabelVerdict:
    """给出最终标签。

    优先级：境外标的 > 第三人称转述 > 历史回顾 > 行情描述 > 模型标签 > 未分类。
    前三类是「不可验证」或「不是他说的」，比「描述 vs 预测」的语义判断更硬，
    所以先判。「本人宣称」只能由模型提出，且必须有第一人称信号支撑。
    """
    given = coerce(model_label)

    overseas = detect_overseas(text)
    if overseas:
        return LabelVerdict(
            SemanticLabel.OVERSEAS_TARGET,
            "点名境外或非 A 股标的，本项目行情只有上证综指，无法验证",
            overseas,
            given,
        )

    third = _hits(text, _THIRD_PARTY)
    if third:
        return LabelVerdict(
            SemanticLabel.THIRD_PARTY_RELAY, "在转述他人说法，不是本人宣目", third, given
        )

    historical = _hits(text, _HISTORICAL)
    if historical:
        return LabelVerdict(
            SemanticLabel.HISTORICAL_REVIEW, "在回顾过去，不构成对未来的宣目", historical, given
        )

    descriptive = detect_market_description(text)
    if descriptive:
        return LabelVerdict(
            SemanticLabel.MARKET_DESCRIPTION,
            "完成体表述且无前瞻标记，是在描述已发生的行情",
            descriptive,
            given,
        )

    if given is SemanticLabel.SELF_ASSERTION:
        first = _hits(text, _FIRST_PERSON)
        if first:
            return LabelVerdict(
                SemanticLabel.SELF_ASSERTION,
                "模型判定为本人宣称且有第一人称",
                first,
                given,
            )
        return LabelVerdict(
            SemanticLabel.UNCLASSIFIED, "模型判为本人宣称，但缺第一人称信号，不予采信", (), given
        )

    if given is SemanticLabel.UNCLASSIFIED or given is None:
        return LabelVerdict(SemanticLabel.UNCLASSIFIED, "模型未给出可识别的标签", (), given)

    return LabelVerdict(given, "采用模型标签", (), given)


# ------------------------------------------------------------------ 统计口径


@dataclass(frozen=True)
class RateResult:
    """命中率。``rate`` 为 None 表示无数据，与 0% 是两种不同事实。"""

    hits: int
    verified: int
    unverified: int
    excluded: int
    rate: float | None

    @property
    def has_data(self) -> bool:
        return self.rate is not None

    @property
    def display(self) -> str:
        # 0/0 呈现为「无数据」，而不是 0%——后者会被读成「一次都没说中」
        return "无数据" if self.rate is None else f"{self.rate * 100:.1f}%"


def hit_rate(
    *,
    hits: int = 0,
    verified: int = 0,
    unverified: int = 0,
    excluded: int = 0,
) -> RateResult:
    """verified 为 0 时 rate 必须是 None。

    这是全项目一致的约定：无法计价用 None（见 llm.Usage.cost_micros），
    未成熟用 None（见 levels.TouchResult.touched），无数据同样用 None。
    """
    if verified <= 0:
        return RateResult(0, 0, unverified, excluded, None)
    return RateResult(hits, verified, unverified, excluded, hits / verified)


def split_by_label(
    verdicts: list[LabelVerdict],
) -> dict[SemanticLabel, int]:
    counts = {label: 0 for label in SemanticLabel}
    for verdict in verdicts:
        counts[verdict.label] += 1
    return counts


def countable(verdicts: list[LabelVerdict]) -> int:
    """进入命中率分母的宣目数。"""
    return sum(1 for v in verdicts if v.counted)


def extract_levels(text: str) -> tuple[int, ...]:
    """抽出文本里的点位数字，供调用方与行情比对。

    复用 levels.POINT_RE：点位形态只有一处定义，否则两处一旦漂移，
    标注侧认作的点位与验证侧查的点位就不是同一个数。
    """
    return tuple(int(m) for m in POINT_RE.findall(text))
