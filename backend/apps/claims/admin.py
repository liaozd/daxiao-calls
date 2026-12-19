"""观点域后台（task 3.10）。

抽取缓存与运行记录是审计事实，只读；观点与被拒条目的内容也不在后台改 ——
数据只能由管线产出，后台负责看。
"""

from django.contrib import admin

from .models import Claim, ClaimExtraction, PipelineRun, RejectedClaim, YearReport


@admin.register(Claim)
class ClaimAdmin(admin.ModelAdmin):
    list_display = (
        "bv", "date", "type", "direction", "claim_status", "confidence", "index_level"
    )
    list_filter = ("claim_status", "type", "direction", "subject", "date")
    search_fields = ("quote", "corrected", "bv", "video_title")
    ordering = ("-date", "-quote_start")
    readonly_fields = (
        "bv", "date", "video_title", "video_duration", "quote", "context", "corrected",
        "quote_start", "type", "index_level", "side", "direction", "confidence", "reason",
        "speaker", "claim_status", "subject", "horizon", "condition", "certainty",
        "is_recap", "canonical_claim_key", "repetition_of", "supersedes_hint", "supersedes",
        "extraction_mode", "extraction_model", "extraction_prompt_version",
        "extraction_schema_version", "extraction_validated_at", "extraction_rejection_reason",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request):
        return False


@admin.register(ClaimExtraction)
class ClaimExtractionAdmin(admin.ModelAdmin):
    list_display = (
        "bv", "llm_success", "is_current", "model", "token_in", "cost_display", "processed_at"
    )
    list_filter = ("llm_success", "is_current")
    search_fields = ("bv",)
    readonly_fields = (
        "bv", "llm_success", "is_current", "fingerprint", "transcript_hash", "prompt_version",
        "schema_version", "model", "token_in", "token_out", "cost_micros", "processed_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request):
        return False

    @admin.display(description="成本")
    def cost_display(self, obj):
        if obj.cost_micros is None:
            return "无法计价"
        return f"{obj.cost_micros / 1_000_000:.4f} 元"


@admin.register(RejectedClaim)
class RejectedClaimAdmin(admin.ModelAdmin):
    list_display = ("bv", "position", "reason_short", "created_at")
    search_fields = ("bv", "reason")
    readonly_fields = ("bv", "date", "position", "reason", "raw", "created_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request):
        return False

    @admin.display(description="拒绝原因")
    def reason_short(self, obj):
        return obj.reason[:40]


@admin.register(YearReport)
class YearReportAdmin(admin.ModelAdmin):
    list_display = ("year", "summary_short", "generated_at")
    ordering = ("-year",)
    readonly_fields = ("year", "summary", "summary_fingerprint", "generated_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request):
        return False

    @admin.display(description="摘要")
    def summary_short(self, obj):
        return obj.summary[:40] or "（确定性摘要）"


@admin.register(PipelineRun)
class PipelineRunAdmin(admin.ModelAdmin):
    list_display = (
        "kind", "status", "started_at", "videos_total", "processed", "failed",
        "claims_published", "claims_confirmed", "index_updated_at",
    )
    list_filter = ("kind", "status")
    readonly_fields = (
        "kind", "status", "started_at", "finished_at", "videos_total", "processed",
        "failed", "claims_published", "claims_confirmed", "index_updated_at", "error",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request):
        return False
