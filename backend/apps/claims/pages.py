"""页面数据投影（tasks 4.1–4.3）。

src/lib/data.ts 的全部派生逻辑的 Python 对应物：图表标注与摘要、点位层、
情绪、节奏、散点、名场面、时间线精简记录、点位验证表、年度启发式统计。
全部是不碰数据库的纯函数；数据库加载（published rows / IndexBar）走
底部的加载器，验证结果不落库、渲染时现算（design D2）。

首页 / 年度战报 / 观点卡共用同一份投影 —— 「观点、验证、年度统计只在一处
计算」由此成立。
"""

from dataclasses import asdict

from .constants import (
    BEAR_KEYWORDS,
    BULL_KEYWORDS,
    FAMOUS_TERMS,
    ClaimType,
    Direction,
)
from .famous_terms import aggregate_famous_terms, famous_stat_to_ts
from .heuristic import display_direction, heuristic_attitude
from .rounding import js_to_fixed
from .types import Call, IndexBarData, Verification
from .verification import (
    call_display_status,
    call_public_id,
    is_public_semantic_call,
    is_verifiable_call,
    verify_call,
)

__all__ = [
    "CHART_START_DATE",
    "build_home_projection",
    "cadence_monthly",
    "chart_payload",
    "chart_summary",
    "clear_projection_cache",
    "dataset_version",
    "famous_term_stats",
    "filter_choices",
    "heuristic_year_stats",
    "load_bars",
    "load_published_calls",
    "point_layer",
    "point_rows",
    "scatter_payload",
    "sentiment_monthly",
    "slim_calls",
]

CHART_START_DATE = "2019-01-01"

# 名场面词典与启发式词典同时暴露给模板侧的口径说明（re-export 语义，避免双源）
FAMOUS_TERMS_LIST = list(FAMOUS_TERMS)
BULL_KEYWORDS_LIST = list(BULL_KEYWORDS)
BEAR_KEYWORDS_LIST = list(BEAR_KEYWORDS)


def _enrich(call: Call, index: list[IndexBarData]) -> Verification:
    return verify_call(call, index)


def marker_eligible(call: Call) -> bool:
    """已确认预测图层准入：结构化点位 / 顶底类型。"""
    return call.type in (ClaimType.POINT, ClaimType.TOP_BOTTOM)


def chart_payload(calls: list[Call], index: list[IndexBarData]) -> dict:
    """首屏图载荷：指数线 + 已确认预测红绿点（同一日期去重）。"""
    seen: set[str] = set()
    markers = []
    for call in calls:
        if call.date < CHART_START_DATE or not is_public_semantic_call(call):
            continue
        ver = verify_call(call, index)
        if not marker_eligible(call) or call.date in seen or ver.close_at_call is None:
            continue
        seen.add(call.date)
        markers.append(
            {
                "id": call_public_id(call),
                "date": call.date,
                "close": ver.close_at_call,
                "direction": call.direction.value,
                "bv": call.bv,
                "videoTitle": call.video_title or "未命名视频",
                "quote": call.quote,
                "closeAtCall": ver.close_at_call,
                "d30": ver.d30,
                "d90": ver.d90,
                "directionCorrect30": ver.direction_correct30,
                "directionCorrect90": ver.direction_correct90,
            }
        )
    return {
        "bars": [bar for bar in index if bar.date >= CHART_START_DATE],
        "markers": markers,
    }


def chart_summary(calls: list[Call], index: list[IndexBarData]) -> dict:
    bars = [bar for bar in index if bar.date >= CHART_START_DATE]
    first = bars[0] if bars else None
    last = bars[-1] if bars else None
    markers = chart_payload(calls, index)["markers"]
    # TS：Number(((last - first) / first * 100).toFixed(1))
    change_pct = (
        js_to_fixed((last.close - first.close) / first.close * 100, 1)
        if first and last
        else None
    )
    return {
        "firstDate": first.date if first else "",
        "lastDate": last.date if last else "",
        "latestClose": last.close if last else None,
        "changePct": change_pct,
        "bullish": sum(1 for m in markers if m["direction"] == "看多"),
        "bearish": sum(1 for m in markers if m["direction"] == "看空"),
    }


