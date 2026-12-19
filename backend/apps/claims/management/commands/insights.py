"""年度统计单步命令（task 3.6）。

    manage.py insights

只重算年度统计事实与摘要指纹；LLM 已配置时为指纹漂移的年度重新生成摘要。
"""

from datetime import UTC, datetime

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.agent.services import llm
from apps.claims.insights import build_insights
from apps.claims.pipeline import _call_from_row, published_claims
from apps.claims.summaries import refresh_year_reports
from apps.claims.types import IndexBarData
from apps.kb.models import IndexBar


class Command(BaseCommand):
    help = "重算年度统计与摘要指纹（无需凭据；配置凭据后同时更新摘要）"

    def handle(self, *args, **options):
        calls = [_call_from_row(row) for row in published_claims()]
        bars = [
            IndexBarData(
                date=b.date.isoformat(), open=float(b.open), high=float(b.high),
                low=float(b.low), close=float(b.close),
            )
            for b in IndexBar.objects.order_by("date")
        ]
        insights = build_insights(calls, bars, datetime.now(UTC).isoformat())
        configured = bool(
            settings.LLM.get("base_url")
            and settings.LLM.get("api_key")
            and settings.LLM.get("model")
        )
        result = refresh_year_reports(insights.years, chat=llm.chat if configured else None)
        self.stdout.write(
            f"[insights] years={len(insights.years)} "
            f"unchanged={len(result['unchanged'])} "
            f"refreshed={len(result['refreshed'])} stale={len(result['stale'])}"
        )
