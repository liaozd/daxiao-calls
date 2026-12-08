"""引用闸门测试（tasks 5.1 / 5.2 的核心判定）。

闸门是整个平台可信度的地基，因此这里覆盖的是判定语义本身，
与数据库、模型调用无关，可以完全确定性地断言。
"""

import pytest

from apps.agent.services.grounding import (
    Citation,
    CitationVerdict,
    best_substring,
    bounded_edit_distance,
    verify_citation,
    verify_citations,
)

SOURCE = "很多人一进来这个市场呢\n他就已经被这个投机的氛围给洗脑了\n所以加投的人是收不到学费的"
LOCATOR = {"corpus": "bilibili_daxiao", "bv": "BV1aaa1111", "date": "2026-11-30", "char_offset": 0}


def resolver(_locator):
    return SOURCE


def missing_resolver(_locator):
    return None


# ------------------------------------------------------------ 编辑距离


def test_edit_distance_exact_and_bounded():
    assert bounded_edit_distance("价投", "价投", 3) == 0
    assert bounded_edit_distance("价投", "加投", 3) == 1
    assert bounded_edit_distance("点位", "点胃胃胃", 1) == 2
    # 超过 limit 立即返回 limit+1，不返回真实距离
    assert bounded_edit_distance("abcdef", "uvwxyz", 2) == 3


def test_edit_distance_length_gap_short_circuits():
    assert bounded_edit_distance("a", "a" * 100, 3) == 4


def test_best_substring_finds_exact():
    assert best_substring(SOURCE, "加投的人是收不到学费的", 3)[2] == "加投的人是收不到学费的"


def test_best_substring_none_when_too_far():
    assert best_substring(SOURCE, "完全不同的一句话", 3) is None


def test_best_substring_prefers_closest_length_on_tie():
    """距离相同时，长度与引用最接近的片段胜出。

    否则「改了一个字」会被判成「少引了一个字」，返回的原文比模型实际想引的短。
    """
    source = "所以加投的人是收不到学费的"
    quote = "所以加投的人是收不到学费滴"  # 末字改一个，长度 13
    start, end, found = best_substring(source, quote, 3)
    assert found == source
    assert (start, end) == (0, len(source))


def test_best_substring_is_position_deterministic():
    """多处等距匹配时取更靠前者，判定不随扫描顺序漂移。"""
    source = "甲乙丙丁甲乙丙丁"
    first = best_substring(source, "甲乙丙戊", 3)
    assert first[0] == 0


# ------------------------------------------------------------ 逐字校验


def test_verbatim_quote_passes():
    citation = Citation(quote="所以加投的人是收不到学费的", locator=LOCATOR)
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.VERBATIM
    assert citation.char_offset == SOURCE.index("所以加投")
    assert citation.quote == "所以加投的人是收不到学费的"


def test_rewritten_quote_is_dropped():
    citation = Citation(quote="进来市场的人都被投机氛围洗脑了", locator=LOCATOR)
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.NOT_VERBATIM
    assert not citation.verdict.accepted


def test_concatenated_quote_is_dropped():
    """拼接两段原文不构成逐字引用。"""
    citation = Citation(quote="很多人一进来这个市场呢……所以加投的人是收不到学费的", locator=LOCATOR)
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.NOT_VERBATIM


def test_end_truncation_of_exact_substring_is_accepted():
    """语义决定：逐字 = 源文本中存在的连续片段。

    句尾截短后仍是源文本的真实连续片段，因此按逐字通过 —— 它没有虚构任何内容。
    真正要挡的是**内部拼接**（见下条）与改写，那两者都不会是源文本的子串。
    """
    citation = Citation(quote="所以加投的人是收不到学费", locator=LOCATOR)
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.VERBATIM
    assert citation.quote in SOURCE


def test_internal_splice_is_dropped():
    """跨句拼接不会是源文本的连续片段，因此被剔除。"""
    citation = Citation(quote="很多人一进来这个市场呢所以加投的人是收不到学费的", locator=LOCATOR)
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.NOT_VERBATIM


