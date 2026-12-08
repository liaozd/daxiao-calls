"""拒答语义（specs/answer-grounding「拒答可解释分类」）。

拒答是一等输出，不是失败兜底：每一类都对应一条确定的判定来源，
并给出可核对的依据，MUST NOT 返回空答案或含糊致歉。
"""

from dataclasses import dataclass
from enum import StrEnum


class RefusalKind(StrEnum):
    NOT_COVERED = "not_covered"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    CITATIONS_DROPPED = "citations_dropped"
    OUT_OF_SCOPE = "out_of_scope"


_TEMPLATES = {
    RefusalKind.NOT_COVERED: "语料未收录：{detail}",
    RefusalKind.INSUFFICIENT_EVIDENCE: "证据不足，未能确认：{detail}",
    RefusalKind.CITATIONS_DROPPED: "引用未通过逐字校验，已全部剔除：{detail}",
    RefusalKind.OUT_OF_SCOPE: "超出平台定位，不予作答：{detail}",
}


@dataclass(frozen=True)
class Refusal:
    kind: RefusalKind
    detail: str
    # 依据：检索范围、已获证据、被剔除原因等，供用户自行核对
    evidence: dict

    @property
    def message(self) -> str:
        return _TEMPLATES[self.kind].format(detail=self.detail)

    def as_payload(self) -> dict:
        return {"kind": self.kind.value, "detail": self.detail, "evidence": self.evidence}


def not_covered(*, scope: str, query: str) -> Refusal:
    return Refusal(
        kind=RefusalKind.NOT_COVERED,
        detail=f"在 {scope} 中没有找到与「{query}」相关的记录。",
        evidence={"scope": scope, "query": query},
    )


def insufficient_evidence(*, got: str, missing: str) -> Refusal:
    return Refusal(
        kind=RefusalKind.INSUFFICIENT_EVIDENCE,
        detail=f"已检索到 {got}，但缺少 {missing}，不足以支撑确定结论。",
        evidence={"obtained": got, "missing": missing},
    )


def citations_dropped(*, reasons: list[str]) -> Refusal:
    return Refusal(
        kind=RefusalKind.CITATIONS_DROPPED,
        detail="本次结论的引用全部未通过逐字校验，因此不发布该结论。",
        evidence={"dropped_reasons": reasons},
    )


def out_of_scope(*, reason: str) -> Refusal:
    return Refusal(
        kind=RefusalKind.OUT_OF_SCOPE,
        detail=reason,
        evidence={"matched_rules": reason},
    )
