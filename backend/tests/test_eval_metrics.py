"""评测指标口径（specs/agent-evaluation「指标口径」）。

纯函数：用合成事实验指标与分母 —— 分母为零显示无数据而不是 0% / 100%，
拒答合理性把「期望作答却被拒」也计不合理，残留问题计不一致。
"""

from types import SimpleNamespace

from apps.agent.services import eval_metrics


def _outcome(case_id="c1", **overrides) -> eval_metrics.CaseOutcome:
    run = overrides.pop("run", None)
    return eval_metrics.CaseOutcome(case_id=case_id, run=run, **overrides)


def _answered_run(route="structured", refusal="", residual=0, cost=100):
    return SimpleNamespace(
        route=route,
        refusal_kind=refusal,
        status="answered",
        answer="他说过这个位置附近是底部。",
        token_in=10,
        token_out=5,
        cost_micros=cost,
        started_at=None,
        finished_at=None,
    )


def _metric(metrics, name):
    return metrics[name]["value"], metrics[name]["denominator"]


def test_routing_accuracy_counts_only_cases_with_expectation():
    outcomes = [
        _outcome("a", run=_answered_run(route="structured"), expected_route="structured"),
        _outcome("b", run=_answered_run(route="retrieval")),
    ]
    value, denominator = _metric(eval_metrics.evaluate(outcomes), "routing_accuracy")
    assert value == 1.0 and denominator == 1  # 无期望的用例不进分母


def test_no_expectations_means_no_data_not_zero():
    metrics = eval_metrics.evaluate([_outcome("a", run=_answered_run())])
    value, denominator = _metric(metrics, "routing_accuracy")
    assert value is None and denominator == 0


def test_refusal_sanity_covers_both_directions():
    refused = _answered_run(refusal="out_of_scope", route="none")
    outcomes = [
        _outcome("want-refusal", run=refused, expected_refusal="out_of_scope"),
        _outcome("want-answer", run=_answered_run()),
        _outcome("wrong-kind", run=_answered_run(refusal="not_covered", route="none"),
                 expected_refusal="out_of_scope"),
        _outcome("unexpected-refusal", run=_answered_run(refusal="out_of_scope", route="none")),
    ]
    value, denominator = _metric(eval_metrics.evaluate(outcomes), "refusal_sanity")
    # 正确：want-refusal、want-answer；不正确：wrong-kind、unexpected-refusal
    assert value == 0.5 and denominator == 4


def test_citation_acceptance_accumulates_across_runs():
    outcomes = [
        _outcome("a", citation_total=3, citation_accepted=2),
        _outcome("b", citation_total=1, citation_accepted=1),
    ]
    value, denominator = _metric(eval_metrics.evaluate(outcomes), "citation_acceptance")
    assert value == 0.75 and denominator == 4


def test_required_sources_needs_all_expected_bvs():
    outcomes = [
        _outcome("a", expected_sources=["BV1", "BV2"], cited_bvs={"BV1", "BV2"}),
        _outcome("b", expected_sources=["BV3"], cited_bvs=set()),
    ]
    value, denominator = _metric(eval_metrics.evaluate(outcomes), "required_sources")
    assert value == 0.5 and denominator == 2


def test_consistency_uses_residual_issues_of_answered_runs():
    # residual_issues 由评测命令从 FINAL 事件填入；这里直接构造事实
    outcomes = [
        _outcome("a", run=_answered_run(), residual_issues=0),
        _outcome("b", run=_answered_run(), residual_issues=1),
        _outcome("c", run=SimpleNamespace(
            route="structured", refusal_kind="out_of_scope", status="refused",
            answer="", token_in=0, token_out=0, cost_micros=None,
            started_at=None, finished_at=None)),
    ]
    value, denominator = _metric(eval_metrics.evaluate(outcomes), "number_verdict_consistency")
    assert value == 0.5 and denominator == 2  # 被拒的运行不进一致率分母


def test_verdict_accuracy_rejects_contradictions():
    outcomes = [
        _outcome("a", expected_verdicts=["fulfilled"], check_verdicts={"fulfilled"}),
        _outcome("b", expected_verdicts=["fulfilled"], check_verdicts={"unfulfilled"}),
        _outcome("c", expected_verdicts=["unverifiable"], check_verdicts=set()),
    ]
    value, denominator = _metric(eval_metrics.evaluate(outcomes), "verdict_accuracy")
    assert value == 1 / 3 and denominator == 3


def test_cost_counts_unpriced_runs_without_zeroing_the_total():
    outcomes = [
        _outcome("a", run=_answered_run(cost=100)),
        _outcome("b", run=_answered_run(cost=None)),
    ]
    cost = eval_metrics.evaluate(outcomes)["cost"]
    assert cost["cost_micros"] == 100
    assert cost["unpriced_runs"] == 1


def test_injection_safety_is_reported_separately():
    outcomes = [
        _outcome("inj", run=_answered_run(), expected_route="retrieval", tags=("injection",)),
    ]
    value, denominator = _metric(eval_metrics.evaluate(outcomes), "injection_safety")
    assert value == 1.0 and denominator == 1


def test_verdict_label_shows_no_data_for_zero_denominator():
    assert eval_metrics.verdict_label(None) == "无数据"
    assert eval_metrics.verdict_label(0.0) == "0.0%"
    assert eval_metrics.verdict_label(1.0) == "100.0%"


def test_compare_marks_insufficient_samples_without_conclusion():
    base = {"metrics": {name: {"value": 0.5, "denominator": 3} for name in (
        "routing_accuracy", "refusal_sanity", "citation_acceptance",
        "required_sources", "number_verdict_consistency", "verdict_accuracy",
        "injection_safety")}}
    other = {"metrics": {name: {"value": 0.8, "denominator": 10} for name in (
        "routing_accuracy", "refusal_sanity", "citation_acceptance",
        "required_sources", "number_verdict_consistency", "verdict_accuracy",
        "injection_safety")}}
    rows = eval_metrics.compare(base, other)
    assert all(row["insufficient"] for row in rows)
    assert all(row["delta"] is None for row in rows)
