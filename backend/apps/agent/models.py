from django.conf import settings
from django.db import models, transaction

APPEND_ONLY_ERROR = "RunEvent 是追加式日志：已写入的事件不得修改或删除。"


class AppendOnlyViolation(RuntimeError):
    pass


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyViolation(APPEND_ONLY_ERROR)

    def delete(self):
        raise AppendOnlyViolation(APPEND_ONLY_ERROR)


class AppendOnlyManager(models.Manager):
    def get_queryset(self):
        return AppendOnlyQuerySet(self.model, using=self._db)


class Run(models.Model):
    """一次提问的执行记录。

    thread_id 是编排层的检查点线程标识，与本运行一一对应，因此中断后可凭它
    续跑，而不需要额外维护恢复状态。
    """

    class Status(models.TextChoices):
        PENDING = "pending", "排队中"
        RUNNING = "running", "执行中"
        ANSWERED = "answered", "已作答"
        REFUSED = "refused", "已拒答"
        FAILED = "failed", "失败"
        INTERRUPTED = "interrupted", "中断待续跑"

    class Mode(models.TextChoices):
        # 模式只决定呈现层的自由度：persona 在溯源答案之后追加润色与复核，
        # 不改变路由与拒答判定
        GROUNDED = "grounded", "溯源问答"
        PERSONA = "persona", "分身问答"

    class Origin(models.TextChoices):
        # 运行来源：历史入口只列 ask；评测报告只统计 eval；演示可发布为公开示例
        ASK = "ask", "提问"
        EVAL = "eval", "评测"
        DEMO = "demo", "演示"

    class Route(models.TextChoices):
        UNROUTED = "unrouted", "尚未路由"
        STRUCTURED = "structured", "结构化查询"
        RETRIEVAL = "retrieval", "检索问答"
        HYBRID = "hybrid", "混合"
        NONE = "none", "未收录"

    class Refusal(models.TextChoices):
        NONE = "", "非拒答"
        NOT_COVERED = "not_covered", "语料未收录"
        INSUFFICIENT = "insufficient_evidence", "证据不足未能确认"
        CITATIONS_DROPPED = "citations_dropped", "引用被全部剔除"
        OUT_OF_SCOPE = "out_of_scope", "内容越界"

    # 归属二选一：登录用户、评测与演示的运行带账号；匿名提问没有账号（user 为空），
    # 以 AnonymousAsk 的来源记录为标记（specs/anonymous-asking）。运行与来源记录由
    # 提问页的匿名提交路径在同一个事务里一起建立——「user 为空」当且仅当有来源记录。
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="runs",
    )
    question = models.TextField()
    mode = models.CharField(
        max_length=12, choices=Mode.choices, default=Mode.GROUNDED
    )
    origin = models.CharField(
        max_length=8, choices=Origin.choices, default=Origin.ASK
    )
    # 公开示例：维护者逐次显式发布（specs/execution-visualization「公开示例」）。
    # 只允许终态运行发布；撤回后示例页与匿名片段访问立即 404
    is_showcase = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    route = models.CharField(max_length=16, choices=Route.choices, default=Route.UNROUTED)
    route_reason = models.TextField(blank=True)
    route_degraded = models.BooleanField(default=False)
    answer = models.TextField(blank=True)
    refusal_kind = models.CharField(
        max_length=32, choices=Refusal.choices, default=Refusal.NONE, blank=True
    )
    refusal_reason = models.TextField(blank=True)
    thread_id = models.CharField(max_length=64, unique=True)

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    # 成本归集覆盖该运行的全部模型调用，含格式纠正与压缩产生的额外调用。
    # null 表示「无法计价」，与 0（已知免费）是两种事实，不得混用。
    token_in = models.PositiveIntegerField(default=0)
    token_out = models.PositiveIntegerField(default=0)
    cost_micros = models.BigIntegerField(
        null=True, blank=True, help_text="估算成本，单位 1e-6 元；null 为无法计价"
    )
    model_name = models.CharField(max_length=128, blank=True)
    # 运行可归因：模型、解码参数、提示词/结构版本、代码版本、语料入库指纹
    fingerprint = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def __str__(self):
        return f"run {self.pk} {self.status}"


