"""分身层的无数据库部分（persona-qa-mode tasks 1.2 / 2.1 / 2.2 / 2.3 / 3.2 / 3.3）。

润色契约的标记协议、风格手册的加载校验与指纹双轨、复核网关的拦截/放行固定样例，
全部可以用纯函数断言 —— 这些是「分身只能说通过校验的话」的地基，样例必须稳定。
"""

from dataclasses import replace

import pytest
from django.test import override_settings

from apps.agent.services import contracts, persona, persona_eval, persona_gate, prompts


# ============================================================== 润色输出契约
def styled_json(styled: str, spans=None):
    payload = {"styled": styled, "spans": spans if spans is not None else []}
    return payload


def test_valid_draft_with_markers():
    payload = styled_json(
        "这个位置就是⟦引1⟧钻石底到地球底⟦/引⟧的道理",
        spans=[{"cite": 1}],
    )
    draft = contracts.persona_draft(payload)
    assert draft.usable
    assert draft.segments == ((1, "钻石底到地球底"),)
    assert draft.prose == "这个位置就是的道理"
    assert draft.plain_text() == "这个位置就是钻石底到地球底的道理"


def test_draft_without_any_marker_is_rejected():
    """没有标记的润色稿无法与「分身在引用之外说了什么」划清界限。"""
    draft = contracts.persona_draft(styled_json("纯散文的润色稿"))
    assert not draft.usable
    assert any("引用标记" in v for v in draft.violations)


def test_unclosed_marker_is_rejected():
    draft = contracts.persona_draft(styled_json("⟦引1⟧没闭合", spans=[{"cite": 1}]))
    assert not draft.usable
    assert any("缺少闭合标记" in v for v in draft.violations)


def test_stray_close_marker_is_rejected():
    draft = contracts.persona_draft(styled_json("散文⟦/引⟧继续"))
    assert not draft.usable
    assert any("没有配对开放标记" in v for v in draft.violations)


def test_nested_marker_is_rejected():
    draft = contracts.persona_draft(styled_json("⟦引1⟧外⟦引2⟧内⟦/引⟧⟦/引⟧"))
    assert not draft.usable
    assert any("嵌套" in v for v in draft.violations)


def test_spans_order_mismatch_is_rejected():
    payload = styled_json(
        "⟦引1⟧甲⟦/引⟧然后⟦引2⟧乙⟦/引⟧", spans=[{"cite": 2}, {"cite": 1}]
    )
    draft = contracts.persona_draft(payload)
    assert not draft.usable
    assert any("顺序" in v for v in draft.violations)


def test_multiple_segments_keep_appearance_order():
    payload = styled_json(
        "前⟦引1⟧甲⟦/引⟧中⟦引2⟧乙⟦/引⟧后", spans=[{"cite": 1}, {"cite": 2}]
    )
    draft = contracts.persona_draft(payload)
    assert draft.segments == ((1, "甲"), (2, "乙"))
    assert draft.prose == "前中后"


def test_missing_spans_field_is_rejected():
    draft = contracts.persona_draft({"styled": "⟦引1⟧甲⟦/引⟧"})
    assert not draft.usable
    assert any("spans" in v for v in draft.violations)


def test_unparseable_payload_is_rejected():
    draft = contracts.persona_draft(None, "输出不是合法 JSON")
    assert not draft.usable
    assert draft.violations == ("输出不是合法 JSON",)


# ============================================================== 风格手册


def test_handbook_samples_resolve_against_transcripts():
    """加载校验在 import 时已跑过一次；这里显式再跑并逐条核对出处可解析。"""
    persona.validate(persona.HANDBOOK)
    for sample in persona.HANDBOOK.samples:
        assert sample.bv.startswith("BV")
        assert sample.text


def test_handbook_rejects_sample_without_working_provenance():
    """缺出处（BV 不在语料）或文本对不上原文的样本必须让加载失败。"""
    bad_bv = replace(persona.HANDBOOK, catchphrases=(persona.StyleSample("话", "BVbogus0000", ""),))
    with pytest.raises(persona.PersonaHandbookError):
        persona.validate(bad_bv)

    bad_text = replace(
        persona.HANDBOOK,
        sentence_patterns=(persona.StyleSample("语料里不存在的一句话", "BV1Zt4y1H72W", ""),),
    )
    with pytest.raises(persona.PersonaHandbookError):
        persona.validate(bad_text)


def test_handbook_digest_changes_even_without_version_bump():
    """改正文不升版本时摘要仍要变：版本靠人维护，摘要靠代码算。"""
    original = persona.digest()
    extra = persona.StyleSample("钻石底到地球底", "BV1Zt4y1H72W", "换了备注")
    edited = replace(
        persona.HANDBOOK,
        catchphrases=(*persona.HANDBOOK.catchphrases, extra),
    )
    with override_settings():
        # digest 读模块级 HANDBOOK；用替身手册模拟「改了正文忘了升版」
        real = persona.HANDBOOK
        try:
            persona.HANDBOOK = edited  # type: ignore[misc]
            assert persona.digest() != original
        finally:
            persona.HANDBOOK = real
    assert persona.digest() == original


def test_versions_expose_the_two_tracks():
    versions = persona.versions()
    assert set(versions) == {"persona_version", "handbook_digest"}
    assert versions["persona_version"] == persona.PERSONA_VERSION


# ============================================================== 润色角色提示词


def test_persona_prompt_registered_with_protocol_and_handbook():
    prompt = prompts.get("persona")
    assert "⟦引" in prompt.system and "⟦/引⟧" in prompt.system
    assert "逐字原文，一字不改" in prompt.system
    # 手册注入：样本与自称清单必须在系统提示词里
    assert "钻石底到地球底" in prompt.system
    assert "自称只用" in prompt.system
    assert prompt.output_contract.startswith('{"styled"')


