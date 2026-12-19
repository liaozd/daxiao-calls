"""金标抽样（task 3.8，specs/gold-evaluation「金标标注集」）。

与 scripts/gold-sample.ts 逐行对应：高频月 / 低频月 / 长转录 / 访谈型分层抽样，
 evenly spaced 取样，轮询补齐到目标数。重跑不覆盖已编辑的标注模板。
"""

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .types import VideoRecord

__all__ = ["GoldVideo", "has_annotated_gold", "select_gold_videos", "write_gold_set"]

_INTERVIEW_RE = re.compile(r"采访|对话|访谈|直播|连麦|问答")


@dataclass
class GoldVideo:
    bv: str
    date: str
    title: str
    month: str
    text_length: int
    strata: list[str] = field(default_factory=list)


def _spaced(items: list, n: int) -> list:
    """日期有序列表中等距取 n 个。"""
    if len(items) <= n:
        return list(items)
    out = []
    step = len(items) / n
    for i in range(n):
        out.append(items[math_floor(i * step)])
    return out


def math_floor(value: float) -> int:
    import math

    return math.floor(value)


def select_gold_videos(videos: list[VideoRecord], target: int = 40) -> list[GoldVideo]:
    by_month: dict[str, list[VideoRecord]] = {}
    for video in videos:
        by_month.setdefault(video.date[:7], []).append(video)
    months = sorted(by_month.items(), key=lambda kv: (-len(kv[1]), kv[0]))

    picked: dict[str, GoldVideo] = {}

    def add(video: VideoRecord, stratum: str) -> None:
        existing = picked.get(video.bv)
        if existing is not None:
            if stratum not in existing.strata:
                existing.strata.append(stratum)
            return
        picked[video.bv] = GoldVideo(
            bv=video.bv,
            date=video.date,
            title=video.title,
            month=video.date[:7],
            text_length=len(video.text),
            strata=[stratum],
        )

    half = len(months) // 2
    high_n = min(3, max(1, half))
    low_n = min(3, len(months) - high_n)
    high_months = months[:high_n]
    low_months = months[len(months) - low_n :]
    for month, group in high_months:
        for video in _spaced(group, 8):
            add(video, f"高频月 {month}")
    for month, group in low_months:
        if any(name == month for name, _ in high_months):
            continue
        for video in _spaced(group, 4):
            add(video, f"低频月 {month}")
    for video in sorted(videos, key=lambda v: -len(v.text))[:10]:
        add(video, "长转录")
    interviews = [v for v in videos if _INTERVIEW_RE.search(v.title)]
    for video in _spaced(interviews, 8):
        add(video, "访谈型")

    round_i = 0
    while len(picked) < target:
        grew = False
        for _month, group in months:
            candidate = group[round_i % len(group)]
            if candidate.bv not in picked:
                add(candidate, "轮询补齐")
                grew = True
                if len(picked) >= target:
                    break
        round_i += 1
        if not grew and round_i > 200:
            break

    return sorted(picked.values(), key=lambda g: g.date)


def write_gold_set(
    gold_dir: Path, videos: list[GoldVideo], source_videos: list[VideoRecord]
) -> None:
    """生成标注模板与转录纯文本；已存在的模板不覆盖（标注者的产出不可回退）。"""
    gold_dir = Path(gold_dir)
    (gold_dir / "templates").mkdir(parents=True, exist_ok=True)
    (gold_dir / "transcripts").mkdir(parents=True, exist_ok=True)
    index = {"generatedAt": _now_iso(), "target": 40, "videos": [asdict(g) for g in videos]}
    (gold_dir / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    by_bv = {v.bv: v for v in source_videos}
    for gold in videos:
        template_path = gold_dir / "templates" / f"{gold.bv}.json"
        if not template_path.exists():
            template_path.write_text(
                json.dumps(
                    {
                        "bv": gold.bv,
                        "date": gold.date,
                        "title": gold.title,
                        "annotated": False,
                        "claims": [],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        source = by_bv.get(gold.bv)
        if source:
            (gold_dir / "transcripts" / f"{gold.bv}.txt").write_text(source.text, encoding="utf-8")


def has_annotated_gold(gold_dir: Path) -> bool:
    templates = Path(gold_dir) / "templates"
    if not templates.is_dir():
        return False
    for path in templates.glob("*.json"):
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("annotated") is True:
                return True
        except ValueError:
            continue
    return False


def _now_iso() -> str:
    from django.utils import timezone

    return timezone.now().isoformat()
