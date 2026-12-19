"""名场面聚合（task 2.10，specs/site-extras「名场面回顾」）。

与 scripts/famous-terms.ts 逐行对应：按词典对引语 + 视频标题做原文 tagging，
零命中词条不返回。
"""

from dataclasses import dataclass, field

from .constants import FAMOUS_TERMS
from .types import Call

__all__ = [
    "FamousTermExample",
    "FamousTermStat",
    "aggregate_famous_terms",
    "term_hits",
]


@dataclass(frozen=True)
class FamousTermExample:
    date: str
    quote: str
    bv: str
    video_title: str


@dataclass
class FamousTermStat:
    term: str
    count: int = 0
    first_date: str = ""
    last_date: str = ""
    examples: list[FamousTermExample] = field(default_factory=list)


def term_hits(call: Call) -> list[str]:
    haystack = f"{call.quote}{call.video_title or ''}"
    return [term for term in FAMOUS_TERMS if term in haystack]


def famous_stat_to_ts(stat: FamousTermStat) -> dict:
    """TS FamousTermStat 形态（对齐夹具与页面载荷共用）。"""
    return {
        "term": stat.term,
        "count": stat.count,
        "firstDate": stat.first_date,
        "lastDate": stat.last_date,
        "examples": [
            {"date": ex.date, "quote": ex.quote, "bv": ex.bv, "videoTitle": ex.video_title}
            for ex in stat.examples
        ],
    }


def aggregate_famous_terms(calls: list[Call], max_examples: int = 2) -> list[FamousTermStat]:
    """按词条聚合原文 tagging 结果，按提及次数降序（并列按码点）。零命中不返回。"""
    stats: dict[str, FamousTermStat] = {}
    for call in sorted(calls, key=lambda c: c.date):
        for term in term_hits(call):
            stat = stats.get(term)
            if stat is None:
                stat = FamousTermStat(term=term, count=0, first_date=call.date, last_date=call.date)
                stats[term] = stat
            stat.count += 1
            stat.last_date = call.date
            if len(stat.examples) < max_examples:
                stat.examples.append(
                    FamousTermExample(
                        date=call.date,
                        quote=call.quote,
                        bv=call.bv,
                        video_title=call.video_title or "未命名视频",
                    )
                )
    return sorted(stats.values(), key=lambda s: (-s.count, s.term))
