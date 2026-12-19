"""黄金样本比对（unify-django-app task 1.2 的 Python 侧验收）。

Python 移植必须与 scripts/migration/make-golden.ts 产出的 TS 参考输出**逐项相等**。
夹具是旧实现留在仓库里的证词；测试失败先怀疑移植，再怀疑夹具
（见 backend/tests/fixtures/parity/README.md）。

页面载荷（page_payload / point_layer）、金标抽样与评测的比对在对应任务
（4.2 / 3.8 / 3.9）落地时接入。
"""

import json
from pathlib import Path

import pytest

from apps.claims.alignment import align_quote
from apps.claims.constants import CLAIM_SCHEMA_VERSION, EXTRACTION_PROMPT_VERSION
from apps.claims.extraction_cache import (
    chunk_transcript,
    extraction_fingerprint,
    is_cache_usable,
    normalize_transcript,
)
from apps.claims.famous_terms import aggregate_famous_terms, famous_stat_to_ts
from apps.claims.heuristic import display_direction, heuristic_attitude
from apps.claims.insights import build_insights
from apps.claims.points import verify_point_level
from apps.claims.relations import backfill_claim_relations
from apps.claims.types import Call, IndexBarData, VideoRecord, call_from_ts
from apps.claims.validation import validate_llm_claims
from apps.claims.verification import is_public_semantic_call, verify_call

PARITY = Path(__file__).resolve().parent / "fixtures" / "parity"
RENDER = PARITY / "render"
DATASET = PARITY / "dataset"
EXPECTED = PARITY / "expected"

FIXED_NOW = "2026-12-11T00:00:00.000Z"
PARITY_MODEL = "parity-model"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def calls() -> list[Call]:
    return [call_from_ts(item) for item in _load(DATASET / "calls.json")["calls"]]


@pytest.fixture(scope="module")
def index() -> list[IndexBarData]:
    return [IndexBarData(**bar) for bar in _load(DATASET / "index.json")]


@pytest.fixture(scope="module")
def videos() -> list[VideoRecord]:
    """复用 kb 的月度转录解析器（与 TS parse-md 行为对齐的既有实现）。"""
    from apps.kb.ingest.md_transcript import parse_month_file

    out: list[VideoRecord] = []
    for path in sorted(DATASET.glob("transcripts/*.md")):
        for video in parse_month_file(path).videos:
            out.append(
                VideoRecord(
                    bv=video.external_id,
                    date=video.published_at.isoformat() if video.published_at else "",
                    title=video.title,
                    duration=str(video.meta.get("duration") or ""),
                    subtitle=str(video.meta.get("subtitle") or ""),
                    source_file=path.name,
                    text=video.text,
                )
            )
    assert len(out) == 9
    return out


# ---------------------------------------------------------------- 切块与指纹


def test_chunking_parity(videos):
    expected = _load(EXPECTED / "chunking.json")
    huge = next(v for v in videos if v.bv == "BV1huge00008")
    text = normalize_transcript(huge.text)
    chunks = chunk_transcript(text)
    assert len(text) == expected["textLength"]
    assert (expected["limit"], expected["overlap"]) == (8000, 200)
    assert len(chunks) == len(expected["huge"]) >= 2
    for chunk, exp in zip(chunks, expected["huge"], strict=True):
        assert chunk.offset == exp["offset"]
        assert len(chunk.text) == exp["length"]
        assert chunk.text[:12] == exp["head"]
        assert chunk.text[-12:] == exp["tail"]
    short = chunk_transcript("短文本不需要切块")
    assert [(c.text, c.offset) for c in short] == [
        (c["text"], c["offset"]) for c in expected["short"]
    ]


