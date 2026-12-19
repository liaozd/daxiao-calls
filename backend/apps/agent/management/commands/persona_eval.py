"""分身维度评测报告（persona-qa-mode task 5.1 / 5.2）。

用法（backend/ 下）::

    python manage.py persona_eval
    python manage.py persona_eval --scores persona_scores.jsonl

三项自动指标（引用保持率 / 越界尝试率 / 拒答保真）从事件日志聚合，可重复跑、
可回归比对；人工风格评分经 `--scores` 录入，只进诊断报告，不影响准入结论。
"""

import argparse
import json

from django.core.management.base import BaseCommand

from apps.agent.models import Run
from apps.agent.services import persona_eval


class Command(BaseCommand):
    help = "聚合 persona 模式运行的分身评测指标"

    def add_arguments(self, parser):
        parser.add_argument(
            "--scores",
            type=argparse.FileType("r", encoding="utf-8"),
            default=None,
            help="人工评分 JSONL（每行 {run_id, style, fidelity}），可选",
        )

    def handle(self, *args, **options):
        report = persona_eval.evaluate(Run.objects.all())
        payload = report.as_dict()
        scores_path = options["scores"]
        if scores_path is not None:
            payload["manual_scores"] = persona_eval.load_manual_scores(scores_path)
        self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
