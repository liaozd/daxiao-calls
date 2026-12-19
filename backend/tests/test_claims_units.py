"""移植自 TS 管线的单元用例（scripts/*.test.ts → pytest）。

黄金样本（test_claims_parity）证明输出逐项相等；这里移植 TS 用例覆盖的
边界分支，让「移植的 TS 用例通过」成为独立的验收口径。
"""

import math
from datetime import date, timedelta

from apps.claims.alignment import align_quote, bounded_distance, normalize_transcript
from apps.claims.constants import (
    CLAIM_SCHEMA_VERSION,
    ClaimStatus,
    ClaimSubject,
    ClaimType,
    Direction,
    Speaker,
)
from apps.claims.extraction_cache import extraction_fingerprint, hash_text, is_cache_usable
from apps.claims.famous_terms import aggregate_famous_terms, term_hits
from apps.claims.heuristic import display_direction, heuristic_attitude
from apps.claims.insights import build_insights
from apps.claims.points import verify_point_level
from apps.claims.relations import backfill_claim_relations, canonical_key, resolve_supersedes
from apps.claims.rounding import js_to_fixed, js_to_fixed_str
from apps.claims.types import Call, ExtractionMeta, IndexBarData, VideoRecord
from apps.claims.validation import validate_llm_claims
from apps.claims.verification import (
    call_display_status,
    is_public_semantic_call,
    is_verifiable_call,
    verify_call,
)

# ================================================================ toFixed 语义舍入


def test_js_to_fixed_ties_round_toward_larger_candidate():
    # 平局（精确十进制恰在中点）取较大候选；Python round 是银行家舍入，两者不同
    assert js_to_fixed(0.25, 1) == 0.3
    assert round(0.25, 1) == 0.2  # 对照：银行家舍入
    assert js_to_fixed(1.25, 1) == 1.3
    assert js_to_fixed_str(12.125, 2) == "12.13"
    # 非中点：按最近候选
    assert js_to_fixed(0.1000000000000000055511, 1) == 0.1
    # 负数平局取较大候选（更接近零）
    assert js_to_fixed(-12.125, 2) == -12.12
    # 双精度近似值的精确展开决定结果：2.675 实际略小于 2.675
    assert js_to_fixed_str(2.675, 2) == "2.67"


# ================================================================ 对齐


def test_bounded_distance_with_early_exit():
    assert bounded_distance("abc", "abc", 3) == 0
    assert bounded_distance("abc", "abd", 3) == 1
    assert bounded_distance("a" * 10, "b" * 10, 3) == 4  # 内容差异超界立即返回 limit+1
    assert bounded_distance("abc", "abcdef", 3) == 3  # 长度差恰为 3：不超界，距离就是 3
    assert bounded_distance("ab", "abcdef", 3) == 4  # 长度差 4 超界


def test_align_quote_finds_verbatim_fuzzy_and_missing():
    hit = align_quote("李大霄说钻石低来了", "钻石低来了")
    assert (hit.start, hit.end, hit.distance) == (4, 9, 0)
    fuzzy = align_quote("李大霄说钻石低来了", "钻石底来了")
    assert fuzzy is not None and fuzzy.distance == 1 and fuzzy.start == 4
    assert align_quote("李大霄说钻石低来了", "完全无关的一句长话内容") is None
    assert align_quote("abc", "") is None


# ================================================================ 校验


_DEFAULT_TEXT = "主持人问您当年是否提出过地球顶李大霄说如果跌破4000点就不要追高"


def _video(text: str = _DEFAULT_TEXT) -> VideoRecord:
    return VideoRecord(
        bv="BVtest", date="2024-09-18", title="测试视频", duration="03:00", subtitle="ai-zh",
        source_file="2024-09.md", text=text,
    )


def _raw(**overrides):
    item = {
        "quote": "如果跌破4000点就不要追高", "corrected": None, "type": "点位", "indexLevel": 4000,
        "side": "向下", "direction": "看空", "confidence": 0.9, "reason": "条件性风险提醒",
        "speaker": "李大霄", "claimStatus": "confirmed", "subject": "上证指数", "horizon": "短期",
        "condition": "跌破4000点", "certainty": "高", "isRecap": False, "supersedes": None,
    }
    item.update(overrides)
    return item


def _validate(items, video=None):
    video = video or _video()
    return validate_llm_claims(
        items, video, normalize_transcript(video.text), "test-model", "2026-12-01T00:00:00Z"
    )


