"""观点域的持久化（design D3）。

TS 管线的派生产物在此落库：calls.json → Claim，manifest.jsonl + extracted/ →
ClaimExtraction，review.jsonl 的被拒条目 → RejectedClaim，insights.json 的 LLM
摘要 → YearReport，meta.json + changelog.json → PipelineRun。

采集落盘文件（data/transcripts/ 与 data/index.json）不进数据库，仍是只读输入。
"""

from django.db import models


class Claim(models.Model):
    """一条抽取出的市场观点（TS Call 的持久形态）。

    「已发布」= 所属抽取记录（ClaimExtraction）is_current 且 llm_success：
    Prompt / Schema / 模型 / 转录任一变化都会让旧记录停止发布，直到重抽。
    30/90 日验证结果不落库，渲染时由 IndexBar 现算。
    """

    class Type(models.TextChoices):
        POINT = "点位", "点位"
        TOP_BOTTOM = "顶底", "顶底"
        SLOGAN = "口号", "口号"
        SECTOR_VIEW = "板块观点", "板块观点"
        UNCLASSIFIED = "未分类", "未分类"

    class Direction(models.TextChoices):
        BULL = "看多", "看多"
        BEAR = "看空", "看空"
        NEUTRAL = "中性", "中性"

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "已确认"
        NEEDS_REVIEW = "needs_review", "待复核"
        REJECTED = "rejected", "已拒绝"

    class Speaker(models.TextChoices):
        SELF = "李大霄", "李大霄"
        HOST = "主持人", "主持人"
        GUEST = "嘉宾", "嘉宾"
        THIRD = "第三方", "第三方"
        UNKNOWN = "未知", "未知"

    class Subject(models.TextChoices):
        SH_INDEX = "上证指数", "上证指数"
        A_SHARE = "A股大盘", "A股大盘"
        HK = "港股", "港股"
        SECTOR = "板块", "板块"
        STOCK = "个股", "个股"
        OTHER = "其他", "其他"
        UNKNOWN = "未知", "未知"

    class Horizon(models.TextChoices):
        SHORT = "短期", "短期"
        MID = "中期", "中期"
        LONG = "长期", "长期"
        UNDECLARED = "未声明", "未声明"

    class Certainty(models.TextChoices):
        HIGH = "高", "高"
        MID = "中", "中"
        LOW = "低", "低"
        UNKNOWN = "未知", "未知"

    # 发布口径挂在抽取记录上：is_current 为真才发布（Prompt/Schema/模型/转录
    # 任一变化即失效，等下一轮重抽）
    extraction = models.ForeignKey(
        "ClaimExtraction", on_delete=models.CASCADE, related_name="claims"
    )
    bv = models.CharField(max_length=32, db_index=True)
    date = models.DateField(db_index=True)
    video_title = models.CharField(max_length=512, blank=True)
    video_duration = models.CharField(max_length=16, blank=True)

    quote = models.TextField()
    context = models.TextField(blank=True)
    corrected = models.TextField(blank=True, null=True)
    # 规范转录里的字符偏移（码点口径），用于去重与金标对齐
    quote_start = models.IntegerField()
    type = models.CharField(max_length=16, choices=Type.choices)
    index_level = models.IntegerField(blank=True, null=True)
    side = models.CharField(max_length=4, blank=True, null=True)
    direction = models.CharField(max_length=8, choices=Direction.choices)
    confidence = models.FloatField()
    reason = models.TextField(blank=True)
    speaker = models.CharField(max_length=8, choices=Speaker.choices)
    claim_status = models.CharField(max_length=16, choices=Status.choices, db_index=True)
    subject = models.CharField(max_length=16, choices=Subject.choices)
    horizon = models.CharField(max_length=8, choices=Horizon.choices)
    condition = models.TextField(blank=True, null=True)
    certainty = models.CharField(max_length=8, choices=Certainty.choices)
    is_recap = models.BooleanField(default=False)
    canonical_claim_key = models.CharField(max_length=64, blank=True, db_index=True)
    repetition_of = models.DateField(blank=True, null=True)
    supersedes_hint = models.TextField(blank=True)
    supersedes = models.CharField(max_length=64, blank=True)

    extraction_mode = models.CharField(max_length=8, default="llm")
    extraction_model = models.CharField(max_length=128, blank=True)
    extraction_prompt_version = models.CharField(max_length=32, blank=True)
    extraction_schema_version = models.IntegerField(default=0)
    extraction_validated_at = models.DateTimeField(blank=True, null=True)
    extraction_rejection_reason = models.TextField(blank=True)

    class Meta:
        verbose_name = "观点"
        constraints = [
            models.UniqueConstraint(
                fields=["bv", "quote_start", "quote"], name="uniq_claim_bv_start_quote"
            )
        ]

    def __str__(self):
        return f"{self.bv} #{self.quote_start} {self.quote[:20]}"


