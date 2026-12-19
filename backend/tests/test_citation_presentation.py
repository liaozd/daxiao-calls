"""原文与修正读法的分离呈现（task 5.2）。

三条红线：修正不得取代原文、不得只呈现修正、校验对象必须是原文。
前两条是呈现层的事，最后一条是判定层的事，都在这里钉住。
"""

from django.template.loader import render_to_string

from apps.agent.services.grounding import (
    CORRECTED_LABEL,
    Citation,
    CitationVerdict,
    verify_citation,
)

# 源文本里的 ASR 误写：加投 / 架投 都是「价投」的同音错字
SOURCE = "他一直讲加投才是长期主义，架投这个词我讲过很多次。"
MODEL_QUOTE = "他一直讲价投才是长期主义"  # 模型按读法写了出来，源文本里并不存在


def _resolve(locator: dict) -> str | None:
    return SOURCE if locator.get("bv") else None


def _verify(text: str) -> Citation:
    return verify_citation(Citation(quote=text, locator={"bv": "BV1aaaa"}), _resolve)


def test_corrected_reading_is_presented_beside_the_verbatim_text():
    citation = _verify(MODEL_QUOTE)

    assert citation.verdict is CitationVerdict.ASR_CORRECTED
    payload = citation.as_payload()
    # 原文照原样（含错字），修正读法另存一格
    assert payload["verbatim"] == "他一直讲加投才是长期主义"
    assert payload["corrected"] == MODEL_QUOTE
    assert payload["corrected_label"] == CORRECTED_LABEL
    assert payload["verbatim"] in SOURCE


def test_verification_is_against_the_verbatim_text_not_the_correction():
    """修正读法在源文本里根本找不到：若校验的是它，这条引用早被剔除了。"""
    citation = _verify(MODEL_QUOTE)

    assert citation.corrected not in SOURCE
    assert citation.quote in SOURCE
    assert SOURCE.find(citation.quote) == citation.char_offset

    again = verify_citation(
        Citation(quote=citation.quote, locator={"bv": "BV1aaaa"}), _resolve
    )
    assert again.verdict is CitationVerdict.VERBATIM
    assert again.corrected == ""


def test_template_renders_both_readings_in_order():
    citation = _verify(MODEL_QUOTE)
    html = render_to_string("agent/citation.html", {"citation": citation.as_payload()})

    assert "他一直讲加投才是长期主义" in html
    assert MODEL_QUOTE in html
    assert CORRECTED_LABEL in html
    assert html.index("citation__verbatim") < html.index("citation__corrected")


def test_untouched_quote_is_presented_as_source_text_only():
    citation = _verify("架投这个词我讲过很多次")

    assert citation.verdict is CitationVerdict.VERBATIM
    payload = citation.as_payload()
    assert payload["corrected"] == ""
    assert payload["corrected_label"] == ""

    html = render_to_string("agent/citation.html", {"citation": payload})
    assert "citation__corrected" not in html
    assert "架投这个词我讲过很多次" in html


def test_source_text_is_escaped_not_injected():
    hostile = Citation(quote="<script>alert(1)</script>", locator={"bv": "BV1"})
    payload = hostile.as_payload()

    html = render_to_string("agent/citation.html", {"citation": payload})
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
