from django.contrib import admin

from .models import AnonymousAsk, Run, RunEvalScore, RunEvent, RunFeedback


class RunEventInline(admin.TabularInline):
    """事件日志在 admin 里只读 —— 它是追加式审计记录，不是可编辑字段。"""

    model = RunEvent
    extra = 0
    can_delete = False
    fields = ("seq", "stage", "kind", "created_at", "payload")
    readonly_fields = ("seq", "stage", "kind", "created_at", "payload")

    def has_add_permission(self, request, obj=None):
        return False


class AnonymousAskInline(admin.TabularInline):
    """匿名提问的来源记录：IP 属于个人信息，只进后台，只读。"""

    model = AnonymousAsk
    extra = 0
    can_delete = False
    fields = ("ip", "region", "isp", "user_agent")
    readonly_fields = ("ip", "region", "isp", "user_agent")
    verbose_name = "来源记录"

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Run)
class RunAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "owner",
        "status",
        "route",
        "question_short",
        "token_in",
        "cost_display",
        "created_at",
    )
    list_filter = ("status", "route", "refusal_kind", "created_at")
    search_fields = ("question", "answer", "user__username", "anonymous__ip")
    ordering = ("-created_at",)
    inlines = [RunEventInline, AnonymousAskInline]
    # 运行由提问产生，不在 admin 手建；账号才由 admin 创建。
    readonly_fields = (
        "user",
        "question",
        "status",
        "route",
        "route_reason",
        "route_degraded",
        "answer",
        "refusal_kind",
        "refusal_reason",
        "thread_id",
        "created_at",
        "started_at",
        "finished_at",
        "token_in",
        "token_out",
        "cost_micros",
        "model_name",
        "fingerprint",
        "error",
    )

    @admin.display(description="问题")
    def question_short(self, obj):
        return obj.question[:40]

    @admin.display(description="归属")
    def owner(self, obj):
        # 匿名提问没有账号：归属是「没有账号 + 来源记录」，不是缺数据
        return obj.user.get_username() if obj.user else "匿名提问"

    @admin.display(description="成本")
    def cost_display(self, obj):
        if obj.cost_micros is None:
            return "无法计价"
        return f"¥{obj.cost_micros / 1_000_000:.4f}"

    def has_add_permission(self, request):
        # 字段全只读时 admin 的新增页仍可打开，提交会在 NOT NULL 上炸成 500；
        # 直接关掉入口，让「无归属的运行」无处可建。
        return False


@admin.register(AnonymousAsk)
class AnonymousAskAdmin(admin.ModelAdmin):
    """匿名提问的来源记录：按时间由近及远，只读；IP 属于个人信息，只在后台出现。"""

    list_display = ("run", "ip", "region", "isp", "user_agent_short", "asked_at")
    list_filter = ("isp",)
    search_fields = ("ip", "region", "isp", "user_agent", "run__question")
    readonly_fields = ("run", "ip", "region", "isp", "user_agent")

    @admin.display(description="User-Agent")
    def user_agent_short(self, obj):
        return obj.user_agent[:60] if obj.user_agent else "—"

    @admin.display(description="提问时间", ordering="run__created_at")
    def asked_at(self, obj):
        return obj.run.created_at

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RunEvent)
class RunEventAdmin(admin.ModelAdmin):
    list_display = ("run", "seq", "stage", "kind", "created_at")
    list_filter = ("stage", "kind")
    readonly_fields = ("run", "seq", "created_at", "stage", "kind", "payload")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RunEvalScore)
class RunEvalScoreAdmin(admin.ModelAdmin):
    """评测得分只读：它由评测命令产生，手工改动会让回归对比失真。"""

    list_display = ("case_id", "run", "created_at")
    search_fields = ("case_id", "run__question")
    readonly_fields = ("run", "case_id", "scores", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RunFeedback)
class RunFeedbackAdmin(admin.ModelAdmin):
    """用户反馈只读：追加保存、以最新一条为准呈现，后台只看不改。"""

    list_display = ("run", "user", "verdict", "note_short", "created_at")
    list_filter = ("verdict", "created_at")
    readonly_fields = ("run", "user", "verdict", "note", "created_at")

    @admin.display(description="说明")
    def note_short(self, obj):
        return obj.note[:40] if obj.note else "—"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