def point_layer(calls: list[Call], index: list[IndexBarData]) -> list[dict]:
    """LLM 点位宣称层：结构化 level + side，回顾与越界不入层。"""
    from .points import verify_point_level

    seen: set[str] = set()
    out: list[dict] = []
    for call in calls:
        if call.date < CHART_START_DATE:
            continue
        if call.is_recap:
            continue
        level = call.index_level
        if level is None or level < 500 or level > 7000:
            continue
        key = f"{call.date}|{level}"
        if key in seen:
            continue
        ver = verify_point_level(call.date, level, index, call.side)
        if ver.close_at_call is None:
            continue
        seen.add(key)
        disp = display_direction(call, heuristic_attitude(call.quote).direction)
        out.append(
            {
                "id": call_public_id(call),
                "date": call.date,
                "quote": call.quote,
                "corrected": call.corrected,
                "claimStatus": call.claim_status.value,
                "bv": call.bv,
                "videoTitle": call.video_title or "未命名视频",
                "level": ver.level,
                "side": ver.side,
                "closeAtCall": ver.close_at_call,
                "touched30": ver.touched30,
                "touched90": ver.touched90,
                "touched365": ver.touched365,
                "touchDate": ver.touch_date,
                "touchTradingDays": ver.touch_trading_days,
                "hd": disp.direction.value,
                "hs": disp.source,
            }
        )
    return out


def sentiment_monthly(calls: list[Call]) -> list[dict]:
    """月度启发式态度堆叠统计（展示口径，非正式统计）。"""
    rows: dict[str, dict] = {}
    for call in calls:
        month = call.date[:7]
        row = rows.setdefault(
            month, {"month": month, "bull": 0, "bear": 0, "neutral": 0, "total": 0}
        )
        disp = display_direction(call, heuristic_attitude(call.quote).direction)
        if disp.direction is Direction.BULL:
            row["bull"] += 1
        elif disp.direction is Direction.BEAR:
            row["bear"] += 1
        else:
            row["neutral"] += 1
        row["total"] += 1
    return [rows[month] for month in sorted(rows)]


def cadence_monthly(calls: list[Call]) -> list[dict]:
    """按月去重视频数。"""
    seen_bv: set[str] = set()
    counts: dict[str, int] = {}
    for call in calls:
        if call.bv in seen_bv:
            continue
        seen_bv.add(call.bv)
        counts[call.date[:7]] = counts.get(call.date[:7], 0) + 1
    return [{"month": month, "videos": counts[month]} for month in sorted(counts)]


def scatter_payload(calls: list[Call], index: list[IndexBarData]) -> list[dict]:
    """态度与后续走势：预测日收盘 vs 其后 90 个交易日收益。"""
    out = []
    for call in calls:
        ver = verify_call(call, index)
        if ver.close_at_call is None or ver.d90 is None:
            continue
        disp = display_direction(call, heuristic_attitude(call.quote).direction)
        out.append(
            {
                "date": call.date,
                "close": ver.close_at_call,
                "ret90": ver.d90,
                "direction": disp.direction.value,
                "source": disp.source,
                "quote": call.quote,
                "bv": call.bv,
                "videoTitle": call.video_title or "未命名视频",
            }
        )
    return out


def famous_term_stats(calls: list[Call]) -> list[dict]:
    return [famous_stat_to_ts(stat) for stat in aggregate_famous_terms(calls)]


def slim_calls(calls: list[Call], index: list[IndexBarData]) -> list[dict]:
    """时间线卡片载荷（index.astro 的 slim 映射）。"""
    out = []
    for call in calls:
        disp = display_direction(call, heuristic_attitude(call.quote).direction)
        ver = verify_call(call, index)
        out.append(
            {
                "i": call_public_id(call),
                "d": call.date,
                "title": call.video_title or "未命名视频",
                "dur": call.video_duration or "",
                "q": call.quote[:280] + "…" if len(call.quote) > 280 else call.quote,
                "t": call.type.value,
                "dir": call.direction.value,
                "bv": call.bv,
                "status": call_display_status(call),
                "sub": call.subject.value or "未知",
                "hor": call.horizon.value or "未声明",
                "cert": call.certainty.value or "未知",
                "cond": call.condition or "",
                "lvl": call.index_level,
                "corr": call.corrected or "",
                "hd": disp.direction.value,
                "hs": disp.source,
                "close": ver.close_at_call,
                "d30": ver.d30,
                "d90": ver.d90,
                "correct": ver.direction_correct30,
                "pub": is_public_semantic_call(call),
                "reason": call.reason or "",
            }
        )
    return out


def point_rows(calls: list[Call], index: list[IndexBarData], limit: int = 50) -> list[dict]:
    """点位验证表：可验证且结构化点位的最近 limit 条（日期倒序）。"""
    rows = []
    for call in calls:
        if is_verifiable_call(call) and marker_eligible(call):
            ver = verify_call(call, index)
            rows.append({"call": call, "ver": ver})
    rows = rows[-limit:]
    rows.reverse()
    return [
        {
            "date": row["call"].date,
            "videoTitle": row["call"].video_title or "",
            "quote": row["call"].quote,
            "bv": row["call"].bv,
            "closeAtCall": row["ver"].close_at_call,
            "d30": row["ver"].d30,
            "d90": row["ver"].d90,
            "matured90": row["ver"].matured90,
        }
        for row in rows
    ]