def test_keeps_verbatim_attributed_high_confidence_call():
    result = _validate([_raw()])
    assert len(result.calls) == 1 and len(result.rejected) == 0
    call = result.calls[0]
    assert call.claim_status is ClaimStatus.CONFIRMED
    assert call.speaker is Speaker.SELF
    assert call.condition == "跌破4000点"
    assert call.side == "down"
    assert call.corrected is None
    assert call.canonical_claim_key == "上证指数|4000|看空"
    text = normalize_transcript(_video().text)
    assert text[call.quote_start : call.quote_start + len(call.quote)] == call.quote


def test_fuzzy_aligns_asr_corrected_quote():
    video = _video("李大霄说钻石低就在这个位置")
    result = _validate(
        [_raw(quote="钻石底就在这个位置", type="顶底", indexLevel=None, condition=None)], video
    )
    assert len(result.calls) == 1
    assert result.calls[0].quote == "钻石低就在这个位置"
    assert result.calls[0].corrected == "钻石底就在这个位置"


def test_rejects_hallucinated_quotes_beyond_tolerance():
    result = _validate([_raw(quote="这句话在原文里完全不存在的内容")])
    assert len(result.calls) == 0
    assert "无法对齐" in result.rejected[0].reason


def test_rejects_missing_isrecap_and_illegal_enums():
    missing = dict(_raw())
    del missing["isRecap"]
    result = _validate([missing, _raw(direction="买入"), _raw(side="横盘")])
    assert len(result.calls) == 0
    assert "isRecap" in result.rejected[0].reason
    assert "direction" in result.rejected[1].reason
    assert "字段非法" in result.rejected[2].reason


def test_number_semantics_null_confidence_passes_then_demotes():
    # Number(null) = 0：能通过合法性校验，但必然低于发布阈值 → 降级为待复核
    result = _validate([_raw(confidence=None)])
    assert len(result.calls) == 1 and result.rejected == []
    assert result.calls[0].claim_status is ClaimStatus.NEEDS_REVIEW
    assert "置信度" in (result.calls[0].extraction.rejection_reason or "")


def test_number_semantics_missing_confidence_is_rejected():
    # Number(undefined)（键缺失）= NaN → 非法
    missing = dict(_raw())
    del missing["confidence"]
    result = _validate([missing])
    assert len(result.calls) == 0
    assert result.rejected[0].reason == "confidence 非法"


def test_demotes_low_confidence_calls_to_review():
    result = _validate([_raw(confidence=0.4)])
    assert result.calls[0].claim_status is ClaimStatus.NEEDS_REVIEW
    assert "置信度" in (result.calls[0].extraction.rejection_reason or "")


def test_does_not_confirm_host_attributed_call():
    result = _validate([_raw(speaker="主持人")])
    assert result.calls[0].claim_status is ClaimStatus.NEEDS_REVIEW
    assert "李大霄本人" in (result.calls[0].extraction.rejection_reason or "")


def test_audits_mixed_20_item_batch():
    sentences = [f"李大霄说第{i}条好股票观点" for i in range(20)]
    batch_video = _video("".join(sentences))
    items = []
    for i, sentence in enumerate(sentences):
        base = _raw(
            quote=sentence[4:],
            type="顶底",
            indexLevel=3000,
            direction="看多" if i < 12 else "看空",
            subject="上证指数", horizon="中期", condition=None,
        )
        if 12 <= i < 15:
            base["confidence"] = 0.4
        elif 15 <= i < 18:
            base["speaker"] = "主持人"
        elif i >= 18:
            base["quote"] = f"不存在这句话编号{i}的内容啊"
        items.append(base)

    result = _validate(items, batch_video)
    public_calls = [c for c in result.calls if is_public_semantic_call(c)]
    review_calls = [c for c in result.calls if c.claim_status is ClaimStatus.NEEDS_REVIEW]

    assert len(result.calls) == 18
    assert len(result.rejected) == 2
    assert len(public_calls) == 12
    assert len(review_calls) == 6
    assert len([r for r in result.rejected if "无法对齐" in r.reason]) == 2
    assert len([c for c in review_calls if "置信度" in (c.extraction.rejection_reason or "")]) == 3
    assert (
        len([c for c in review_calls if "李大霄本人" in (c.extraction.rejection_reason or "")]) == 3
    )

    def make_index(step: float) -> list[IndexBarData]:
        base = date(2024, 1, 1)
        return [
            IndexBarData(date=(base + timedelta(days=i)).isoformat(), open=3000 + i * step,
                         high=3000 + i * step + 1, low=3000 + i * step - 1, close=3000 + i * step)
            for i in range(400)
        ]

    for call in public_calls:
        ver = verify_call(call, make_index(10 if call.direction is Direction.BULL else -10))
        assert ver.direction_correct30 is True
        assert ver.direction_correct90 is True


