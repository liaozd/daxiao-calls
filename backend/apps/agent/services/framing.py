"""断言成帧（specs/evidence-judgment「断言成帧」）。

成帧把一句说法结构化为可核对的断言：逐字原话与出处、宣称日期（及其来源）、
点位或方向。两条来路：

* **规则成帧**（零模型调用）：问题里含区间内点位时，从取证命中里找含该点位
  读法的句子行作原话，经逐字校验规整；日期按「提问 > 视频发布日期」取。
* **模型成帧**：取证角色的契约输出带可选的 ``claims``，缺省即无断言，不构成
  契约违规。模型给出的日期若在原文里找不到依据，标为「模型推定」。

方向断言一律由模型成帧：方向词落不到具体句子，规则成帧给不出有意义的原话出处。
无法确定的字段记为未知并说明来由，MUST NOT 以猜测值填充。
"""

import re
from dataclasses import dataclass

from apps.agent.services import grounding
from apps.agent.services.router import DATE_RE, extract
from apps.kb.services.levels import is_valid_point_level
from apps.kb.services.retrieval import level_variants

# 「3350」这类点位的相邻字符：出现即说明它是更长数字的一部分，不算独立点位
_NUMERIC_NEIGHBOURS = set("0123456789零一二三四五六七八九十百千万")

DATE_SOURCE_DISPLAY = {
    "question": "提问中的日期",
    "model": "模型定位的原文日期",
    "model_inferred": "模型推定（原文未见）",
    "video_published": "视频发布日期",
    "unknown": "未知",
}


@dataclass(frozen=True)
class ClaimFrame:
    """一条待核对的断言。``quote`` 已按源文本规整为逐字片段。"""

    quote: str
    ref: str
    bv: str
    date: str | None       # YYYY-MM-DD；None 表示日期未知
    date_source: str
    date_note: str
    level: int | None
    direction: str | None  # up / down
    framed_by: str         # rule / model

    def as_payload(self) -> dict:
        return {
            "quote": self.quote,
            "ref": self.ref,
            "bv": self.bv,
            "date": self.date,
            "date_source": self.date_source,
            "date_note": self.date_note,
            "level": self.level,
            "direction": self.direction,
            "framed_by": self.framed_by,
        }


