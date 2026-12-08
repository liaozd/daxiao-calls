from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from pgvector.django import HnswIndex, VectorField

# pgvector 从 0.8 起给 vector 类型新增了 L1 算子类，于是「默认算子类」不再存在：
# 建 HNSW 索引时必须显式指名，否则 Postgres 报
# `data type vector has no default operator class for access method "hnsw"`。
#
# 这里的常量与检索侧的比较运算符必须成对使用：索引按 cosine 建、查询却写 `<->`
# （L2）不会报错，只会静默退化成顺序扫描——百万级块表上表现为查询突然变慢，
# 而原因完全看不出来。所以两处都引用这一个常量，不做配置项。
VECTOR_DISTANCE = "cosine"
VECTOR_OPCLASS = {
    "cosine": "vector_cosine_ops",
    "l2": "vector_l2_ops",
    "ip": "vector_ip_ops",
}[VECTOR_DISTANCE]
VECTOR_OPERATOR = {"cosine": "<=>", "l2": "<->", "ip": "<#>"}[VECTOR_DISTANCE]


class Corpus(models.Model):
    """一类语料。检索与引用都以此为单位标明来源。"""

    class Kind(models.TextChoices):
        TRANSCRIPT = "transcript", "口播转录"
        POLICY = "policy", "政策文件"

    key = models.SlugField(max_length=64, unique=True)
    kind = models.CharField(max_length=32, choices=Kind.choices)
    display_name = models.CharField(max_length=128)
    parser = models.CharField(max_length=64)
    embedding_model = models.CharField(max_length=128)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.display_name} ({self.key})"


class Document(models.Model):
    """一篇源文档。external_id 是它在原始载体里的身份（视频 BV 号、文号等）。"""

    corpus = models.ForeignKey(Corpus, on_delete=models.CASCADE, related_name="documents")
    external_id = models.CharField(max_length=128)
    title = models.CharField(max_length=512, blank=True)
    # null 表示「发布日期未知」，是有意的第三态。解析与展示都 MUST NOT 用
    # 入库日期或当前日期填补它（见 specs/corpus-ingest「文档级溯源元数据」）。
    published_at = models.DateField(null=True, blank=True)
    source_path = models.CharField(max_length=1024)
    content_hash = models.CharField(max_length=64)
    parser_version = models.CharField(max_length=64)
    # 本文档块向量的产出模型；空串表示已解析但尚未嵌入。
    # 打在文档级而非只看块级，是因为重算的判定单位是文档——逐文档去聚合
    # 所有块的模型名，会让一次幂等重跑变成数千次额外查询。
    embedding_model = models.CharField(max_length=128, blank=True)
    ingested_at = models.DateTimeField(auto_now=True)
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["corpus", "external_id"], name="uniq_document_external_id"
            ),
        ]
        indexes = [models.Index(fields=["corpus", "published_at"])]

    def __str__(self):
        return f"{self.external_id} {self.title[:40]}"


class Chunk(models.Model):
    """可检索、可逐字定位的文本块。

    locator 是统一的坐标抽象：引用校验、上下文外置、多语料扩展、事件回放
    都只通过它回到源文本，因此不同语料可以有完全不同的坐标系。
    """

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="chunks")
    ordinal = models.PositiveIntegerField()
    text = models.TextField()
    # 拼音/规范化形态，仅供查询侧匹配；命中后返回的仍是 text 原文
    text_normalized = models.TextField(blank=True)
    locator = models.JSONField(default=dict)
    embedding = VectorField(dimensions=settings.LLM["embedding_dimensions"], null=True, blank=True)
    embedding_model = models.CharField(max_length=128, blank=True)
    # 噪声与语义标注：由语义判定写入，未经确认的记录不得进入正式统计
    flags = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["document", "ordinal"], name="uniq_chunk_ordinal"),
        ]
        indexes = [
            GinIndex(fields=["locator"], name="chunk_locator_gin"),
            # 中文无分词器，走 trigram（与既有项目的三字切分同思路）
            GinIndex(
                fields=["text_normalized"],
                name="chunk_normalized_trgm",
                opclasses=["gin_trgm_ops"],
            ),
            GinIndex(fields=["text"], name="chunk_text_trgm", opclasses=["gin_trgm_ops"]),
            HnswIndex(
                name="chunk_embedding_hnsw",
                fields=["embedding"],
                opclasses=[VECTOR_OPCLASS],
                m=16,
                ef_construction=64,
            ),
        ]

    def __str__(self):
        return f"chunk {self.document_id}#{self.ordinal}"


class IndexBar(models.Model):
    """上证指数日线，交易日口径的触及/告破计算依赖它。"""

    date = models.DateField(unique=True)
    open = models.DecimalField(max_digits=12, decimal_places=2)
    high = models.DecimalField(max_digits=12, decimal_places=2)
    low = models.DecimalField(max_digits=12, decimal_places=2)
    close = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.date} {self.close}"


class IngestRun(models.Model):
    """一次入库批次的自检结果，承载「单篇失败不阻断整批」的可观测性。"""

    class Status(models.TextChoices):
        OK = "ok", "全部成功"
        PARTIAL = "partial", "部分失败"
        FAILED = "failed", "全部失败"

    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OK)
    parsed = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    chunks_written = models.PositiveIntegerField(default=0)
    # 逐字对齐率等精度自检指标，超界视为结构失败
    self_check = models.JSONField(default=dict, blank=True)
    failures = models.JSONField(default=list, blank=True)
    # 供 search 与评测归因：这一批用的是哪套解析与嵌入版本
    parser_version = models.CharField(max_length=64, blank=True)
    embedding_model = models.CharField(max_length=128, blank=True)
    source_fingerprint = ArrayField(models.CharField(max_length=128), default=list, blank=True)

    class Meta:
        ordering = ["-started_at"]
