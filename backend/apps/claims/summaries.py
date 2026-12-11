"""年度 LLM 摘要与时效保护（task 3.7，specs/insight-presentation「年度摘要时效保护」）。

摘要在生成时记录它所依据的统计事实指纹（design D7）：页面只在指纹与当前事实
一致时展示 LLM 摘要，否则回退为确定性摘要 —— 行情更新使更多样本成熟后，
过期的「数字叙述」不再冒充事实。Prompt 逐字迁自 scripts/insight-summary.ts。
"""

import hashlib
import json
from collections.abc import Callable

from apps.agent.services import llm

from .insights import YearInsight
from .models import YearReport

__all__ = [
    "SUMMARY_PROMPT",
    "facts_fingerprint",
    "generate_llm_summary",
    "refresh_year_reports",
    "year_facts",
]

# 与 scripts/insight-summary.ts 的 SUMMARY_PROMPT 逐字一致
SUMMARY_PROMPT = """你是中文财经内容编辑。根据给定的年度统计事实写一段 120~220 字的复盘摘要。
只能使用输入中的数字、案例和主题，不得补充事实，不得给出投资建议，不得使用“神预测”“打脸”等标签。
每个关键判断必须引用至少一个代表案例，引用格式为 [case:案例ID]。如果没有足够样本，必须明确说明数据不足。只输出摘要正文。"""  # noqa: E501


def year_facts(year: YearInsight) -> dict:
    """摘要允许引用的全部事实：窗口、方向、主题与代表案例（含 ID）。"""
    data = year.to_ts()
    data.pop("summary", None)
    data.pop("year", None)
    return data


def facts_fingerprint(year: YearInsight) -> str:
    payload = json.dumps(year_facts(year), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def generate_llm_summary(
    year: YearInsight,
    *,
    chat: Callable | None = None,
) -> str | None:
    """生成年度摘要；无案例可引、输出为空、引用越界或调用失败都回退 None。"""
    chat = chat or llm.chat
    if year.semantic_count == 0:
        return None
    allowed_ids = {case.id for case in year.cases}
    facts = year_facts(year)
    try:
        result = chat(
            [
                {"role": "system", "content": SUMMARY_PROMPT},
                {"role": "user", "content": json.dumps(facts, ensure_ascii=False)},
            ]
        )
        text = (result.text or "").strip()
    except Exception:
        return None
    if not text:
        return None
    citation_count = 0
    import re

    for match in re.finditer(r"\[case:([^\]]+)\]", text):
        if match.group(1) not in allowed_ids:
            return None
        citation_count += 1
    if citation_count == 0:
        return None
    return text


def refresh_year_reports(
    years: list[YearInsight],
    *,
    chat: Callable | None = None,
) -> dict:
    """刷新年度摘要与事实指纹；LLM 可用时为指纹漂移的年度重新生成摘要。

    返回 {refreshed: 摘要重新生成的年度, stale: 指纹变化但未重新生成的年度,
    unchanged: 事实未变的年度}。没有 LLM 摘要的年度照常记录指纹 —— 摘要与
    事实的一致性由页面侧比对，不靠运气。
    """
    result = {"refreshed": [], "stale": [], "unchanged": []}
    for year in years:
        fingerprint = facts_fingerprint(year)
        report, _created = YearReport.objects.get_or_create(year=int(year.year))
        unchanged = report.summary_fingerprint == fingerprint
        if unchanged:
            result["unchanged"].append(year.year)
            continue
        summary = generate_llm_summary(year, chat=chat) if chat is not None else None
        report.summary = summary or ""
        report.summary_fingerprint = fingerprint
        report.generated_at = _now()
        report.save(update_fields=["summary", "summary_fingerprint", "generated_at"])
        result["refreshed" if summary else "stale"].append(year.year)
    return result


def _now():
    from django.utils import timezone

    return timezone.now()
