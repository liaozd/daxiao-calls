from django.contrib import admin

from .models import Chunk, Corpus, Document, IndexBar, IngestRun


@admin.register(Corpus)
class CorpusAdmin(admin.ModelAdmin):
    list_display = ("key", "kind", "display_name", "parser", "embedding_model", "is_active")
    list_filter = ("kind", "is_active")
    search_fields = ("key", "display_name")


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = (
        "external_id",
        "corpus",
        "published_at",
        "title_short",
        "chunks_count",
        "content_hash_short",
    )
    list_filter = ("corpus",)
    search_fields = ("external_id", "title")
    # published_at 留空是「日期未知」的有意的第三态，不得被自动填充
    readonly_fields = ("content_hash", "parser_version", "ingested_at")

    @admin.display(description="标题")
    def title_short(self, obj):
        return obj.title[:40]

    @admin.display(description="块数")
    def chunks_count(self, obj):
        return obj.chunks.count()

    @admin.display(description="内容哈希")
    def content_hash_short(self, obj):
        return obj.content_hash[:12]


@admin.register(Chunk)
class ChunkAdmin(admin.ModelAdmin):
    list_display = ("document", "ordinal", "preview", "has_embedding")
    search_fields = ("text",)

    @admin.display(description="片段")
    def preview(self, obj):
        return obj.text[:50]

    @admin.display(description="已嵌入")
    def has_embedding(self, obj):
        return obj.embedding is not None


@admin.register(IndexBar)
class IndexBarAdmin(admin.ModelAdmin):
    list_display = ("date", "open", "high", "low", "close")
    date_hierarchy = "date"


@admin.register(IngestRun)
class IngestRunAdmin(admin.ModelAdmin):
    list_display = ("started_at", "status", "parsed", "skipped", "failed", "chunks_written")
    list_filter = ("status",)
    readonly_fields = tuple(f.name for f in IngestRun._meta.fields)
