"""金标评测（task 3.9，specs/gold-evaluation「评测命令与指标」）。

与 scripts/eval-gold.ts 逐行对应：claim 级精确率 / 召回率，方向、标的、点位、
回顾标记的字段级混淆矩阵。评测不需要模型凭据。
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .types import Call

__all__ = [
    "EvalReport",
    "GoldAnnotation",
    "GoldClaim",
    "evaluate",
    "load_gold_annotations",
    "overlap_ratio",
]


@dataclass(frozen=True)
class GoldClaim:
    quote: str
    subject: str | None = None
    direction: str | None = None
    index_level: int | float | None = None
    is_recap: bool | None = None
    condition: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class GoldAnnotation:
    bv: str
    date: str
    title: str
    annotated: bool
    claims: list[GoldClaim]


@dataclass
class FieldStats:
    compared: int = 0
    correct: int = 0
    accuracy: float | None = None
    matrix: dict[str, int] | None = None

    def to_ts(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "compared": self.compared,
            "correct": self.correct,
            "accuracy": self.accuracy,
        }
        if self.matrix is not None:
            out["matrix"] = self.matrix
        return out


@dataclass
class EvalReport:
    generated_at: str
    prompt_version: str
    videos: int
    gold_claims: int
    predicted_claims: int
    matched: int
    precision: float | None
    recall: float | None
    annotation_errors: list[dict]
    fields: dict[str, FieldStats]
    misses: list[dict]
    hallucinations: list[dict]

    def to_ts(self) -> dict[str, Any]:
        return {
            "generatedAt": self.generated_at,
            "promptVersion": self.prompt_version,
            "videos": self.videos,
            "goldClaims": self.gold_claims,
            "predictedClaims": self.predicted_claims,
            "matched": self.matched,
            "precision": self.precision,
            "recall": self.recall,
            "annotationErrors": self.annotation_errors,
            "fields": {name: stats.to_ts() for name, stats in self.fields.items()},
            "misses": self.misses,
            "hallucinations": self.hallucinations,
        }


def overlap_ratio(a_start: int, a_end: int, b_start: int, b_end: int) -> float:
    """两个引用片段的重叠占较短者比例。"""
    inter = min(a_end, b_end) - max(a_start, b_start)
    shorter = min(a_end - a_start, b_end - b_start)
    if shorter <= 0:
        return 0.0
    return inter / shorter if inter > 0 else 0.0


def _field_stats(pairs: list[tuple[Any, Any]]) -> FieldStats:
    matrix: dict[str, int] = {}
    correct = 0
    for gold, pred in pairs:
        key = f"{_key_of(gold)}→{_key_of(pred)}"
        matrix[key] = matrix.get(key, 0) + 1
        if _equal(gold, pred):
            correct += 1
    return FieldStats(
        compared=len(pairs),
        correct=correct,
        accuracy=round(correct / len(pairs) * 100, 1) if pairs else None,
        matrix=matrix,
    )


def _key_of(value: Any) -> str:
    # TS String(true/false) 小写；Python str(True) 是 "True"
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "null" if value is None else str(value)


def _equal(gold: Any, pred: Any) -> bool:
    # indexLevel 走数值比较（JSON 侧 3000 与 3000.0 是同一个数）
    numeric = (int, float)
    if (
        isinstance(gold, numeric) and not isinstance(gold, bool)
        and isinstance(pred, numeric) and not isinstance(pred, bool)
    ):
        return float(gold) == float(pred)
    if isinstance(gold, bool) or isinstance(pred, bool):
        return bool(gold) == bool(pred)
    return gold == pred


def evaluate(
    annotations: list[GoldAnnotation],
    predicted_by_bv: dict[str, list[Call]],
    transcripts_by_bv: dict[str, str],
    generated_at: str,
    *,
    prompt_version: str,
) -> EvalReport:
    from .alignment import align_quote, normalize_transcript

    gold_claims = 0
    predicted_claims = 0
    matched = 0
    annotation_errors: list[dict] = []
    misses: list[dict] = []
    hallucinations: list[dict] = []
    dir_pairs: list[tuple] = []
    sub_pairs: list[tuple] = []
    lvl_pairs: list[tuple] = []
    recap_pairs: list[tuple] = []

    for ann in annotations:
        raw_text = transcripts_by_bv.get(ann.bv)
        if raw_text is None:
            for claim in ann.claims:
                annotation_errors.append({"bv": ann.bv, "quote": claim.quote, "reason": "转录缺失"})
            continue
        text = normalize_transcript(raw_text)
        gold_spans = []
        for claim in ann.claims:
            span = align_quote(text, claim.quote)
            if span is not None:
                gold_spans.append((claim, span))
            else:
                annotation_errors.append(
                    {"bv": ann.bv, "quote": claim.quote, "reason": "金标引用无法对齐到转录"}
                )
        gold_claims += len(ann.claims)
        preds = predicted_by_bv.get(ann.bv, [])
        predicted_claims += len(preds)
        pred_spans = []
        for call in preds:
            start = call.quote_start if call.quote_start is not None else text.find(call.quote)
            pred_spans.append((call, start, (call.quote_start or 0) + len(call.quote)))

        candidate_pairs: list[tuple[int, int, float]] = []
        for gi, (_gold_claim, gold_span) in enumerate(gold_spans):
            for pi, (_pred, p_start, p_end) in enumerate(pred_spans):
                ratio = overlap_ratio(gold_span.start, gold_span.end, p_start, p_end)
                if ratio >= 0.5:
                    candidate_pairs.append((gi, pi, ratio))
        candidate_pairs.sort(key=lambda pair: -pair[2])
        gold_taken: set[int] = set()
        pred_taken: set[int] = set()
        for gi, pi, _ratio in candidate_pairs:
            if gi in gold_taken or pi in pred_taken:
                continue
            gold_taken.add(gi)
            pred_taken.add(pi)
            matched += 1
            gold_claim = gold_spans[gi][0]
            pred = pred_spans[pi][0]
            dir_pairs.append((gold_claim.direction, pred.direction.value))
            sub_pairs.append((gold_claim.subject, pred.subject.value))
            lvl_pairs.append((gold_claim.index_level, pred.index_level))
            recap_pairs.append((gold_claim.is_recap or False, pred.is_recap))
        for gi, _missed in enumerate(gold_spans):
            if gi not in gold_taken:
                misses.append({"bv": ann.bv, "quote": gold_claim.quote})
        for pi, (pred, _start, _end) in enumerate(pred_spans):
            if pi not in pred_taken:
                hallucinations.append({"bv": ann.bv, "quote": pred.quote})

    def _pct(part: int, total: int) -> float | None:
        return round(part / total * 100, 1) if total else None

    return EvalReport(
        generated_at=generated_at,
        prompt_version=prompt_version,
        videos=len(annotations),
        gold_claims=gold_claims,
        predicted_claims=predicted_claims,
        matched=matched,
        precision=_pct(matched, predicted_claims),
        recall=_pct(matched, gold_claims),
        annotation_errors=annotation_errors,
        fields={
            "direction": _field_stats(dir_pairs),
            "subject": _field_stats(sub_pairs),
            "indexLevel": _field_stats(lvl_pairs),
            "isRecap": _field_stats(recap_pairs),
        },
        misses=misses,
        hallucinations=hallucinations,
    )


def load_gold_annotations(gold_dir: Path) -> list[GoldAnnotation]:
    templates = Path(gold_dir) / "templates"
    if not templates.is_dir():
        return []
    annotations: list[GoldAnnotation] = []
    for path in sorted(templates.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("annotated") is not True:
            continue
        annotations.append(
            GoldAnnotation(
                bv=data["bv"],
                date=data["date"],
                title=data["title"],
                annotated=True,
                claims=[
                    GoldClaim(
                        quote=claim["quote"],
                        subject=claim.get("subject"),
                        direction=claim.get("direction"),
                        index_level=claim.get("indexLevel"),
                        is_recap=claim.get("isRecap"),
                        condition=claim.get("condition"),
                        note=claim.get("note"),
                    )
                    for claim in data.get("claims", [])
                ],
            )
        )
    return annotations