def test_unlocatable_citation_is_dropped():
    citation = Citation(quote="所以加投的人是收不到学费的", locator={"bogus": True})
    verify_citation(citation, missing_resolver)
    assert citation.verdict is CitationVerdict.UNLOCATABLE
    assert "定位符" in citation.reason


def test_empty_quote_is_dropped():
    citation = Citation(quote="   ", locator=LOCATOR)
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.EMPTY


def test_asr_correction_normalizes_quote_to_source():
    """ASR 容差接受时，quote 必须被规整为源文本的逐字片段，模型写法移到 corrected。

    下游因此永远可以信任 quote 是原文，这是「原文与修正分离」的可执行形式。
    """
    citation = Citation(quote="所以加投的人是收不到学费滴", locator=LOCATOR)  # 的→滴，非子串
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.ASR_CORRECTED
    assert citation.quote == "所以加投的人是收不到学费的"
    assert citation.corrected == "所以加投的人是收不到学费滴"
    assert citation.quote in SOURCE


def test_correction_beyond_tolerance_is_dropped():
    """超出容差的改写即使语义相近也必须剔除。"""
    citation = Citation(quote="他就已经被那个炒股的空气给冲昏了", locator=LOCATOR)
    verify_citation(citation, resolver)
    assert citation.verdict is CitationVerdict.NOT_VERBATIM


def test_tolerance_is_configurable():
    citation = Citation(quote="所以价投的人是收不到学费的", locator=LOCATOR)
    verify_citation(citation, resolver, max_edit_distance=1)
    assert citation.verdict is CitationVerdict.ASR_CORRECTED

    strict = Citation(quote="所以价投的人是收不到学费的", locator=LOCATOR)
    verify_citation(strict, resolver, max_edit_distance=0)
    assert strict.verdict is CitationVerdict.NOT_VERBATIM


# ------------------------------------------------------------ 批量准入


def test_all_citations_dropped_forces_refusal():
    outcome = verify_citations(
        [Citation(quote="凭空捏造的内容", locator=LOCATOR)], resolver
    )
    assert outcome.accepted == []
    assert outcome.all_dropped is True
    assert outcome.dropped_reasons


def test_no_citations_at_all_is_also_all_dropped():
    """「结论无引用」与「引用全部无效」在准入上是同一个结果。"""
    outcome = verify_citations([], resolver)
    assert outcome.accepted == []
    assert outcome.all_dropped is True


def test_mixed_outcome_keeps_only_accepted():
    outcome = verify_citations(
        [
            Citation(quote="所以加投的人是收不到学费的", locator=LOCATOR),
            Citation(quote="编造的一句话", locator=LOCATOR),
        ],
        resolver,
    )
    assert len(outcome.accepted) == 1
    assert len(outcome.dropped) == 1
    assert outcome.all_dropped is False


def test_gate_is_deterministic():
    """同一输入重复判定结果必须完全一致（spec 5.4 的可测试性要求）。"""
    inputs = ["所以加投的人是收不到学费的", "凭空捏造", "所以加投的人是收不到学费滴", ""]

    def verdicts():
        return [
            verify_citation(Citation(quote=q, locator=LOCATOR), resolver).verdict for q in inputs
        ]

    first = verdicts()
    for _ in range(5):
        assert verdicts() == first


@pytest.mark.parametrize(
    "quote,expected",
    [
        ("所以加投的人是收不到学费的", CitationVerdict.VERBATIM),
        ("很多人一进来这个市场呢", CitationVerdict.VERBATIM),
        ("他就已经被这个投机的氛围给洗脑了", CitationVerdict.VERBATIM),
        ("不存在的句子", CitationVerdict.NOT_VERBATIM),
    ],
)
def test_verdict_table(quote, expected):
    citation = Citation(quote=quote, locator=LOCATOR)
    assert verify_citation(citation, resolver).verdict is expected