class ClaimExtraction(models.Model):
    """一个视频的一次成功抽取（TS manifest.jsonl + extracted/*.json 的合体）。

    is_current 由抽取运行器维护：当前指纹（转录哈希 + Prompt/Schema/模型）与之
    匹配且 llm_success 时为真；指纹漂移立即停止发布，等下一轮重抽。
    """

    bv = models.CharField(max_length=32, unique=True)
    llm_success = models.BooleanField(default=False)
    is_current = models.BooleanField(default=False)
    fingerprint = models.CharField(max_length=64, blank=True)
    transcript_hash = models.CharField(max_length=64, blank=True)
    prompt_version = models.CharField(max_length=32, blank=True)
    schema_version = models.IntegerField(default=0)
    model = models.CharField(max_length=128, blank=True)
    # 该视频全部分块的用量合计；无法计价时 cost_micros 为 None（与 0 是两种事实）
    token_in = models.BigIntegerField(default=0)
    token_out = models.BigIntegerField(default=0)
    cost_micros = models.BigIntegerField(blank=True, null=True)
    processed_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "观点抽取记录"

    def __str__(self):
        return f"extraction {self.bv} current={self.is_current}"


class RejectedClaim(models.Model):
    """模型输出被校验拒绝的条目（review.jsonl 的 rejected_llm_call）。

    保留原始输出与原因，供复核与评测；不参与任何发布路径。
    """

    bv = models.CharField(max_length=32, db_index=True)
    date = models.DateField(blank=True, null=True)
    position = models.IntegerField(blank=True, null=True)
    reason = models.TextField()
    raw = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "被拒观点"

    def __str__(self):
        return f"rejected {self.bv} #{self.position} {self.reason[:20]}"


class YearReport(models.Model):
    """年度统计的 LLM 摘要与时效指纹（design D7）。

    统计事实（窗口、方向、主题、案例）在渲染时现算；这里只存摘要文本与它
    生成时所依据的事实指纹 —— 指纹与当前事实不一致就回退确定性摘要。
    """

    year = models.PositiveIntegerField(unique=True)
    summary = models.TextField(blank=True)
    summary_fingerprint = models.CharField(max_length=64, blank=True)
    generated_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        verbose_name = "年度摘要"
        ordering = ["-year"]

    def __str__(self):
        return f"year {self.year}"


class PipelineRun(models.Model):
    """一次管线运行的可归因记录（meta.json + changelog.json 的合体）。

    首页「数据更新记录」取最近 50 条成功的 update 运行；同日同量的重复记录
    由运行器去重（沿用 appendChangelog 的行为）。
    """

    class Kind(models.TextChoices):
        UPDATE = "update", "更新"
        EXTRACT = "extract", "抽取"
        INSIGHTS = "insights", "年度统计"

    class Status(models.TextChoices):
        OK = "ok", "成功"
        FAILED = "failed", "失败"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OK)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(blank=True, null=True)
    videos_total = models.PositiveIntegerField(default=0)
    processed = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    claims_published = models.PositiveIntegerField(default=0)
    claims_confirmed = models.PositiveIntegerField(default=0)
    # 指数更新时间取本次运行实际入库的最后一根日线；无更新为 None
    index_updated_at = models.DateField(blank=True, null=True)
    error = models.TextField(blank=True)

    class Meta:
        verbose_name = "管线运行"
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.kind} {self.status} {self.started_at:%Y-%m-%d %H:%M}"