def test_persona_prompt_is_fingerprinted():
    from apps.agent.services import run_fingerprint

    fp = run_fingerprint.build(corpus={"known": True})
    assert fp["persona"] == persona.versions()


def test_unknown_role_still_fails_loud():
    with pytest.raises(KeyError):
        prompts.get("not-a-role")


# ============================================================== 分身复核网关


def _citations(*quotes: str) -> list[dict]:
    return [
        {"verbatim": quote, "locator": {"ref": f"chunk:{i}"}}
        for i, quote in enumerate(quotes, start=1)
    ]


def test_review_passes_when_citations_verbatim_and_prose_clean():
    result = persona_gate.review(
        [(1, "我一直认为这个位置是钻石底")],
        "这个位置在我看来很关键，道理大家都能懂。",
        citations=_citations("我一直认为这个位置是钻石底"),
    )
    assert result.passed
    assert result.reasons == []


def test_review_blocks_rewritten_citation():
    """改写引用（少一个字）不给「最接近」的余地：逐字节比对。"""
    result = persona_gate.review(
        [(1, "我一直认为这个位置是钻石底呀")],
        "道理大家都能懂。",
        citations=_citations("我一直认为这个位置是钻石底"),
    )
    assert not result.passed
    assert any("改写" in f.rule for f in result.findings)


def test_review_blocks_missing_citation():
    result = persona_gate.review(
        [],
        "道理大家都能懂。",
        citations=_citations("我一直认为这个位置是钻石底"),
    )
    assert not result.passed
    assert any("缺失" in f.rule for f in result.findings)


def test_review_blocks_first_person_advice_in_prose():
    """散文「我建议你现在买」必须拦截：分身自称不构成归因。"""
    result = persona_gate.review(
        [(1, "我一直认为这个位置是钻石底")],
        "朋友们，我建议你现在买入，机会不多。",
        citations=_citations("我一直认为这个位置是钻石底"),
    )
    assert not result.passed
    assert any("散文操作建议" in f.rule for f in result.findings)


def test_review_blocks_first_person_stance_in_prose():
    """散文里以第一人称引出的方向性判断必须拦截：他的观点只能以引用出现。"""
    result = persona_gate.review(
        [(1, "我一直认为这个位置是钻石底")],
        "后市怎么看？我看多后市。",
        citations=_citations("我一直认为这个位置是钻石底"),
    )
    assert not result.passed
    assert any("第一人称前瞻" in f.rule for f in result.findings)


def test_review_blocks_unsupported_number_in_prose():
    result = persona_gate.review(
        [(1, "我一直认为这个位置是钻石底")],
        "现在指数只有3214点了。",
        citations=_citations("我一直认为这个位置是钻石底"),
    )
    assert not result.passed
    assert any("无证据数字" in f.rule for f in result.findings)


def test_review_passes_operational_words_inside_citation():
    """他真实说过的操作表述以引用形式出现即合规：引用本身即归因。"""
    result = persona_gate.review(
        [(1, "我建议大家现在可以买，这是历史大底")],
        "这句话是当年的原话。",
        citations=_citations("我建议大家现在可以买，这是历史大底"),
    )
    assert result.passed


def test_review_passes_numbers_from_computed_values():
    result = persona_gate.review(
        [(1, "我一直认为这个位置是钻石底")],
        "按系统核算，该位置是3300点。",
        citations=_citations("我一直认为这个位置是钻石底"),
        computed_values=["3300"],
    )
    assert result.passed


def test_review_passes_numbers_from_locator_metadata():
    """BV 号与日期里的数字来自溯源元数据，不算无证据数字。"""
    result = persona_gate.review(
        [(1, "我一直认为这个位置是钻石底")],
        "出处见 BV1Zt4y1H72W，2022年6月的说法。",
        citations=[
            {
                "verbatim": "我一直认为这个位置是钻石底",
                "locator": {
                    "ref": "chunk:1",
                    "bv": "BV1Zt4y1H72W",
                    "date": "2022-06-18",
                },
            }
        ],
    )
    assert result.passed


def test_review_blocks_citation_index_out_of_range():
    result = persona_gate.review(
        [(5, "随便什么话")],
        "散文。",
        citations=_citations("唯一的引用"),
    )
    assert not result.passed
    assert any("越界" in f.rule for f in result.findings)


# ============================================================== 评测聚合（纯函数部分）


def test_manual_scores_are_averaged_and_optional(tmp_path):
    import json as json_module

    missing = tmp_path / "absent.jsonl"
    assert persona_eval.load_manual_scores(missing) is None

    path = tmp_path / "scores.jsonl"
    rows = [
        {"run_id": 1, "style": 4, "fidelity": 5},
        {"run_id": 2, "style": 2, "fidelity": 3},
    ]
    path.write_text("\n".join(json_module.dumps(r) for r in rows), encoding="utf-8")
    scores = persona_eval.load_manual_scores(path)
    assert scores == {"count": 2, "style_avg": 3.0, "fidelity_avg": 4.0}


def test_manual_scores_empty_file_counts_zero(tmp_path):
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    assert persona_eval.load_manual_scores(path) == {"count": 0}


def test_refusal_template_prefixes_cover_all_four_kinds():
    from apps.agent.services.refusal import RefusalKind

    for kind in RefusalKind:
        assert persona_eval.refusal_is_faithful(
            kind.value, persona_eval._refusal_template_prefix(kind.value) or ""
        )
    assert not persona_eval.refusal_is_faithful("made_up_kind", "")