# ================================================================ 行情验证


def _make_index(length: int, start: float = 3000.0, step: float = 10.0) -> list[IndexBarData]:
    base = date(2024, 1, 1)
    return [
        IndexBarData(date=(base + timedelta(days=i)).isoformat(), open=start + i * step,
                     high=start + i * step + 1, low=start + i * step - 1, close=start + i * step)
        for i in range(length)
    ]


def _make_call(**overrides) -> Call:
    fields = dict(
        bv="BVtest",
        date="2024-01-01",
        quote="我看好上证指数",
        context="",
        type=ClaimType.TOP_BOTTOM,
        index_level=None, direction=Direction.BULL, confidence=0.9, reason="test",
        schema_version=CLAIM_SCHEMA_VERSION,
        speaker=Speaker.SELF,
        claim_status=ClaimStatus.CONFIRMED,
        subject=ClaimSubject.SH_INDEX, canonical_claim_key=None,
        extraction=ExtractionMeta(mode="llm", model="test", prompt_version="test",
                                  schema_version=CLAIM_SCHEMA_VERSION,
                                  validated_at="2026-11-29T00:00:00Z"),
    )
    fields.update(overrides)
    return Call(**fields)


def test_bullish_call_is_correct_after_rise():
    call = _make_call()
    ver = verify_call(call, _make_index(100))
    assert ver.d30 == 10
    assert ver.direction_correct30 is True and ver.direction_correct90 is True
    assert is_verifiable_call(call) is True


def test_bearish_call_is_correct_after_fall():
    call = _make_call(direction=Direction.BEAR)
    ver = verify_call(call, _make_index(100, 3000, -10))
    assert ver.d30 == -10
    assert ver.direction_correct30 is True


def test_conditional_call_is_not_scored():
    call = _make_call(condition="如果跌破3000点")
    assert is_verifiable_call(call) is False
    assert verify_call(call, _make_index(100)).direction_correct30 is None


def test_immature_window_stays_unknown():
    call = _make_call(date="2024-01-20")
    ver = verify_call(call, _make_index(40))
    assert ver.matured30 is False
    assert ver.d30 is None
    assert ver.direction_correct30 is None


def test_display_status_separates_confirmed_and_review():
    assert call_display_status(_make_call()) == "confirmed"
    assert call_display_status(_make_call(claim_status=ClaimStatus.NEEDS_REVIEW)) == "review"


def test_records_without_semantic_status_are_not_public():
    call = Call(
        bv="BVtest", date="2024-01-01", quote="我看好上证指数", type=ClaimType.TOP_BOTTOM,
        direction=Direction.BULL, confidence=0.3, schema_version=None, speaker=Speaker.UNKNOWN,
        claim_status=ClaimStatus.CONFIRMED, subject=ClaimSubject.SH_INDEX,
        extraction=ExtractionMeta(mode="llm", model="m", prompt_version="p",
                                  schema_version=CLAIM_SCHEMA_VERSION, validated_at=None),
    )
    assert is_public_semantic_call(call) is False


# ================================================================ 点位触及


def _bars(closes: list[float]) -> list[IndexBarData]:
    return [
        IndexBarData(
            date=f"2024-0{math.floor(i / 20) + 1}-{i % 20 + 1:02d}", open=c, high=c, low=c, close=c
        )
        for i, c in enumerate(closes)
    ]


def test_derives_side_from_close_comparison_when_no_hint():
    ver = verify_point_level("2024-01-01", 3100, _bars([3000, 3020, 3100, 3200]))
    assert ver.side == "up"
    assert ver.close_at_call == 3000
    assert ver.touch_trading_days == 2
    assert ver.touched30 is True and ver.touched90 is True and ver.touched365 is True
    assert ver.touch_date == "2024-01-03"


def test_llm_side_hint_overrides_derived_direction():
    ver = verify_point_level("2024-01-01", 3100, _bars([3000, 3020, 3100, 3200]), "down")
    assert ver.side == "down"
    assert ver.touch_trading_days == 1
    assert ver.touch_date == "2024-01-02"


