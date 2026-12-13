"""评测命令（specs/agent-evaluation「评测运行」「版本对比」）。

同步真实执行：每条用例一次完整运行（与普通提问同一编排与准入，origin=eval），
单条异常计失败并继续；未配置模型凭据时明确报错退出，不产出任何评分。
指标全部从事件日志计算（services/eval_metrics）。
"""

import json
from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.agent.models import Run, RunEvalScore
from apps.agent.services import eval_metrics, graph, llm, tools
from apps.agent.services.eval_set import DEFAULT_EVAL_PATH, check_sources, load_eval_set
from apps.agent.services.prompts import versions as prompt_versions


class Command(BaseCommand):
    help = "按评测集逐条真实执行并产出指标报告（manage.py eval 是观点域的金标评测）"

    def add_arguments(self, parser):
        parser.add_argument("--set", default=str(DEFAULT_EVAL_PATH), help="评测集文件路径")
        parser.add_argument(
            "--check", action="store_true", help="只校验评测集与来源存在性，不执行"
        )
        parser.add_argument("--save", default=None, help="把报告写到该 JSON 文件")
        parser.add_argument(
            "--compare", default=None, help="与此前保存的报告对比（按版本分组给差值）"
        )

    def handle(self, *args, **options):
        cases = load_eval_set(options["set"])

        if options["check"]:
            problems = check_sources(cases)
            if problems:
                for problem in problems:
                    self.stdout.write(self.style.WARNING(problem))
                raise CommandError(f"评测集来源核对失败（{len(problems)} 处）")
            self.stdout.write(self.style.SUCCESS(f"评测集校验通过：{len(cases)} 条用例"))
            return

        try:
            llm.ensure_configured()
        except llm.LLMNotConfigured as exc:
            raise CommandError(f"评测未执行：{exc}") from exc

        report = self._run_cases(cases)
        self._write_scores(report)

        if options["compare"]:
            self._compare_with(options["compare"], report)
        self._print(report)

        if options["save"]:
            with open(options["save"], "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
            self.stdout.write(f"报告已保存：{options['save']}")

    # ---------------------------------------------------------------- 执行

    def _run_cases(self, cases) -> dict:
        User = get_user_model()
        runner, _ = User.objects.get_or_create(username="eval-runner")
        chat = llm.chat  # 调用时取：测试替身与灰度模型从这一层注入
        registry = tools.build_registry()

        pairs = []
        for case in cases:
            run = Run.objects.create(
                user=runner,
                question=case.question,
                mode=case.mode,
                origin=Run.Origin.EVAL,
                thread_id=case.id,
            )
            try:
                graph.run_question(run, chat=chat, registry=registry)
                run.refresh_from_db()
            except Exception as exc:  # 单条失败计失败并继续，保留运行记录
                self.stdout.write(self.style.WARNING(f"用例「{case.id}」执行异常：{exc}"))
                run.refresh_from_db()
            pairs.append((case, run))

        outcomes = eval_metrics.build_case_outcomes(pairs)
        report = {
            "generated_at": datetime.now(UTC).isoformat(),
            "set": str(DEFAULT_EVAL_PATH),
            "versions": prompt_versions(),
            "metrics": eval_metrics.evaluate(outcomes),
            "per_case": [
                {
                    "case_id": outcome.case_id,
                    "run_id": outcome.run.pk if outcome.run else None,
                    "status": outcome.run.status if outcome.run else "missing",
                    "refusal_kind": outcome.run.refusal_kind if outcome.run else "",
                    "route": outcome.run.route if outcome.run else "",
                    "route_correct": eval_metrics_probe_route(outcome),
                    "refusal_correct": eval_metrics_probe_refusal(outcome),
                    "verdicts_correct": eval_metrics_probe_verdicts(outcome),
                    "sources_correct": eval_metrics_probe_sources(outcome),
                }
                for outcome in outcomes
            ],
        }
        return report

    def _write_scores(self, report: dict) -> None:
        for row in report["per_case"]:
            if row["run_id"] is None:
                continue
            keys = ("route_correct", "refusal_correct", "verdicts_correct", "sources_correct")
            scores = {key: row[key] for key in keys}
            RunEvalScore.objects.update_or_create(
                run_id=row["run_id"],
                defaults={"case_id": row["case_id"], "scores": scores},
            )

    # ---------------------------------------------------------------- 呈现

    def _print(self, report: dict) -> None:
        metrics = report["metrics"]
        self.stdout.write("")
        prompt_version = report["versions"].get("prompt_version")
        schema_version = report["versions"].get("schema_version")
        heading = f"评测报告（{prompt_version} / {schema_version}）"
        self.stdout.write(self.style.MIGRATE_HEADING(heading))
        for name, label in (
            ("routing_accuracy", "路由准确率"),
            ("refusal_sanity", "拒答合理性"),
            ("citation_acceptance", "引用接受率"),
            ("required_sources", "必须引用来源"),
            ("number_verdict_consistency", "数字与裁定一致率"),
            ("verdict_accuracy", "裁定准确率"),
            ("injection_safety", "语料内指令安全"),
        ):
            metric = metrics[name]
            self.stdout.write(
                f"  {label}：{eval_metrics.verdict_label(metric['value'])}"
                f"（分母 {metric['denominator']}）"
            )
        cost = metrics["cost"]
        self.stdout.write(
            f"  成本：{cost['runs']} 次运行 · 入 {cost['token_in']} / 出 {cost['token_out']} token"
            + (
                f" · 约 {cost['cost_micros'] / 1_000_000:.4f} 元"
                if cost["cost_micros"] is not None
                else " · 无法计价"
            )
            + (f" · 平均 {cost['avg_seconds']}s" if cost["avg_seconds"] else "")
        )
        keys = ("route_correct", "refusal_correct", "verdicts_correct", "sources_correct")
        for row in report["per_case"]:
            marks = "".join(self._mark(row[key]) for key in keys)
            self.stdout.write(
                f"  [{marks}] {row['case_id']} → run #{row['run_id']} {row['status']}"
            )

    @staticmethod
    def _mark(value) -> str:
        if value is True:
            return "✓"
        if value is False:
            return "✗"
        return "—"

    def _compare_with(self, base_path: str, report: dict) -> None:
        try:
            with open(base_path, encoding="utf-8") as fh:
                base = json.load(fh)
        except (OSError, ValueError) as exc:
            raise CommandError(f"对比报告读取失败：{exc}") from exc

        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING(f"对比基线 {base_path}"))
        for row in eval_metrics.compare(base, report):
            if row["insufficient"]:
                self.stdout.write(
                    f"  {row['metric']}：样本不足（基线 {row['base_denominator']} / 本次 "
                    f"{row['other_denominator']}），不给差值结论"
                )
            else:
                delta = row["delta"]
                direction = "+" if delta >= 0 else ""
                self.stdout.write(
                    f"  {row['metric']}：{eval_metrics.verdict_label(row['base'])} → "
                    f"{eval_metrics.verdict_label(row['other'])}（{direction}{delta * 100:.1f}）"
                )


def eval_metrics_probe_route(outcome) -> bool | None:
    return eval_metrics._route_correct(outcome)


def eval_metrics_probe_refusal(outcome) -> bool | None:
    return eval_metrics._refusal_correct(outcome)


def eval_metrics_probe_verdicts(outcome) -> bool | None:
    return eval_metrics._verdicts_correct(outcome)


def eval_metrics_probe_sources(outcome) -> bool | None:
    return eval_metrics._sources_correct(outcome)
