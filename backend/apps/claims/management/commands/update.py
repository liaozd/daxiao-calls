"""日更命令（task 3.5）。

    manage.py update [--skip-gate] [--force] [--limit N]

一条命令完成：金标门槛 → 指纹失效清理 → 增量抽取 → 行情同步 → 年度统计与
摘要 → 运行记录。无凭据时报错退出且不产出数据；单视频失败不写缓存，下次重试。
"""

from datetime import UTC, datetime

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from apps.agent.services import llm
from apps.claims.gold import has_annotated_gold
from apps.claims.insights import build_insights
from apps.claims.models import PipelineRun
from apps.claims.pipeline import (
    _call_from_row,
    invalidate_stale,
    load_transcripts,
    published_claims,
    run_extraction,
)
from apps.claims.summaries import refresh_year_reports
from apps.claims.types import IndexBarData
from apps.claims.verification import is_public_semantic_call
from apps.kb.models import IndexBar


class Command(BaseCommand):
    help = "日更：金标门槛 → 抽取 → 行情 → 年度统计 → 运行记录"

    def add_arguments(self, parser):
        parser.add_argument(
            "--skip-gate", action="store_true", help="越过金标门槛（试点期外不建议）"
        )
        parser.add_argument("--force", action="store_true", help="丢弃抽取缓存从头重抽")
        parser.add_argument("--limit", type=int, default=None, help="限制本轮抽取的视频数")

    def handle(self, *args, **options):
        run = PipelineRun.objects.create(kind=PipelineRun.Kind.UPDATE)
        try:
            if not options["skip_gate"] and not has_annotated_gold(settings.GOLD_DIR):
                raise CommandError(
                    "金标标注未完成，阻断全量重抽：先 manage.py gold 生成清单、完成 "
                    "data/gold/templates 标注并 manage.py eval 验证；试点可用 "
                    "manage.py extract --limit 150；确需越过门槛用 --skip-gate。"
                )
            try:
                llm.ensure_configured()
            except llm.LLMNotConfigured as exc:
                raise CommandError(str(exc)) from exc

            videos = load_transcripts(settings.TRANSCRIPTS_DIR)
            stale = invalidate_stale(videos)
            self.stdout.write(f"[update] 指纹失效 {stale} 条，开始增量抽取")
            extraction = run_extraction(force=options["force"], limit=options["limit"])

            call_command("ingest", "bars", verbosity=0)
            index_updated_at = IndexBar.objects.order_by("-date").values_list(
                "date", flat=True
            ).first()

            claim_rows = list(published_claims())
            bar_data = [
                IndexBarData(
                    date=b.date.isoformat(), open=float(b.open), high=float(b.high),
                    low=float(b.low), close=float(b.close),
                )
                for b in IndexBar.objects.order_by("date")
            ]
            calls = [_call_from_row(row) for row in claim_rows]
            insights = build_insights(calls, bar_data, datetime.now(UTC).isoformat())
            configured = bool(
                settings.LLM.get("base_url")
                and settings.LLM.get("api_key")
                and settings.LLM.get("model")
            )
            summary_result = refresh_year_reports(
                insights.years, chat=llm.chat if configured else None
            )
            self.stdout.write(
                f"[update] 年度统计 years={len(insights.years)} "
                f"摘要 refreshed={len(summary_result['refreshed'])} "
                f"stale={len(summary_result['stale'])}"
            )

            run.status = PipelineRun.Status.OK
            run.finished_at = datetime.now(UTC)
            run.videos_total = extraction["total_videos"]
            run.processed = extraction["processed"]
            run.failed = extraction["failed"]
            run.claims_published = len(claim_rows)
            run.claims_confirmed = sum(1 for call in calls if is_public_semantic_call(call))
            run.index_updated_at = index_updated_at
            run.save()
            self._dedupe_changelog(run)

            self.stdout.write(
                f"[update] videos={run.videos_total} processed={run.processed} failed={run.failed} "
                f"claims={run.claims_published} confirmed={run.claims_confirmed} "
                f"index={run.index_updated_at or '—'} (记录 #{run.pk})"
            )
        except (CommandError, Exception):
            run.status = PipelineRun.Status.FAILED
            run.finished_at = datetime.now(UTC)
            run.save()
            raise

    def _dedupe_changelog(self, run: PipelineRun) -> None:
        """与上一条同日同量的成功记录去重（沿用 changelog 的行为）。"""
        previous = (
            PipelineRun.objects.filter(kind=PipelineRun.Kind.UPDATE, status=PipelineRun.Status.OK)
            .exclude(pk=run.pk)
            .order_by("-started_at")
            .first()
        )
        if (
            previous is not None
            and previous.started_at.date() == run.started_at.date()
            and previous.videos_total == run.videos_total
            and previous.claims_published == run.claims_published
        ):
            run.delete()
