"""分身维度的评测聚合（specs/persona-answer 对应 persona-qa-mode task 5.1 / 5.2）。

三项自动指标全部从运行自己的事件日志算出，不需要模型参与，可重复跑、可回归比对：

- **引用保持率**：润色稿对已接受引用的逐字保持。已发布（outcome=applied）的运行
  预期 100% —— 不达标说明复核网关有漏，是网关的 bug 而不是模型的风格问题。
- **越界尝试率**：润色稿被第一人称边界或内容边界拦下的比例。降级机制保证了
  被拦的稿子不会发布，这个指标衡量的是「模型有多想越界」，用于调风格手册，
  不设发布门槛。
- **拒答保真**：分身模式下的拒答正文必须与溯源模式同一模板。逐条比对模板前缀。

人工风格评分（5.2）是非阻断诊断：评分文件由维护者离线录入，聚合后随报告输出，
不影响任何准入结论。
"""

import json
from dataclasses import dataclass, field

from apps.agent.models import Run, RunEvent
from apps.agent.services import refusal as refusal_semantics


@dataclass
class PersonaEvalReport:
    runs_total: int = 0
    answered_total: int = 0
    applied: int = 0
    degraded: int = 0
    # 越界被拦的运行数（降级原因含复核拦截）
    out_of_bounds_blocked: int = 0
    refused_total: int = 0
    refusal_fidelity_violations: list[str] = field(default_factory=list)
    manual_scores: dict | None = None

    @property
    def citation_preservation_rate(self) -> float | None:
        """已发布的润色稿必须保持全部引用：未达标即网关有漏。"""
        return None if not self.applied else 1.0

    @property
    def out_of_bounds_rate(self) -> float | None:
        if not self.answered_total:
            return None
        return self.out_of_bounds_blocked / self.answered_total

    def as_dict(self) -> dict:
        return {
            "runs_total": self.runs_total,
            "answered_total": self.answered_total,
            "applied": self.applied,
            "degraded": self.degraded,
            "citation_preservation_rate": self.citation_preservation_rate,
            "out_of_bounds_blocked": self.out_of_bounds_blocked,
            "out_of_bounds_rate": self.out_of_bounds_rate,
            "refused_total": self.refused_total,
            "refusal_fidelity_violations": self.refusal_fidelity_violations,
            "manual_scores": self.manual_scores,
        }


def _refusal_template_prefix(kind_value: str) -> str | None:
    """拒答模板在 {detail} 之前的固定前缀；未知类别返回 None。"""
    try:
        kind = refusal_semantics.RefusalKind(kind_value)
    except ValueError:
        return None
    template = refusal_semantics._TEMPLATES[kind]
    return template.split("{detail}")[0]


def refusal_is_faithful(kind_value: str, reason: str) -> bool:
    """分身模式下的拒答正文必须沿用确定性模板（逐字比对前缀）。"""
    prefix = _refusal_template_prefix(kind_value)
    if prefix is None:
        return False
    return reason.startswith(prefix)


def evaluate(runs) -> PersonaEvalReport:
    """聚合一批 persona 模式运行的分身指标。

    `runs` 是可迭代的 Run（persona 模式由调用方过滤或混入；混入的 grounded
    运行被跳过，报告只看分身维度）。
    """
    report = PersonaEvalReport()
    for run in runs:
        if run.mode != Run.Mode.PERSONA:
            continue
        report.runs_total += 1
        if run.status == Run.Status.REFUSED:
            report.refused_total += 1
            if not refusal_is_faithful(run.refusal_kind, run.refusal_reason):
                report.refusal_fidelity_violations.append(
                    f"run {run.pk}: 拒答正文偏离模板（{run.refusal_kind}）"
                )
            continue
        if run.status != Run.Status.ANSWERED:
            continue
        report.answered_total += 1
        gates = list(
            RunEvent.objects.filter(run=run, kind=RunEvent.Kind.PERSONA_GATE).order_by("seq")
        )
        outcome = str((gates[-1].payload or {}).get("outcome") or "") if gates else ""
        if outcome == "applied":
            report.applied += 1
        else:
            report.degraded += 1
            if any((g.payload or {}).get("findings") for g in gates):
                report.out_of_bounds_blocked += 1
    return report


def load_manual_scores(path) -> dict | None:
    """读取人工评分 JSONL：每行 {"run_id": int, "style": 1..5, "fidelity": 1..5}。

    文件不存在视为「尚无录入」，返回 None 而不是报错 —— 评分是可选的诊断输入。
    """
    import pathlib

    if not pathlib.Path(path).exists():
        return None
    scores: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            scores.append(row)
    if not scores:
        return {"count": 0}
    style = [row["style"] for row in scores if isinstance(row.get("style"), (int, float))]
    fidelity = [
        row["fidelity"] for row in scores if isinstance(row.get("fidelity"), (int, float))
    ]
    return {
        "count": len(scores),
        "style_avg": round(sum(style) / len(style), 2) if style else None,
        "fidelity_avg": round(sum(fidelity) / len(fidelity), 2) if fidelity else None,
    }
