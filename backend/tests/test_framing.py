"""断言成帧（specs/evidence-judgment「断言成帧」）。

规则成帧与模型成帧共用同一套日期优先级与未知值纪律。resolve 用注入的假取回器，
不连库 —— 成帧的判定不依赖凭据或数据库。
"""

from apps.agent.services import framing

CHUNK_TEXT = (
    "开场白。" * 30
    + "今天大盘在三千三百点附近反复争夺。我认为这个位置就是底部的区域，"
    "大家不要被短期波动吓住。"
    + "收尾的话。" * 30
)
CHUNK_WITH_DATE = "2024年6月15日我说过三千三百点是底部，这个判断我坚持。"


def _resolver(chunks: dict[str, str]):
    def resolve(locator):
        ref = str((locator or {}).get("ref") or "")
        kind, _, ident = ref.partition(":")
        if kind == "chunk":
            return chunks.get(ident)
        return None

    return resolve


def _hit(chunk_id: str, *, published="2024-06-20", bv="BV1test0001"):
    return {"chunk_id": int(chunk_id), "external_id": bv, "published_at": published}


# ------------------------------------------------------------------ 规则成帧


def test_rule_frame_takes_verbatim_window_around_the_level():
    frames = framing.rule_frames(
        "李大霄说的3300点怎么样", [_hit("1")], resolve=_resolver({"1": CHUNK_TEXT})
    )
    assert len(frames) == 1
    frame = frames[0]
    assert frame.level == 3300
    assert frame.framed_by == "rule"
    assert frame.direction is None
    # 原话是源文本的逐字窗口，而不是整块正文
    assert frame.quote in CHUNK_TEXT
    assert "三千三百点" in frame.quote
    assert len(frame.quote) < len(CHUNK_TEXT)
    # 日期取视频发布日期
    assert frame.date == "2024-06-20"
    assert frame.date_source == "video_published"


def test_rule_frame_question_date_wins_over_video_published():
    frames = framing.rule_frames(
        "他2024年6月说的3300点后来怎样", [_hit("1")], resolve=_resolver({"1": CHUNK_TEXT})
    )
    assert frames[0].date == "2024-06-01"
    assert frames[0].date_source == "question"
    assert "月" in frames[0].date_note


def test_rule_frame_without_any_date_marks_it_unknown():
    frames = framing.rule_frames(
        "3300点他说过吗", [_hit("1", published=None)], resolve=_resolver({"1": CHUNK_TEXT})
    )
    assert frames[0].date is None
    assert frames[0].date_source == "unknown"
    assert frames[0].date_note


def test_rule_frame_ignores_numbers_embedded_in_longer_numbers():
    """「三千三百五十点」不是 3300：相邻数位说明它是更长数字的一部分。"""
    text = "大盘涨了三千三百五十点，气势如虹。"
    frames = framing.rule_frames(
        "3300点呢", [_hit("1", published=None)], resolve=_resolver({"1": text})
    )
    assert frames == []


def test_rule_frame_without_hits_is_empty():
    assert framing.rule_frames("3300点呢", [], resolve=_resolver({})) == []


def test_rule_candidates_cheap_predicate():
    assert framing.rule_candidates("3300点他说过吗") is True
    assert framing.rule_candidates("他最近对市场怎么看") is False


# ------------------------------------------------------------------ 模型成帧


def _claim(**overrides):
    claim = {
        "quote": "我认为这个位置就是底部的区域",
        "ref": "chunk:1",
        "date": "2024-06-15",
        "direction": "up",
    }
    claim.update(overrides)
    return claim


def test_model_frame_with_supported_date():
    frames = framing.model_frames([_claim()], resolve=_resolver({"1": CHUNK_WITH_DATE}))
    frame = frames[0]
    assert frame.framed_by == "model"
    assert frame.direction == "up"
    # 日期在原文里（中文写法）→ 模型定位的原文日期
    assert frame.date == "2024-06-15"
    assert frame.date_source == "model"


def test_model_frame_date_without_support_is_marked_inferred():
    frames = framing.model_frames([_claim()], resolve=_resolver({"1": CHUNK_TEXT}))
    assert frames[0].date == "2024-06-15"
    assert frames[0].date_source == "model_inferred"
    assert "未在原文中找到" in frames[0].date_note


def test_model_frame_unlocatable_quote_is_kept_with_raw_text():
    frames = framing.model_frames(
        [_claim(quote="这句话不在语料里")], resolve=_resolver({"1": CHUNK_TEXT})
    )
    assert frames[0].quote == "这句话不在语料里"


def test_model_frame_without_date_or_direction_marks_unknown():
    frames = framing.model_frames(
        [{"quote": "我认为这个位置就是底部的区域", "ref": "chunk:1"}],
        resolve=_resolver({"1": CHUNK_TEXT}),
    )
    assert frames[0].date is None
    assert frames[0].date_source == "unknown"
    assert frames[0].direction is None
    assert frames[0].level is None


# ------------------------------------------------------------------ 合并与优先级


def test_merge_dedupes_identical_assertions():
    claims = [_claim(), _claim()]
    frames = framing.merge(
        "他怎么看", [], claims, resolve=_resolver({"1": CHUNK_TEXT})
    )
    assert len(frames) == 1


def test_merge_question_date_overrides_model_date():
    claims = [_claim()]  # 模型给 2024-06-15，原文里没有
    frames = framing.merge(
        "他2024年6月怎么说的", [], claims, resolve=_resolver({"1": CHUNK_TEXT})
    )
    assert frames[0].date == "2024-06-01"
    assert frames[0].date_source == "question"
    assert "优先" in frames[0].date_note


# ------------------------------------------------------------------ 日期归一


def test_normalize_date_full_and_month_forms():
    assert framing.normalize_date("2024-06-03") == ("2024-06-03", "")
    assert framing.normalize_date("2024年6月3日") == ("2024-06-03", "")
    iso, note = framing.normalize_date("2024年6月")
    assert iso == "2024-06-01" and "月" in note


def test_normalize_date_year_only_and_garbage():
    assert framing.normalize_date("2024年") == (None, "")
    assert framing.normalize_date("2024年13月") == (None, "无法解析的日期 2024年13月")