def test_fingerprint_parity(videos):
    expected = _load(EXPECTED / "fingerprint.json")
    huge = next(v for v in videos if v.bv == "BV1huge00008")
    fp = extraction_fingerprint(huge.text, PARITY_MODEL)
    assert fp.to_ts() == expected["huge"]
    cache = expected["cacheUsable"]
    assert (
        is_cache_usable({"fingerprint": fp.fingerprint, "llm": True}, fp)
        is cache["sameFingerprintLlm"]
    )
    assert (
        is_cache_usable({"fingerprint": fp.fingerprint, "llm": False}, fp)
        is cache["sameFingerprintNoLlm"]
    )
    assert is_cache_usable({"fingerprint": "stale", "llm": True}, fp) is cache["staleFingerprint"]
    assert is_cache_usable(None, fp) is cache["missingEntry"]
    assert cache["constants"] == {
        "schemaVersion": CLAIM_SCHEMA_VERSION,
        "promptVersion": EXTRACTION_PROMPT_VERSION,
    }


# ---------------------------------------------------------------- 引用对齐


def test_alignment_parity():
    expected = _load(EXPECTED / "alignment.json")
    for name, case in expected.items():
        got = align_quote(case["text"], case["quote"])
        want = case["result"]
        if want is None:
            assert got is None, name
            continue
        assert got is not None, name
        if name == "unicodeOffsets":
            # 增补平面字符（😀）的偏移按码点计（design D4 的已记录差异）：
            # TS 按 UTF-16 码元，原始数字会差 1，这里按语义等价比对
            assert got.distance == want["distance"]
            assert got.end - got.start == want["end"] - want["start"]
            assert got.end - got.start == len(normalize_transcript(case["quote"]))
        else:
            assert {"start": got.start, "end": got.end, "distance": got.distance} == want, name


# ---------------------------------------------------------------- 模型输出校验


def test_validation_parity_replayed():
    expected = _load(EXPECTED / "validation.json")
    inputs = _load(EXPECTED / "validation_inputs.json")
    assert len(expected["cases"]) == len(inputs)
    for case, case_input in zip(expected["cases"], inputs, strict=True):
        video = VideoRecord(
            bv=case_input["video"]["bv"],
            date=case_input["video"]["date"],
            title=case_input["video"]["title"],
            duration=case_input["video"]["duration"],
            subtitle=case_input["video"]["subtitle"],
            source_file=case_input["video"]["sourceFile"],
            text="unused",
        )
        result = validate_llm_claims(
            case_input["items"], video, case_input["text"], PARITY_MODEL, FIXED_NOW
        )
        assert [c.to_ts() for c in result.calls] == case["result"]["calls"], case["name"]
        assert [r.to_ts() for r in result.rejected] == case["result"]["rejected"], case["name"]
    names = {case["name"] for case in expected["cases"]}
    assert {
        "validConfirmed",
        "asrTypoCorrected",
        "unknownSpeakerDemoted",
        "lowConfidenceDemoted",
        "rejectMissingQuote",
        "rejectLongQuote",
        "rejectUnalignable",
        "rejectInvalidEnums",
        "indexLevelBounds",
        "recapFlagged",
    } <= names


# ---------------------------------------------------------------- 关系回填


def test_claim_relations_parity(calls):
    expected = _load(EXPECTED / "claim_relations.json")
    before = [
        {
            "bv": c.bv,
            "quoteStart": c.quote_start,
            "repetitionOf": c.repetition_of,
            "supersedes": c.supersedes,
            "supersedesHint": c.supersedes_hint,
        }
        for c in calls
    ]
    assert before == expected["before"]
    backfill_claim_relations(calls)
    after = [
        {
            "bv": c.bv,
            "quoteStart": c.quote_start,
            "repetitionOf": c.repetition_of,
            "supersedes": c.supersedes,
        }
        for c in calls
    ]
    assert after == expected["after"]
    # 数据集布点：2024 年的改口观点必须回链到 2019 年那条 2440 点看多
    assert "上证指数|2440|看多" in {c.supersedes for c in calls if c.supersedes}


# ---------------------------------------------------------------- 行情验证


