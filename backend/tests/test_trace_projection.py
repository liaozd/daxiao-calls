"""轨迹投影（specs/execution-visualization）。

投影是纯函数：不连库，用合成事件行验结构 —— 修订成环、失败后的未执行、
无断言跳过核对、回放时间表的间隔压缩，都在这里钉死。
"""

from datetime import timedelta

from django.utils import timezone

from apps.agent.services import trace


class Row:
    """RunEvent 的最小替身：trace 只读 stage / kind / payload / seq / created_at。"""

    def __init__(self, seq, stage, kind, payload=None, at=None):
        self.seq = seq
        self.stage = stage
        self.kind = kind
        self.payload = payload or {}
        self.created_at = at or timezone.now()


def _full_run_rows(*, persona=False, revise=False, fail_stage=None):
    """一条合成运行的事件序列：六阶段（可选分身 / 修订 / 中途失败）。

    阶段事件带 attempt：修订后第二轮 answerer/gate/verifier 的轮次是 2。
    """
    rows = []
    seq = 0
    stages = ["router", "specialist", "adjudicate", "answerer", "gate", "verifier"]
    if persona:
        stages.append("persona")

    attempt = 1
    index = 0
    while index < len(stages):
        stage = stages[index]
        if fail_stage == stage:
            rows.append(Row(seq, stage, "stage_start", {"attempt": attempt}))
            seq += 1
            rows.append(Row(seq, stage, "stage_end", {"error_type": "RuntimeError"}))
            seq += 1
            rows.append(Row(seq, "router", "final", {"outcome": "failed"}))
            return rows
        rows.append(Row(seq, stage, "stage_start", {"stage": stage, "attempt": attempt}))
        seq += 1
        end_payload = {"attempt": attempt}
        if stage == "router":
            end_payload |= {"route": "structured", "reason": "含点位", "deterministic": True}
        if stage == "gate":
            end_payload |= {"verdicts": ["verbatim"], "accepted": 1, "dropped": 0, "citations": 1}
        rows.append(Row(seq, stage, "stage_end", end_payload))
        seq += 1
        if stage == "verifier" and revise and attempt == 1:
            rows.append(
                Row(seq, "answerer", "revision",
                    {"attempt": 2, "triggers": [{"kind": "verdict_wording", "detail": "不一致"}]})
            )
            seq += 1
            # 回边：answerer/gate/verifier 再经过一次
            stages = [*stages[: index + 1], "answerer", "gate", "verifier", *stages[index + 1 :]]
            attempt = 2
        index += 1
    rows.append(
        Row(seq, "verifier", "final", {"outcome": "answered", "revisions": 1 if revise else 0})
    )
    return rows


def _stages(view):
    return {stage["key"]: stage for stage in view["stages"]}


def test_revision_forms_a_loop_in_both_views():
    rows = _full_run_rows(revise=True)
    view = trace.trace_view(_finished_run(), events=rows)

    answerer = _stages(view)["answerer"]
    assert answerer["status"] == "done" and answerer["attempts"] == 2
    # 聚合视图不带环线数据时至少要带次数；展开视图按实际经过排列
    attempts = [unit["attempt"] for unit in view["expanded"] if unit["stage"] == "answerer"]
    assert attempts == [1, 2]
    gate_units = [unit["stage"] for unit in view["expanded"]]
    assert gate_units.count("gate") == 2


def _finished_run(status="answered", mode="grounded", refusal=""):
    from types import SimpleNamespace

    return SimpleNamespace(status=status, mode=mode, refusal_kind=refusal)


def test_failure_marks_later_stages_skipped_not_pending():
    rows = _full_run_rows(fail_stage="gate")
    view = trace.trace_view(_finished_run(status="failed"), events=rows)

    stages = _stages(view)
    assert stages["gate"]["status"] == "failed"
    assert stages["verifier"]["status"] == "skipped"
    assert stages["router"]["status"] == "done"


def test_mid_run_stage_is_active():
    """until 截在作答中：开着没关的阶段显示进行中，其后是排队中。"""
    rows = _full_run_rows()
    # 截到 answerer 的 stage_start：其后（含 final）全部不可见
    answerer_start = next(
        row for row in rows if row.stage == "answerer" and row.kind == "stage_start"
    )
    cut = [row for row in rows if row.seq <= answerer_start.seq]
    view = trace.trace_view(_finished_run(status="running"), events=cut)

    stages = _stages(view)
    assert stages["answerer"]["status"] == "active"
    assert stages["gate"]["status"] == "pending"
    assert view["finished"] is False


def test_persona_node_only_for_persona_mode():
    rows = _full_run_rows(persona=True)
    grounded = trace.trace_view(_finished_run(mode="grounded"), events=rows)
    assert "persona" not in _stages(grounded)

    persona = trace.trace_view(_finished_run(mode="persona"), events=rows)
    assert "persona" in _stages(persona)
    assert _stages(persona)["persona"]["status"] == "done"


