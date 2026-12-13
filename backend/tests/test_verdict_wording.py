"""裁定措辞网关（specs/evidence-judgment「裁定措辞一致」）。

纯函数：固定样例稳定断言，不连库。误报的代价只是一次修订或一条标注，
但误报本身仍要控制 —— 词表封闭、中性短语先掩蔽，都是为此。
"""

from apps.agent.services import verdict_wording


def test_unsupported_fulfilled_claim_is_flagged():
    answer = "所以说他当时说对了，这个判断后来应验了。"
    result = verdict_wording.check(answer, [{"verdict": "unfulfilled"}])
    assert not result.consistent
    polarities = {finding.polarity for finding in result.findings}
    assert polarities == {"fulfilled"}
    # 报告的位置指向原文
    assert answer[result.findings[0].position :].startswith("说对了")


def test_unsupported_unfulfilled_claim_is_flagged():
    result = verdict_wording.check("他这一判断落空了", [{"verdict": "fulfilled"}])
    assert not result.consistent
    assert {finding.polarity for finding in result.findings} == {"unfulfilled"}


def test_supported_polarity_passes():
    result = verdict_wording.check("他当时说对了", [{"verdict": "fulfilled"}])
    assert result.consistent


def test_immature_supports_neither_polarity():
    """尚未到期既不是兑现也不是落空：两种极性的断言都要拦。"""
    verdicts = [{"verdict": "immature"}]
    assert not verdict_wording.check("他说对了", verdicts).consistent
    assert not verdict_wording.check("他彻底落空了", verdicts).consistent


def test_immature_answer_with_neutral_phrasing_passes():
    """「尚未兑现」说的是未到期的事：掩蔽后不误报。"""
    result = verdict_wording.check("这个点位尚未兑现，窗口还没走完", [{"verdict": "immature"}])
    assert result.consistent


def test_words_outside_the_vocabulary_do_not_misfire():
    """词表封闭：词表外的评价性或相近措辞不触发。"""
    assert verdict_wording.check("他坚持自己的看法", [{"verdict": "immature"}]).consistent
    assert verdict_wording.check("这个点位在三千三附近", []).consistent


def test_no_verdicts_means_any_polarity_word_is_unsupported():
    result = verdict_wording.check("他说对了", [])
    assert not result.consistent


def test_empty_answer_is_consistent():
    assert verdict_wording.check("", [{"verdict": "fulfilled"}]).consistent


def test_payload_shape():
    result = verdict_wording.check("他说对了", [])
    payload = result.as_payload()
    assert payload["consistent"] is False
    assert payload["findings"][0]["word"] == "说对了"
    assert payload["findings"][0]["polarity"] == "fulfilled"
