"""规范键与观点关系回填（task 2.5，specs/claim-extraction「回顾与改口字段」）。

与 scripts/claim-key.ts 逐行对应。``canonical_claim_key`` 由代码从标的、点位、
方向生成，模型手写的键一律不予采信；改口描述里的年份/点位线索解析回历史上
最近的一条同键观点。
"""

import re

from .types import Call

__all__ = [
    "backfill_claim_relations",
    "canonical_key",
    "resolve_supersedes",
]

_YEAR_RE = re.compile(r"(19|20)\d{2}")
_LEVEL_RE = re.compile(r"(\d{3,5})\s*点")


def canonical_key(*, subject: str, index_level: int | float | None, direction: str) -> str | None:
    if not subject or subject == "未知" or subject == "其他":
        return None
    if not direction or direction == "中性":
        return None
    level = "-" if index_level is None else str(int(index_level))
    return f"{subject}|{level}|{direction}"


def resolve_supersedes(hint: str, all_calls: list[Call], current: Call) -> str | None:
    """把改口描述（含年份/点位线索）解析为历史上最接近一条观点的键。"""
    year = _YEAR_RE.search(hint)
    level = _LEVEL_RE.search(hint)
    if not year:
        return None
    year_text = year.group(0)
    level_value = int(level.group(1)) if level else None
    best: Call | None = None
    for call in all_calls:
        if call is current or not call.canonical_claim_key:
            continue
        if call.date >= current.date or not call.date.startswith(year_text):
            continue
        if level_value is not None and call.index_level is None:
            continue
        if level_value is not None and call.index_level != level_value:
            continue
        if best is None or call.date > best.date:
            best = call
    return best.canonical_claim_key if best else None


def backfill_claim_relations(calls: list[Call]) -> None:
    """按日期排序回填 repetitionOf（同键最早日期）与 supersedes。就地修改。"""
    ordered = sorted(calls, key=lambda c: c.date)
    first_date: dict[str, str] = {}
    for call in ordered:
        if call.canonical_claim_key and call.canonical_claim_key not in first_date:
            first_date[call.canonical_claim_key] = call.date
    for call in ordered:
        key = call.canonical_claim_key
        first = first_date.get(key) if key else None
        call.repetition_of = first if first and first != call.date else None
        call.supersedes = (
            resolve_supersedes(call.supersedes_hint, ordered, call)
            if call.supersedes_hint
            else None
        )