def normalize_date(raw: str) -> tuple[str | None, str]:
    """把日期写法归一成 YYYY-MM-DD；返回 (日期, 说明)。

    只有年份不用于成帧（specs 口径）：以年为单位核对方向没有意义。
    """
    text = (raw or "").strip()
    match = re.fullmatch(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?", text)
    if match:
        try:
            from datetime import date

            return date(int(match[1]), int(match[2]), int(match[3])).isoformat(), ""
        except ValueError:
            return None, f"无法解析的日期 {text}"
    match = re.fullmatch(r"(\d{4})[-/年](\d{1,2})月?", text)
    if match:
        try:
            from datetime import date

            return (
                date(int(match[1]), int(match[2]), 1).isoformat(),
                f"日期精确到月（{text}），取当月首日",
            )
        except ValueError:
            return None, f"无法解析的日期 {text}"
    return None, ""


def question_dates(question: str) -> list[tuple[str, str]]:
    """提问里的日期，按出现顺序归一；解析不了的跳过。"""
    out: list[tuple[str, str]] = []
    for raw in dict.fromkeys(DATE_RE.findall(question or "")):
        iso, note = normalize_date(raw)
        if iso:
            out.append((iso, note))
    return out


def point_range() -> tuple[int, int]:
    """点位合理区间，与检索侧同一份配置。"""
    from django.conf import settings

    cfg = getattr(settings, "RETRIEVAL", {}) or {}
    return int(cfg.get("point_level_min", 1000)), int(cfg.get("point_level_max", 99999))


def rule_candidates(question: str) -> bool:
    """条件边的廉价预判：问题里有没有区间内点位。

    只看问题本身，不读命中内容 —— 条件边要便宜；成帧的真正判定在核对节点里做。
    """
    found = extract(question or "")
    min_level, max_level = point_range()
    return any(
        is_valid_point_level(level, min_level=min_level, max_level=max_level)
        for level in found.levels
    )


def _date_for(question: str, hit: dict) -> tuple[str | None, str, str]:
    """规则成帧的日期：提问 > 视频发布日期。都没有即未知，不猜。"""
    dates = question_dates(question)
    if dates:
        return dates[0][0], "question", dates[0][1]
    published = hit.get("published_at")
    if published:
        return str(published)[:10], "video_published", ""
    return None, "unknown", "提问与视频信息都没有可解析的日期"


# 点位前后各取一段：够读出说法的语境，又不把状态按原文长度撑起来。
# 转录按句换行只是常态，不能假设每个块都天然分行
QUOTE_CONTEXT_CHARS = 60


def _find_level(text: str, levels: list[int]) -> tuple[int, int] | None:
    """文本中第一个独立出现的点位写法；返回 (位置, 写法长度) 或 None。

    不看边界的话，「三千三百」会把「三千三百五十点」也算作命中，等于把
    3350 当成 3300 成帧 —— 与检索侧的精确匹配同一纪律。
    """
    best: tuple[int, int] | None = None
    for level in levels:
        for form in level_variants(level):
            start = 0
            while (index := text.find(form, start)) != -1:
                before = text[index - 1] if index > 0 else ""
                after = text[index + len(form) :][:1]
                if before not in _NUMERIC_NEIGHBOURS and after not in _NUMERIC_NEIGHBOURS:
                    if best is None or index < best[0]:
                        best = (index, len(form))
                    break
                start = index + 1
    return best


def rule_frames(
    question: str, hits: list[dict], *, resolve
) -> list[ClaimFrame]:
    """从取证命中里规则成帧：原话取点位提及处前后的窗口，经逐字校验规整。"""
    found = extract(question or "")
    min_level, max_level = point_range()
    levels = [
        level
        for level in found.levels
        if is_valid_point_level(level, min_level=min_level, max_level=max_level)
    ]
    if not levels:
        return []

    frames: list[ClaimFrame] = []
    for hit in hits or []:
        chunk_id = hit.get("chunk_id")
        text = resolve({"ref": f"chunk:{chunk_id}"}) or "" if chunk_id else ""
        if not text:
            continue
        position = _find_level(text, levels)
        if position is None:
            continue
        offset, length = position
        start = max(0, offset - QUOTE_CONTEXT_CHARS)
        end = min(len(text), offset + length + QUOTE_CONTEXT_CHARS)
        quote = text[start:end].strip()
        if not quote:
            continue
        citation = grounding.Citation(quote=quote, locator={"ref": f"chunk:{chunk_id}"})
        grounding.verify_citation(citation, resolve)
        if citation.verdict is None or not citation.verdict.accepted:
            # 引不回源文本的片段不成断言：宁缺毋错
            continue
        level = _find_level(quote, levels)
        date_value, date_source, date_note = _date_for(question, hit)
        frames.append(
            ClaimFrame(
                quote=citation.quote,
                ref=f"chunk:{chunk_id}",
                bv=str(hit.get("external_id") or ""),
                date=date_value,
                date_source=date_source,
                date_note=date_note,
                level=None if level is None else levels[0],
                direction=None,
                framed_by="rule",
            )
        )
    return frames


def _model_date_source(
    raw_date: str, quote: str, chunk_text: str
) -> tuple[str | None, str, str]:
    """模型给的日期：原文可见才算依据，否则标为推定。"""
    if not raw_date:
        return None, "unknown", ""
    iso, note = normalize_date(raw_date)
    if iso is None:
        return None, "unknown", f"模型给出的日期无法解析（{raw_date}）"
    if iso in quote or iso in chunk_text:
        return iso, "model", note
    # 原文可能写成中文读法：把常见写法都试一遍再下结论
    year, month, day = iso[:4], iso[5:7], iso[8:10]
    forms = (
        f"{year}年{int(month)}月{int(day)}日",
        f"{year}年{int(month)}月",
        f"{int(month)}月{int(day)}日",
    )
    if any(form in quote or form in chunk_text for form in forms):
        return iso, "model", note
    return iso, "model_inferred", "模型给出的日期未在原文中找到" + (f"；{note}" if note else "")


def model_frames(claims: list[dict], *, resolve) -> list[ClaimFrame]:
    """把取证角色的 claims 契约产物转成断言；原话经逐字校验规整。"""
    frames: list[ClaimFrame] = []
    for claim in claims or []:
        quote = str(claim.get("quote") or "").strip()
        if not quote:
            continue
        ref = str(claim.get("ref") or "")
        chunk_text = resolve({"ref": ref}) or "" if ref else ""
        citation = grounding.Citation(quote=quote, locator={"ref": ref} if ref else {})
        grounding.verify_citation(citation, resolve)
        # 引不回源文本的断言保留原话但出处照原样记录：核对照常进行，
        # 卡片上「无法回读」会把这件事亮出来，而不是静默丢弃
        final_quote = citation.quote if citation.verdict and citation.verdict.accepted else quote
        date_value, date_source, date_note = _model_date_source(
            str(claim.get("date") or ""), final_quote, chunk_text
        )
        level = claim.get("level")
        direction = claim.get("direction")
        frames.append(
            ClaimFrame(
                quote=final_quote,
                ref=ref,
                bv="",
                date=date_value,
                date_source=date_source,
                date_note=date_note,
                level=level if isinstance(level, int) and not isinstance(level, bool) else None,
                direction=direction if direction in ("up", "down") else None,
                framed_by="model",
            )
        )
    return frames


def merge(
    question: str,
    hits: list[dict],
    claims: list[dict],
    *,
    resolve,
) -> list[ClaimFrame]:
    """两种来路合并、去重，并把提问日期按优先级覆写到全部断言上。"""
    frames = rule_frames(question, hits, resolve=resolve) + model_frames(
        claims, resolve=resolve
    )
    dates = question_dates(question)
    override = dates[0] if dates else None
    seen: set[tuple] = set()
    out: list[ClaimFrame] = []
    for frame in frames:
        if override:
            note = override[1] if frame.date_source == "question" else (
                f"提问日期优先于{DATE_SOURCE_DISPLAY.get(frame.date_source, '原日期')}"
                + (f"；{frame.date_note}" if frame.date_note else "")
            )
            frame = ClaimFrame(
                quote=frame.quote, ref=frame.ref, bv=frame.bv,
                date=override[0], date_source="question", date_note=note,
                level=frame.level, direction=frame.direction, framed_by=frame.framed_by,
            )
        key = (frame.quote, frame.level, frame.direction, frame.date)
        if key in seen:
            continue
        seen.add(key)
        out.append(frame)
    return out