def test_verification_parity(calls, index):
    expected = _load(EXPECTED / "verification.json")
    got = [
        {
            "bv": call.bv,
            "quoteStart": call.quote_start,
            "date": call.date,
            "ver": verify_call(call, index).to_ts(),
            "public": is_public_semantic_call(call),
        }
        for call in calls
    ]
    assert got == expected
    # 舍入平局锚点：4000 → 4010/4050 恰为 0.25% / 1.25%，toFixed 平局取较大候选
    anchor = next(row for row in got if row["bv"] == "BV1par000004")
    assert anchor["ver"]["d30"] == 0.3
    assert anchor["ver"]["d90"] == 1.3
    # 非交易日宣称：周六发布，基准取其后第一个交易日
    saturday = next(row for row in got if row["date"] == "2024-06-15")
    assert saturday["ver"]["closeAtCall"] == 3473.17
    # 窗口未成熟
    immature = next(row for row in got if row["date"] == "2026-11-20")
    assert immature["ver"]["d30"] is None and immature["ver"]["matured30"] is False


# ---------------------------------------------------------------- 点位触及


def test_touch_parity(index):
    expected = _load(EXPECTED / "touch.json")
    got = [
        {
            "name": case["name"],
            "date": case["date"],
            "level": case["level"],
            "side": case["side"],
            "result": verify_point_level(case["date"], case["level"], index, case["side"]).to_ts(),
        }
        for case in expected
    ]
    assert got == expected
    names = {case["name"] for case in expected}
    assert {
        "anchorTie",
        "nonTradingDay",
        "levelEqualsCloseNoSide",
        "immature365",
        "downBreak",
        "beforeData",
        "neverTouched",
    } <= names


# ---------------------------------------------------------------- 启发式


def test_heuristic_parity(calls):
    expected = _load(EXPECTED / "heuristic.json")
    quotes = list(dict.fromkeys(call.quote for call in calls))
    got_quotes = [
        {
            "quote": quote,
            "att": {"direction": att.direction.value, "score": att.score, "hits": att.hits},
        }
        for quote, att in ((q, heuristic_attitude(q)) for q in quotes)
    ]
    assert got_quotes == expected["quotes"]
    got_display = [
        {
            "bv": call.bv,
            "quoteStart": call.quote_start,
            "disp": {"direction": disp.direction.value, "source": disp.source},
        }
        for call, disp in (
            (c, display_direction(c, heuristic_attitude(c.quote).direction)) for c in calls
        )
    ]
    assert got_display == expected["display"]


# ---------------------------------------------------------------- 名场面


def test_famous_terms_parity(calls):
    expected = _load(EXPECTED / "famous_terms.json")
    got = [famous_stat_to_ts(stat) for stat in aggregate_famous_terms(calls)]
    assert got == expected
    # 点名分支：多视频聚合计数、示例封顶 2 条、零命中词条不出现
    terms = {stat["term"]: stat for stat in got}
    assert terms["黄金坑"]["count"] == 2
    assert len(terms["黄金坑"]["examples"]) == 2
    assert "循环牛" not in terms  # 词典词在语料中零命中


# ---------------------------------------------------------------- 年度统计


def test_insights_parity(calls, index):
    expected = _load(EXPECTED / "insights.json")
    got = build_insights(calls, index, FIXED_NOW).to_ts()
    assert got == expected
    # 空年度分支：2023 只有待复核条目，摘要不含任何操作指引
    year_2023 = next(year for year in got["years"] if year["year"] == "2023")
    assert year_2023["semanticCount"] == 0
    assert "运行" not in year_2023["summary"] and "npm" not in year_2023["summary"]
    assert year_2023["windows"]["d30"]["accuracy"] is None


# ---------------------------------------------------------------- 金标抽样与评测（3.8 / 3.9）


def test_gold_selection_parity(videos):
    from apps.claims.gold import select_gold_videos

    expected = _load(EXPECTED / "gold_selection.json")
    selected = select_gold_videos(videos, expected["target"])
    got = [
        {
            "bv": g.bv,
            "date": g.date,
            "title": g.title,
            "month": g.month,
            "textLength": g.text_length,
            "strata": g.strata,
        }
        for g in selected
    ]
    assert got == expected["selected"]
    # 抽样器不动标注模板（由 write_gold_set 的不覆盖语义与数据库测试共同保证）
    assert expected["hasAnnotatedBefore"] is False