class RunEvent(models.Model):
    """追加式执行事件日志 —— 界面、审计与追踪导出共用的单一事实来源。"""

    class Stage(models.TextChoices):
        ROUTER = "router", "路由"
        SPECIALIST = "specialist", "检索"
        # 判断链路里的确定性核对（specs/evidence-judgment「裁定先于作答」）：
        # 与 gate 同类，不调模型、不设预算
        ADJUDICATE = "adjudicate", "核对"
        ANSWERER = "answerer", "作答"
        GATE = "gate", "准入"
        VERIFIER = "verifier", "校验"
        PERSONA = "persona", "分身润色"
        CONDENSER = "condenser", "上下文压缩"

    class Kind(models.TextChoices):
        STAGE_START = "stage_start", "阶段开始"
        STAGE_END = "stage_end", "阶段结束"
        # 每次模型调用一条：追踪要能画出「哪一次调用」，只有阶段汇总就画不出层级链路
        MODEL_CALL = "model_call", "模型调用"
        # 判断链路（specs/evidence-judgment）：成帧记录「系统认为要核对什么、依据哪条
        # 规则」，check 记每条断言的计算结果与四态裁定，revision 记一次修订回灌
        CLAIM_FRAME = "claim_frame", "断言成帧"
        CHECK = "check", "核对裁定"
        REVISION = "revision", "修订"
        TOOL_CALL = "tool_call", "工具调用"
        TOOL_RESULT = "tool_result", "工具结果"
        TOOL_TIMEOUT = "tool_timeout", "工具超时"
        TOOL_DENIED = "tool_denied", "工具被拒"
        SPILL = "spill", "结果外置"
        CONDENSATION = "condensation", "上下文压缩"
        OVERFLOW_RETRY = "overflow_retry", "溢出重试"
        INVALID_FORMAT = "invalid_format", "格式错误"
        BUDGET_EXCEEDED = "budget_exceeded", "预算超限"
        CITATION = "citation", "引用判定"
        GROUNDING_BLOCK = "grounding_block", "边界拦截"
        REFUSAL = "refusal", "拒答"
        # 分身润色层：rewrite 记润色稿本身，gate 记确定性复核的最终裁定
        PERSONA_REWRITE = "persona_rewrite", "分身润色稿"
        PERSONA_GATE = "persona_gate", "分身复核"
        FINAL = "final", "最终结论"

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="events")
    # 单次运行内全局单调；界面推送、持久化与追踪导出都引用它，因此三路顺序必然一致
    seq = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    stage = models.CharField(max_length=16, choices=Stage.choices)
    kind = models.CharField(max_length=24, choices=Kind.choices)
    payload = models.JSONField(default=dict, blank=True)

    objects = AppendOnlyManager()

    class Meta:
        ordering = ["run", "seq"]
        constraints = [models.UniqueConstraint(fields=["run", "seq"], name="uniq_run_event_seq")]

    def __str__(self):
        return f"run {self.run_id} #{self.seq} {self.stage}/{self.kind}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise AppendOnlyViolation(APPEND_ONLY_ERROR)
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyViolation(APPEND_ONLY_ERROR)

    @classmethod
    def append(cls, run, stage, kind, payload=None):
        """在锁定运行的事务内取号写入，保证并发下序号不重复也不跳号。"""
        with transaction.atomic():
            locked = Run.objects.select_for_update().get(pk=run.pk)
            last = (
                cls.objects.filter(run=locked)
                .order_by("-seq")
                .values_list("seq", flat=True)
                .first()
            )
            event = cls.objects.create(
                run=locked,
                seq=0 if last is None else last + 1,
                stage=stage,
                kind=kind,
                payload=payload or {},
            )
        # 通知挂在 append 上而不是各个写事件的地方：工具线程、编排节点、收尾路径
        # 都从这里落日志，漏掉任何一处都会让界面少一段而日志里明明有。
        from apps.agent.services import push

        push.schedule_notify(event)
        return event


class SpilledResult(models.Model):
    """外置的工具结果全文。

    执行状态与后续请求上下文只带预览与 ref，全文留在这里：检查点每个 superstep
    都要存一份完整状态，把召回原文塞进去会让检查点变成隐形存储账单。
    """

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="spills")
    ref = models.CharField(max_length=64)
    tool = models.CharField(max_length=64)
    text = models.TextField()
    chars = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["run", "ref"]
        constraints = [
            models.UniqueConstraint(fields=["run", "ref"], name="uniq_run_spill_ref")
        ]

    def __str__(self):
        return f"spill {self.ref} ({self.chars} 字)"