def test_downward_break_and_untouched_mature_window():
    ver = verify_point_level("2024-01-01", 2900, _bars([3000, 2980, 2900, 2950]))
    assert ver.side == "down" and ver.touch_trading_days == 2
    untouched = verify_point_level("2024-01-01", 4000, _bars([3000.0] * 35))
    assert untouched.touched30 is False and untouched.touch_date is None
    immature = verify_point_level("2024-01-01", 4000, _bars([3000, 3010, 3020, 3030]))
    assert immature.touched30 is None  # 窗口不足 → 尚未到期


# ================================================================ 规范键与关系


def _relation_call(**overrides) -> Call:
    fields = dict(
        bv="BV1", date="2025-01-01", quote="q", type=ClaimType.TOP_BOTTOM, index_level=None,
        direction=Direction.BULL, confidence=0.9, subject=ClaimSubject.SH_INDEX,
        canonical_claim_key=None,
    )
    fields.update(overrides)
    return Call(**fields)


def test_canonical_key_composes_subject_level_direction():
    assert (
        canonical_key(subject="上证指数", index_level=3000, direction="看多")
        == "上证指数|3000|看多"
    )
    assert (
        canonical_key(subject="上证指数", index_level=None, direction="看空")
        == "上证指数|-|看空"
    )
    assert canonical_key(subject="上证指数", index_level=3000, direction="中性") is None
    assert canonical_key(subject="未知", index_level=3000, direction="看多") is None


def test_repetition_backfills_earliest_date_of_same_key():
    first = _relation_call(date="2024-02-01", canonical_claim_key="上证指数|-|看多")
    second = _relation_call(date="2025-06-01", canonical_claim_key="上证指数|-|看多")
    backfill_claim_relations([second, first])
    assert first.repetition_of is None
    assert second.repetition_of == "2024-02-01"


def test_supersedes_hint_resolves_to_closest_earlier_keyed_claim():
    old = _relation_call(
        date="2024-03-05", index_level=3000, canonical_claim_key="上证指数|3000|看多"
    )
    current = _relation_call(date="2025-08-01", supersedes_hint="改口2024年的3000点看多")
    assert (
        resolve_supersedes("改口2024年的3000点看多", [old, current], current)
        == "上证指数|3000|看多"
    )
    assert resolve_supersedes("以前说过", [old, current], current) is None
    assert resolve_supersedes("2023年的2800点", [old, current], current) is None


def test_backfill_writes_supersedes_from_hints():
    old = _relation_call(
        date="2024-03-05", index_level=3000, canonical_claim_key="上证指数|3000|看多"
    )
    current = _relation_call(
        date="2025-08-01",
        canonical_claim_key="上证指数|-|看空",
        supersedes_hint="推翻2024年3000点看多",
    )
    backfill_claim_relations([current, old])
    assert current.supersedes == "上证指数|3000|看多"
    assert old.supersedes is None


# ================================================================ 指纹缓存


def test_reuses_fingerprint_when_content_and_versions_unchanged():
    a = extraction_fingerprint("李大霄说好股票", "model-a")
    b = extraction_fingerprint("李大霄\n说好股票", "model-a")
    assert a.fingerprint == b.fingerprint
    assert a.prompt_version == "2026-12-01.1"
    assert a.schema_version == 3


def test_invalidates_cache_when_model_changes():
    a = extraction_fingerprint("李大霄说好股票", "model-a")
    b = extraction_fingerprint("李大霄说好股票", "model-b")
    assert a.fingerprint != b.fingerprint
    assert is_cache_usable({"fingerprint": a.fingerprint, "llm": True}, b) is False


def test_only_recorded_llm_success_with_matching_fingerprint_is_usable():
    current = extraction_fingerprint("李大霄说好股票", "model-a")
    assert is_cache_usable({"fingerprint": current.fingerprint, "llm": True}, current) is True
    assert is_cache_usable({"fingerprint": current.fingerprint, "llm": False}, current) is False
    assert is_cache_usable(None, current) is False


def test_hashes_deterministically():
    assert hash_text("abc") == hash_text("abc")
    assert hash_text("abc") != hash_text("abd")


# ================================================================ 启发式与名场面