def test_eval_report_parity(videos, calls):
    from apps.claims.gold_eval import evaluate, load_gold_annotations

    expected = _load(EXPECTED / "eval_report.json")
    annotations = load_gold_annotations(DATASET / "gold")
    predicted_by_bv: dict[str, list[Call]] = {}
    for call in calls:
        predicted_by_bv.setdefault(call.bv, []).append(call)
    transcripts = {v.bv: v.text for v in videos}
    report = evaluate(
        annotations,
        predicted_by_bv,
        transcripts,
        FIXED_NOW,
        prompt_version=EXTRACTION_PROMPT_VERSION,
    )
    assert report.to_ts() == expected
    # 指标锚点：召回 100%（金标全部命中），精确率 57.1%（预测含金标外的幻觉）
    assert report.recall == 100
    assert report.precision == 57.1


# ---------------------------------------------------------------- Prompt 正文（3.2）


def test_extraction_prompt_parity():
    from apps.claims import extraction as extraction_mod
    from apps.claims.extraction import user_prompt
    from apps.claims.summaries import SUMMARY_PROMPT
    from apps.claims.types import TranscriptChunk, VideoRecord

    expected = _load(EXPECTED / "prompts.json")
    assert expected["extractionSystem"] == extraction_mod.SYSTEM_PROMPT
    assert expected["summarySystem"] == SUMMARY_PROMPT
    sample = user_prompt(
        VideoRecord(
            bv="BV1par000001",
            date="2019-03-04",
            title="2019年春季策略展望",
            duration="05:12",
            subtitle="ai-zh",
            source_file="2019-03.md",
            text="正文",
        ),
        TranscriptChunk(text="这是正文内容", offset=8200),
    )
    assert sample == expected["userPromptSample"]


# ---------------------------------------------------------------- 页面投影（4.1 / 4.2）


def test_page_payload_parity(calls, index):
    from dataclasses import asdict

    from apps.claims.pages import (
        cadence_monthly,
        chart_payload,
        chart_summary,
        famous_term_stats,
        heuristic_year_stats,
        marker_eligible,
        scatter_payload,
        sentiment_monthly,
    )

    expected = _load(EXPECTED / "page_payload.json")
    chart = chart_payload(calls, index)
    assert {
        "bars": [asdict(bar) for bar in chart["bars"]],
        "markers": chart["markers"],
    } == expected["chartPayload"]
    assert chart_summary(calls, index) == expected["chartSummary"]
    assert sentiment_monthly(calls) == expected["sentimentMonthly"]
    assert cadence_monthly(calls) == expected["cadenceMonthly"]
    assert scatter_payload(calls, index) == expected["scatterPayload"]
    assert famous_term_stats(calls) == expected["famousTermStats"]
    assert [marker_eligible(call) for call in calls] == expected["markerEligiblePublic"]
    for year, stats in expected["heuristicYearStats"].items():
        assert heuristic_year_stats(year, calls, index) == stats, year


def test_point_layer_parity(calls, index):
    from apps.claims.pages import point_layer

    expected = _load(EXPECTED / "point_layer.json")
    got = point_layer(calls, index)
    assert got == expected
    # 分支点名：回顾 6124 与越界 45000 不入层
    levels = [entry["level"] for entry in got]
    assert 6124 not in levels and 45000 not in levels


def test_slim_matches_render_payload(calls, index):
    """时间线 slim 载荷与 Astro 参考渲染的内嵌 JSON 逐项相等（等价口径）。"""
    from apps.claims.pages import slim_calls

    render = _load(RENDER / "with-data.json")
    home = next(page for page in render["pages"] if page["path"] == "/")
    got = slim_calls(calls, index)
    assert got == home["payloads"]["calls-slim"]
    # 抽查关键分支：确认方向与启发式来源
    anchor = next(entry for entry in got if entry["d"] == "2024-06-03" and entry["lvl"] == 4000)
    assert anchor["hs"] == "confirmed" and anchor["hd"] == "看多"
    review = next(entry for entry in got if entry["status"] == "review")
    assert review["hs"] == "heuristic"