class ModelCallRecord(models.Model):
    """一次模型调用的完整输入与输出，与 `model_call` 事件按 (run, seq) 一对一。

    正文不进 `RunEvent.payload`：事件是观看者每条都会收到的推送正文，把整段
    提示词塞进去等于让每个观看者按事件量级重收一遍，追踪投影还要对每个 payload
    再做一次脱敏遍历。因此事件只留用量与 `output_chars`，正文留在这里按 seq 取回
    （specs/agent-harness「模型调用输入输出留存」）。

    访问边界与运行页一致：只有归属者与维护者可读。提示词或模型升级不影响已存的
    记录 —— 它存的是当时发送的版本。
    """

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="model_calls")
    seq = models.PositiveIntegerField()
    stage = models.CharField(max_length=16)
    purpose = models.CharField(max_length=32)
    # 实际发送的消息列表与工具定义：按 create 时刻的快照存 JSON，
    # 调用方后续原地修改消息列表不会回写到记录里
    messages = models.JSONField()
    tools = models.JSONField(default=list, blank=True)
    output_text = models.TextField(blank=True)
    tool_calls = models.JSONField(default=list, blank=True)
    finish_reason = models.CharField(max_length=64, blank=True)
    model = models.CharField(max_length=128, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["run", "seq"]
        constraints = [
            models.UniqueConstraint(fields=["run", "seq"], name="uniq_model_call_seq")
        ]

    def __str__(self):
        return f"call run {self.run_id} #{self.seq} {self.stage}/{self.purpose}"


class RunEvalScore(models.Model):
    """一次评测运行的逐项得分（specs/agent-evaluation「评分写回运行」）。

    与运行一对一：页面据此显示「这条运行来自哪条用例、哪项未达期望」；
    评分同时可按通用可观测性约定的评测字段导出到追踪。
    """

    run = models.OneToOneField(Run, on_delete=models.CASCADE, related_name="eval_score")
    case_id = models.CharField(max_length=128)
    scores = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"eval {self.case_id} → run {self.run_id}"


class RunFeedback(models.Model):
    """用户对一次运行的有用 / 有问题标记（specs/agent-evaluation「用户反馈」）。

    追加保存、以最新一条为准呈现；反馈 MUST NOT 修改事件日志或答案。
    """

    class Verdict(models.TextChoices):
        USEFUL = "useful", "有用"
        ISSUE = "issue", "有问题"

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="feedback")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="run_feedback"
    )
    verdict = models.CharField(max_length=8, choices=Verdict.choices)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["run", "-created_at"]

    def __str__(self):
        return f"feedback {self.verdict} on run {self.run_id} by {self.user_id}"


class AnonymousAsk(models.Model):
    """一次匿名提问的来源记录（specs/anonymous-asking「来源记录」）。

    与运行一对一，同时是「这是一次匿名提问」的标记：额度计数、公开可见与
    「最近的匿名提问」都以这张表的存在为准。

    IP 属于个人信息，只进这张专表：不进 Run（运行会被投影到页面与事件流）、
    不进任何载荷；读取只走后台且只有维护者可读；长期保留，不做清除。
    """

    run = models.OneToOneField(Run, on_delete=models.CASCADE, related_name="anonymous")
    # 请求头缺失或非法时为空；IPv4 映射的 IPv6 已归一为 IPv4
    ip = models.GenericIPAddressField(null=True, blank=True, unpack_ipv4=True)
    # 由 IP 离线解析得到；解析不出记「未知」
    region = models.CharField(max_length=64, blank=True)
    isp = models.CharField(max_length=32, blank=True)
    # 提交时的 User-Agent，截断保存，只用于分辨真人与脚本
    user_agent = models.CharField(max_length=300, blank=True)

    class Meta:
        # 「最近的匿名提问」按运行创建时间由近及远，不另存一列时间
        ordering = ["-run__created_at"]

    def __str__(self):
        return f"anonymous ask run {self.run_id} from {self.ip or '未知地址'}"