def filter_choices(calls: list[Call]) -> dict:
    """时间线筛选器选项：年份倒序、类型、方向。"""
    years = sorted({call.date[:4] for call in calls}, reverse=True)
    types = ["全部", *dict.fromkeys(call.type.value for call in calls)]
    directions = ["全部", *dict.fromkeys(call.direction.value for call in calls)]
    return {"years": years, "types": types, "directions": directions}


def heuristic_year_stats(year: str, calls: list[Call], index: list[IndexBarData]) -> dict:
    """年度启发式命中率（90 日口径；仅启发式样本，确认方向不进入）。"""
    months: dict[str, dict] = {}
    samples = 0
    correct = 0
    for call in calls:
        if not call.date.startswith(year):
            continue
        disp = display_direction(call, heuristic_attitude(call.quote).direction)
        if disp.source != "heuristic" or disp.direction is Direction.NEUTRAL:
            continue
        ver = verify_call(call, index)
        if ver.d90 is None:
            continue
        ok = (disp.direction is Direction.BULL and ver.d90 > 0) or (
            disp.direction is Direction.BEAR and ver.d90 < 0
        )
        row = months.setdefault(call.date[:7], {"samples": 0, "correct": 0})
        row["samples"] += 1
        if ok:
            row["correct"] += 1
        months[call.date[:7]] = row
        samples += 1
        if ok:
            correct += 1
    month_list = [
        {
            "month": month,
            "samples": row["samples"],
            "correct": row["correct"],
            "rate": (
                js_to_fixed(row["correct"] / row["samples"] * 100, 0)
                if row["samples"]
                else None
            ),
        }
        for month, row in sorted(months.items())
    ]
    return {
        "months": month_list,
        "samples": samples,
        "correct": correct,
        "rate": js_to_fixed(correct / samples * 100, 1) if samples else None,
    }


# ---------------------------------------------------------------- 数据库加载（4.1）


def load_bars() -> list[IndexBarData]:
    """IndexBar（Decimal）→ 浮点行情列表（验证与投影共用入口）。"""
    from apps.kb.models import IndexBar

    return [
        IndexBarData(
            date=bar.date.isoformat(),
            open=float(bar.open),
            high=float(bar.high),
            low=float(bar.low),
            close=float(bar.close),
        )
        for bar in IndexBar.objects.order_by("date")
    ]


def load_published_calls() -> list[Call]:
    """已发布观点（含视频元数据），按日期升序 —— calls.json 的读时等价物。"""
    from apps.claims.pipeline import _call_from_row, published_claims

    return [_call_from_row(row) for row in published_claims().order_by("date", "quote_start")]


# ---------------------------------------------------------------- 缓存（4.3）


def dataset_version() -> tuple:
    """数据集版本的廉价指纹：观点数、行情数、最新行情日、最近运行记录。"""
    from apps.claims.models import PipelineRun
    from apps.claims.pipeline import published_claims
    from apps.kb.models import IndexBar

    last_run = PipelineRun.objects.order_by("-started_at").values_list(
        "started_at", flat=True
    ).first()
    return (
        published_claims().count(),
        IndexBar.objects.count(),
        IndexBar.objects.order_by("-date").values_list("date", flat=True).first(),
        last_run.isoformat() if last_run else "",
    )


_CACHE: dict[str, tuple[tuple, object]] = {}


def cached_projection(key: str, build):
    """按数据集版本缓存的投影；版本未变时直接复用上一次的结果对象。"""
    version = dataset_version()
    cached = _CACHE.get(key)
    if cached is not None and cached[0] == version:
        return cached[1]
    value = build()
    _CACHE[key] = (version, value)
    return value


def build_home_projection() -> dict:
    """首页投影（视图层入口；缓存键 "home"）。"""
    calls = load_published_calls()
    bars = load_bars()
    slim = slim_calls(calls, bars)
    chart = chart_payload(calls, bars)
    point = point_layer(calls, bars)
    summary = chart_summary(calls, bars)
    return {
        "slim": slim,
        "chart": {
            "bars": [asdict(bar) for bar in chart["bars"]],
            "markers": chart["markers"],
        },
        "points": point,
        "summary": summary,
        "sentiment": sentiment_monthly(calls),
        "cadence": cadence_monthly(calls),
        "scatter": scatter_payload(calls, bars),
        "terms": famous_term_stats(calls),
        "pointRows": point_rows(calls, bars),
        "choices": filter_choices(calls),
        "hasCalls": bool(calls),
        "hasIndex": bool(bars),
        "hasTerms": bool(famous_term_stats(calls)),
        "confirmedCount": sum(1 for call in calls if is_public_semantic_call(call)),
        "verifiableCount": sum(1 for call in calls if is_verifiable_call(call)),
        "videoCount": len({call.bv for call in calls}),
    }


def clear_projection_cache() -> None:
    _CACHE.clear()
