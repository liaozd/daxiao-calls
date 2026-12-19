"""裁定措辞网关（specs/evidence-judgment「裁定措辞一致」）。

粗粒度对齐：按整次运行对齐，不把某句话对应到某条断言。答案正文出现某极性的
裁定词，而本次运行没有任何一条计算裁定支持该极性，即判不一致。误报的代价只是
一次修订或一条标注；核对结论卡始终由计算结果渲染，正文的偏差抢不过它。

判定完全由规则驱动，可以用固定样例稳定断言。词表是封闭的：网关只拦它认识的
裁定词，词表外措辞不误报 —— 漏判由评测的一致率跟踪，不靠扩大词表硬凑。
引用原文不参与判定：调用方只传答案散文，逐字引用另行存放（润色散文同样适用，
由分身复核网关在调用时传入）。
"""

from dataclasses import dataclass, field

# 与说法一致的极性
FULFILLED_WORDS = (
    "说对了", "说准了", "兑现了", "应验了", "命中了", "言中了",
    "是对的", "判断正确", "预测正确", "判断准确",
)
# 与说法不一致的极性
UNFULFILLED_WORDS = (
    "说错了", "说反了", "落空了", "打脸", "没兑现",
    "判断失误", "预测失误", "错了",
)
# 中性短语先掩蔽再匹配：「尚未兑现」说的是未到期的事，不是「未兑现」的极性主张，
# 直接子串匹配会把这类表述误判成与尚未到期裁定相左
NEUTRAL_PHRASES = ("尚未到期", "尚未兑现", "还没到期", "为时尚早", "尚未能确认")

_POLARITIES = {
    "fulfilled": FULFILLED_WORDS,
    "unfulfilled": UNFULFILLED_WORDS,
}


@dataclass(frozen=True)
class WordingFinding:
    polarity: str  # 答案主张的极性：fulfilled / unfulfilled
    word: str
    position: int


@dataclass
class WordingResult:
    findings: list[WordingFinding] = field(default_factory=list)

    @property
    def consistent(self) -> bool:
        return not self.findings

    def as_payload(self) -> dict:
        return {
            "consistent": self.consistent,
            "findings": [
                {"polarity": f.polarity, "word": f.word, "position": f.position}
                for f in self.findings
            ],
        }


def supported_polarities(verdicts: list[dict]) -> set[str]:
    """计算裁定支持的极性。

    「尚未到期」与「无法验证」不支持任何极性 —— 它们既不是兑现也不是落空。
    """
    supported: set[str] = set()
    for verdict in verdicts or []:
        value = str(verdict.get("verdict") or "")
        if value in ("fulfilled", "unfulfilled"):
            supported.add(value)
    return supported


def check(answer: str, verdicts: list[dict]) -> WordingResult:
    """答案正文的裁定词与计算裁定的极性对齐检查。"""
    if not answer:
        return WordingResult()
    supported = supported_polarities(verdicts)

    # 中性短语按原长度掩蔽：位置映射保持不变，报告的位置仍是原文位置
    text = answer
    for phrase in NEUTRAL_PHRASES:
        text = text.replace(phrase, "\0" * len(phrase))

    findings: list[WordingFinding] = []
    for polarity, words in _POLARITIES.items():
        if polarity in supported:
            continue
        for word in words:
            index = text.find(word)
            if index >= 0:
                findings.append(WordingFinding(polarity, word, index))
    return WordingResult(findings)