def test_refused_run_marks_rest_skipped():
    # 路由就拒答：只有 router 一对阶段 + 拒答 + final
    refused_rows = [
        Row(0, "router", "stage_start"),
        Row(1, "router", "stage_end", {"route": "none"}),
        Row(2, "router", "refusal", {"kind": "out_of_scope", "detail": "越界"}),
        Row(3, "router", "final", {"outcome": "refused", "refusal_kind": "out_of_scope"}),
    ]
    view = trace.trace_view(
        _finished_run(status="refused", refusal="out_of_scope"), events=refused_rows
    )
    stages = _stages(view)
    assert stages["router"]["status"] == "done"
    assert stages["specialist"]["status"] == "skipped"
    assert stages["verifier"]["status"] == "skipped"


def test_decisions_cover_seven_kinds():
    rows = _full_run_rows(persona=True, revise=True)
    rows += [
        Row(100, "specialist", "tool_call", {"tool": "search_corpus", "args": {"query": "q"}}),
        Row(101, "specialist", "tool_denied", {"tool": "query_market", "reason": "无权"}),
        Row(102, "adjudicate", "claim_frame",
            {"quote": "原话", "level": 3300, "framed_by": "rule"}),
        Row(103, "adjudicate", "check", {"claim": "原话", "kind": "level", "level": 3300,
                                          "verdict": "fulfilled", "windows": []}),
        Row(104, "gate", "citation", {"verbatim": "原话", "verdict": "verbatim", "locator": {}}),
        Row(105, "router", "refusal", {"kind": "out_of_scope", "detail": "越界"}),
        Row(106, "persona", "persona_gate", {"outcome": "applied"}),
    ]
    view = trace.trace_view(_finished_run(mode="persona"), events=rows)
    kinds = {card["kind"] for card in view["decisions"]}
    assert kinds == {"route", "tool", "citations", "check", "revision", "refusal", "persona"}


def test_timeline_skips_stage_boundaries_but_keeps_everything_else():
    rows = _full_run_rows(revise=True)
    rows.append(Row(90, "specialist", "tool_call", {"tool": "search_corpus", "args": {}}))
    view = trace.trace_view(_finished_run(), events=rows)
    kinds = [item["kind"] for item in view["timeline"]]
    assert "stage_start" not in kinds and "stage_end" not in kinds
    assert "revision" in kinds and "tool_call" in kinds
    # 修订事件在时间线上按序号排列
    seqs = [item["seq"] for item in view["timeline"]]
    assert seqs == sorted(seqs)


def test_costs_take_last_stage_end_per_stage():
    at = timezone.now()
    rows = [
        Row(0, "answerer", "stage_end",
            {"cost": {"token_in": 20, "token_out": 10, "cost_micros": 100, "calls": 1,
                      "unknown_cost_calls": 0, "cost_is_partial": False, "by_purpose": {}}},
            at=at),
        Row(1, "answerer", "stage_end",
            {"cost": {"token_in": 40, "token_out": 20, "cost_micros": 200, "calls": 2,
                      "unknown_cost_calls": 0, "cost_is_partial": False, "by_purpose": {}},
             "budget": {"requests_used": 2, "max_requests": 6}},
            at=at),
        Row(2, "verifier", "stage_end",
            {"cost": {"token_in": 5, "token_out": 2, "cost_micros": 10, "calls": 1,
                      "unknown_cost_calls": 0, "cost_is_partial": False, "by_purpose": {}}},
            at=at),
    ]
    view = trace.trace_view(_finished_run(), events=rows)
    costs = view["costs"]
    answerer = next(item for item in costs["per_stage"] if item["stage"] == "answerer")
    assert answerer["cost"]["token_in"] == 40  # 最后一次，不是相加
    assert answerer["budget"]["requests_used"] == 2
    assert costs["total"]["token_in"] == 45


def test_replay_plan_compresses_long_gaps_and_keeps_minimum_step():
    at = timezone.now()
    rows = [
        Row(0, "gate", "citation", {}, at=at),
        Row(1, "gate", "citation", {}, at=at + timedelta(milliseconds=10)),  # 太快 → 下限
        Row(2, "verifier", "final", {}, at=at + timedelta(seconds=30)),      # 太慢 → 上限
    ]
    view = trace.trace_view(_finished_run(), events=rows)
    plan = view["replay_plan"]
    assert plan[0]["ms"] == trace.REPLAY_MIN_MS
    assert plan[1]["ms"] == trace.REPLAY_MIN_MS
    assert plan[2]["ms"] == trace.REPLAY_MAX_MS


def test_empty_events_render_explained_empty_state():
    view = trace.trace_view(_finished_run(), events=[])
    assert view["has_events"] is False
    assert view["timeline"] == [] and view["decisions"] == []
    # 拓扑仍然完整：早于留痕的运行也画得出阶段位置
    assert len(view["stages"]) == 6
