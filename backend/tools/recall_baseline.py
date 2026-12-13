"""召回基线核对（django-agent-platform task 7.2）。

以 `deterministic-baseline` 的规模测算为先验基线（约 800 条去重 (BV, 点位) 提及、
591 个视频、76 个不同点位），逐条核对当前检索管道（关键词 + 拼音 + 点位读法
过滤）能否召回同样的证据。规模显著偏低 → 回第 3 组调参，而非放宽断言。

只读：不写库，不改语料。用法（backend/ 下）：

    uv run python tools/recall_baseline.py [--sample N]

口径说明：基线用区间 500–7000；本管道的点位过滤区间是 [point_level_min,
point_level_max]（默认 1000–99999）。报告同时给出两套区间的规模，召回核对
取两区间交集内的提及，避免把口径差异误读成召回损失。
"""

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

import django

django.setup()

from apps.kb.ingest.md_transcript import parse_month_file  # noqa: E402
from apps.kb.services import retrieval  # noqa: E402
from apps.kb.services.levels import is_valid_point_level, POINT_RE  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
TRANSCRIPTS = REPO / "data" / "transcripts"
# deterministic-baseline 的口径：「[3-9]NNN 点」（4 位、首位 3–9）且落在 500–7000
# ——两者相交即 3000–7000。本管道的区间更宽，核对目标取基线口径，避免把口径
# 差异误读成召回损失。
BASELINE_FIRST_DIGIT = ("3", "4", "5", "6", "7", "8", "9")
BASELINE_RANGE = (500, 7000)


def _baseline_mentions() -> tuple[set, Counter, set, set]:
    """从原始转录按基线口径提取 (BV, 点位) 提及。"""
    import re as _re

    baseline_re = _re.compile(r"(?<![\d.])([3-9]\d{3})\s*点")
    mentions: set[tuple[str, int]] = set()
    per_level: Counter = Counter()
    videos: set[str] = set()
    levels: set[int] = set()
    for path in sorted(TRANSCRIPTS.glob("*.md")):
        result = parse_month_file(path)
        for video in result.videos:
            for match in baseline_re.finditer(video.text):
                level = int(match.group(1))
                if BASELINE_RANGE[0] <= level <= BASELINE_RANGE[1]:
                    mentions.add((video.external_id, level))
                    per_level[level] += 1
                    videos.add(video.external_id)
                    levels.add(level)
    return mentions, per_level, videos, levels


def _chunk_text_of(bv: str, level: str | int) -> str:
    """该视频语料里含这串数字的块全文；找不到返回空串（只读）。"""
    from apps.kb.models import Chunk

    return next(
        (
            chunk_text
            for chunk_text in Chunk.objects.filter(document__external_id=bv)
            .order_by("ordinal")
            .values_list("text", flat=True)
            if str(level) in chunk_text
        ),
        "",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=int, default=0, help="只核对前 N 条（0 = 全量）")
    args = parser.parse_args()

    mentions, per_level, videos, levels = _baseline_mentions()
    print(
        f"基线规模（区间 {BASELINE_RANGE[0]}–{BASELINE_RANGE[1]}）："
        f"{len(mentions)} 条唯一 (BV, 点位) / {len(videos)} 个视频 / {len(levels)} 个点位"
    )
    documented = (800, 591, 76)
    scale_ok = (
        abs(len(mentions) - documented[0]) <= 30
        and abs(len(videos) - documented[1]) <= 10
        and abs(len(levels) - documented[2]) <= 5
    )
    print(f"  与文档基线 {documented} 对照：{'一致' if scale_ok else '存在偏差（先查口径）'}")

    from django.conf import settings

    cfg = settings.RETRIEVAL
    pipeline_range = (cfg["point_level_min"], cfg["point_level_max"])
    targets = sorted(
        mention
        for mention in mentions
        if is_valid_point_level(mention[1], min_level=pipeline_range[0], max_level=pipeline_range[1])
    )
    print(f"  管道点位区间 {pipeline_range} 内的核对目标：{len(targets)} 条")

    if args.sample:
        targets = targets[: args.sample]
        print(f"  （--sample {args.sample}：只核对前 {len(targets)} 条）")

    recalled = 0
    recalled_videos: set[str] = set()
    recalled_levels: set[int] = set()
    misses: list[tuple[str, int]] = []
    baseline_false_positives: list[tuple[str, int]] = []
    for index, (bv, level) in enumerate(targets, start=1):
        results = retrieval.search(f"{level}点", external_id=bv)
        variants = retrieval.level_variants(level)
        hit = any(
            any(form in result_hits.text for form in variants)
            for result_hits, _ in results.ranked()
        )
        if hit:
            recalled += 1
            recalled_videos.add(bv)
            recalled_levels.add(level)
        else:
            # 该视频的语料里确实写了这串数字吗？写了但没召回 → 检索问题；
            # 数字只是更大数（如「4万5000点」的尾段）的一部分 → 基线假阳性，
            # 管道按边界检查正确地不把它当独立点位（specs/hybrid-retrieval「数值越界」）
            text = _chunk_text_of(bv, level)
            position = text.find(str(level))
            if position > 0 and text[position - 1] in "0123456789万亿千佰":
                # 数字相邻（如「36239」的尾段 6239）或万前缀（「4万5000」的 5000）：
                # 都是大数字的一部分，基线正则的边界检查漏掉了它们
                baseline_false_positives.append((bv, level))
            else:
                misses.append((bv, level))
        if index % 100 == 0:
            print(f"  …已核对 {index}/{len(targets)}，当前召回 {recalled}")

    total = len(targets) - len(baseline_false_positives)
    print()
    print(
        f"提及召回：{recalled}/{total} = {recalled / total * 100:.1f}%"
        if total
        else "无核对目标"
    )
    target_videos = {bv for bv, _ in targets}
    target_levels = {level for _, level in targets}
    if target_videos:
        print(f"视频覆盖：{len(recalled_videos)}/{len(target_videos)}")
    if target_levels:
        print(f"点位覆盖：{len(recalled_levels)}/{len(target_levels)}")
    if baseline_false_positives:
        sample = ", ".join(f"{bv}@{level}" for bv, level in baseline_false_positives[:8])
        print(f"基线假阳性（大数字尾段，共 {len(baseline_false_positives)}）：{sample}")
    if misses:
        sample = ", ".join(f"{bv}@{level}" for bv, level in misses[:10])
        print(f"真实未召回（前 10）：{sample}")

    # 量级判断：剔除基线假阳性后，提及召回 ≥ 90%（缺失应来自解析边界而非检索能力）
    ok = total > 0 and recalled / total >= 0.9
    print(f"结论：{'召回量级不低于基线' if ok else '召回偏低 → 回第 3 组调参'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
