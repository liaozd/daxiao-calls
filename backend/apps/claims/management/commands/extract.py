"""抽取单步命令（task 3.6）。

    manage.py extract [--force] [--limit N]

试点抽取不受金标门槛限制（specs/gold-evaluation「全量重抽门槛」只拦全量 update）。
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.agent.services import llm
from apps.claims.pipeline import load_transcripts, run_extraction


class Command(BaseCommand):
    help = "按 BV 增量抽取观点（无凭据时报错退出，不产出任何数据）"

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="丢弃全部抽取缓存，从头重抽")
        parser.add_argument("--limit", type=int, default=None, help="最多处理的视频数（试点用）")

    def handle(self, *args, **options):
        try:
            llm.ensure_configured()
        except llm.LLMNotConfigured as exc:
            raise CommandError(str(exc)) from exc
        total = len(load_transcripts(settings.TRANSCRIPTS_DIR))
        result = run_extraction(force=options["force"], limit=options["limit"])
        self.stdout.write(
            f"[extract] videos={result['total_videos']} processed={result['processed']} "
            f"failed={result['failed']} skipped={result['skipped']} (corpus={total})"
        )