def test_scores_bull_bear_and_neutral_quotes():
    assert heuristic_attitude("底部已经成立，现在是买入机会").direction is Direction.BULL
    assert heuristic_attitude("顶部风险很大，建议卖出减仓").direction is Direction.BEAR
    assert heuristic_attitude("今天回顾一下盘面走势").direction is Direction.NEUTRAL


def test_confirmed_semantic_direction_overrides_heuristic():
    confirmed = _make_call(direction=Direction.BEAR)
    disp = display_direction(confirmed, Direction.BULL)
    assert disp.direction is Direction.BEAR and disp.source == "confirmed"
    plain = Call(
        bv="BV1",
        date="2024-01-01",
        quote="",
        type=ClaimType.UNCLASSIFIED,
        direction=Direction.NEUTRAL,
    )
    assert display_direction(plain, Direction.BULL).source == "heuristic"


def test_tags_quotes_and_titles_with_famous_terms():
    def call(bv, quote, video_title=""):
        return Call(bv=bv, date="2024-01-01", quote=quote, video_title=video_title)

    assert term_hits(call("BV1", "走势证明这个钻石底仅仅只是暂时的底部")) == ["钻石底"]
    assert term_hits(call("BV2", "大盘点评", "婴儿底还在")) == ["婴儿底"]
    assert term_hits(call("BV3", "普通复盘")) == []


def test_aggregates_counts_span_and_examples_drops_zero_hits():
    def call(bv, quote, day):
        return Call(bv=bv, date=day, quote=quote)

    stats = aggregate_famous_terms(
        [
            call("BV1", "钻石底成立", "2024-01-01"),
            call("BV2", "钻石底告破", "2024-02-01"),
            call("BV3", "无梗复盘", "2024-03-01"),
        ]
    )
    assert len(stats) == 1
    assert stats[0].term == "钻石底" and stats[0].count == 2
    assert stats[0].first_date == "2024-01-01" and stats[0].last_date == "2024-02-01"
    assert len(stats[0].examples) == 2


# ================================================================ 年度统计


def _insight_index() -> list[IndexBarData]:
    base = date(2024, 1, 1)
    return [
        IndexBarData(date=(base + timedelta(days=i)).isoformat(), open=3000 + i * 10.0,
                     high=3000 + i * 10.0, low=3000 + i * 10.0, close=3000 + i * 10.0)
        for i in range(120)
    ]


def _insight_call(**overrides) -> Call:
    fields = dict(
        bv="BV1",
        date="2024-01-01",
        quote="我看好上证指数",
        type=ClaimType.TOP_BOTTOM,
        index_level=None,
        direction=Direction.BULL, confidence=0.9, schema_version=CLAIM_SCHEMA_VERSION,
        speaker=Speaker.SELF, claim_status=ClaimStatus.CONFIRMED, subject=ClaimSubject.SH_INDEX,
        canonical_claim_key="上证-看多",
        extraction=ExtractionMeta(mode="llm", model="test", prompt_version="test",
                                  schema_version=CLAIM_SCHEMA_VERSION,
                                  validated_at="2026-11-29T00:00:00Z"),
    )
    fields.update(overrides)
    return Call(**fields)


def test_builds_transparent_annual_stats_from_semantic_calls_only():
    insights = build_insights(
        [
            _insight_call(),
            _insight_call(bv="BV2", direction=Direction.BEAR),
            _insight_call(bv="BV3", claim_status=ClaimStatus.NEEDS_REVIEW),
        ],
        _insight_index(),
        "2026-11-29T00:00:00Z",
    )
    year = insights.years[0]
    assert year.candidate_count == 3
    assert year.semantic_count == 2
    assert year.verifiable_count == 2
    assert year.windows["d30"].matured == 2
    assert year.windows["d30"].correct == 1
    assert year.windows["d30"].accuracy == 50
    assert len(year.cases) == 2


def test_empty_direction_sample_is_null_rather_than_zero_percent():
    insights = build_insights(
        [_insight_call(date="2025-01-01")], _insight_index(), "2026-11-29T00:00:00Z"
    )
    year = next(y for y in insights.years if y.year == "2025")
    assert year.verifiable_count == 0
    assert year.windows["d30"].matured == 0
    assert year.windows["d30"].accuracy is None


def test_limits_representative_cases_per_video_and_theme():
    calls = [_insight_call(quote=f"观点{i}", canonical_claim_key="same-theme") for i in range(10)]
    year = build_insights(calls, _insight_index(), "2026-11-29T00:00:00Z").years[0]
    assert len(year.cases) == 2
