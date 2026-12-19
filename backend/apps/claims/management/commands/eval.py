"""金标评测命令（task 3.9）。

    manage.py eval [--out data/eval-report.json]

将当前已发布观点与金标对齐，输出 claim 级精确率 / 召回率与字段混淆矩阵；
不需要 LLM 凭据。金标标注未完成时阻断并说明路径（specs/gold-evaluation）。
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.claims.constants import EXTRACTION_PROMPT_VERSION
from apps.claims.gold_eval import evaluate, load_gold_annotations
from apps.claims.pipeline import _call_from_row, load_transcripts, published_claims


class Command(BaseCommand):
    help = "对照金标评测抽取质量（claim 级 P/R + 字段混淆矩阵，无需凭据）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--out", type=Path, default=None, help="把报告写入指定文件（默认只打印摘要）"
        )

    def handle(self, *args, **options):
        annotations = load_gold_annotations(settings.GOLD_DIR)
        if not annotations:
            raise CommandError(
                "阻断：金标标注未完成（data/gold/templates 中没有 annotated:true 的文件）。\n"
                "       先运行 manage.py gold 生成清单，人工标注后再评测；"
                "全量重抽以金标评测为门槛。"
            )
        calls = [_call_from_row(row) for row in published_claims()]
        predicted_by_bv: dict[str, list] = {}
        for call in calls:
            predicted_by_bv.setdefault(call.bv, []).append(call)
        transcripts = {v.bv: v.text for v in load_transcripts(settings.TRANSCRIPTS_DIR)}

        report = evaluate(
            annotations,
            predicted_by_bv,
            transcripts,
            datetime.now(UTC).isoformat(),
            prompt_version=EXTRACTION_PROMPT_VERSION,
        )
        payload = report.to_ts()
        if options["out"]:
            out_path = Path(options["out"])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self.stdout.write(
            f"[eval] videos={payload['videos']} gold={payload['goldClaims']} "
            f"pred={payload['predictedClaims']} matched={payload['matched']} "
            f"precision={payload['precision'] or 0}% recall={payload['recall'] or 0}%"
        )
        for name, stats in payload["fields"].items():
            accuracy = f" ({stats['accuracy']}%)" if stats["accuracy"] is not None else ""
            self.stdout.write(f"[eval] {name}: {stats['correct']}/{stats['compared']}{accuracy}")
        if payload["annotationErrors"]:
            self.stdout.write(
                self.style.WARNING(
                    f"金标对齐失败 {len(payload['annotationErrors'])} 条，"
                    "请检查标注引用是否逐字来自转录。"
                )
            )
        self.stdout.write(
            f"[eval] 漏抽 {len(payload['misses'])}，疑似幻觉 {len(payload['hallucinations'])}"
            + (f"；报告已写入 {options['out']}" if options["out"] else "")
        )
