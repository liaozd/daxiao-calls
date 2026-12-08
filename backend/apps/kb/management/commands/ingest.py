"""语料入库命令。

    manage.py ingest bars          # 行情日线（不需要 LLM 凭据）
    manage.py ingest corpus        # 转录文本与向量（需要 LLM 凭据）

设计约定：
* 幂等 —— 重复执行只更新变化的部分，不产生重复行。
* 只读 —— 绝不写 `data/transcripts/`，且用 source_guard 事后核对。
* 单篇失败隔离 —— 一条坏数据不阻断整批，但整轮状态会标为 partial。
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.kb.ingest.bars import load_index_file
from apps.kb.ingest.fingerprint import sha256_file
from apps.kb.ingest.persist import IngestReport, ingest_corpus
from apps.kb.ingest.source_guard import assert_readonly
from apps.kb.models import IndexBar, IngestRun


def _record_run(report: IngestReport, root: Path, *, status: str) -> None:
    """把这一轮的可归因信息落进 IngestRun。

    源文件指纹逐文件记：下次改动要能查出到底是哪个文件变了，
    而不是只知道「总量不一样了」。
    """
    IngestRun.objects.create(
        status=status,
        parsed=report.documents_parsed,
        skipped=report.documents_skipped,
        failed=report.documents_failed,
        chunks_written=report.chunks_written,
        self_check={
            **report.self_check,
            "files_failed": report.files_failed,
            "issues": report.issues[:200],
        },
        failures=report.issues[:200],
        parser_version=settings.INGEST["parser_version"],
        embedding_model=settings.LLM.get("embedding_model") or "",
        source_fingerprint=[
            f"{path.name}:{sha256_file(path)[:16]}" for path in sorted(root.glob("2*.md"))
        ],
    )


class Command(BaseCommand):
    help = "把仓库内的行情与转录灌进数据库"

    def add_arguments(self, parser):
        parser.add_argument("target", nargs="?", default="all", choices=["bars", "corpus", "all"])
        parser.add_argument("--dry-run", action="store_true", help="只解析与统计，不写库")

    def handle(self, *args, **options):
        target = options["target"]
        verbose = int(options.get("verbosity", 1))
        if target in ("bars", "all"):
            self._import_bars(dry_run=options["dry_run"])
        if target in ("corpus", "all"):
            self._import_corpus(dry_run=options["dry_run"], verbose=verbose)

    # ------------------------------------------------------------------ 行情

    def _import_bars(self, *, dry_run: bool) -> None:
        result = load_index_file(settings.INDEX_JSON)
        self.stdout.write(
            f"解析 {settings.INDEX_JSON.name}：{len(result.rows)} 行有效，"
            f"剔除 {result.rejected}，OHLC 修正 {result.repaired}，"
            f"重复日 {len(result.duplicates)}"
        )
        for issue in result.issues[:5]:
            self.stdout.write(self.style.WARNING(f"  {issue.kind}: {issue.reason}"))
        if len(result.issues) > 5:
            self.stdout.write(self.style.WARNING(f"  ...另有 {len(result.issues) - 5} 条"))

        if not result.rows:
            raise CommandError("行情解析结果为空，拒绝继续（空表会让所有点位验证变成未触及）")

        if dry_run:
            self.stdout.write(self.style.NOTICE("dry-run：未写库"))
            return

        # 先读现值再决定写什么：逐行 update_or_create 在远程库上等于
        # 两万次网络往返，重跑一次比首次还慢。这里只发一条 upsert。
        existing = {
            bar.date: (bar.open, bar.high, bar.low, bar.close)
            for bar in IndexBar.objects.only("date", "open", "high", "low", "close")
        }
        fresh: list[IndexBar] = []
        changed = 0
        skipped = 0
        for row in result.rows:
            values = (row.open, row.high, row.low, row.close)
            current = existing.get(row.date)
            if current == values:
                skipped += 1
                continue
            changed += current is not None
            fresh.append(
                IndexBar(
                    date=row.date, open=row.open, high=row.high, low=row.low, close=row.close
                )
            )

        if fresh:
            # update_conflicts 让「新增」与「修订」共用一条语句
            IndexBar.objects.bulk_create(
                fresh,
                update_conflicts=True,
                unique_fields=["date"],
                update_fields=["open", "high", "low", "close"],
            )

        created = len(fresh) - changed
        total = IndexBar.objects.count()
        self.stdout.write(
            self.style.SUCCESS(
                f"行情入库：新增 {created}，更新 {changed}，跳过 {skipped}，表内共 {total} 行"
            )
        )

    # ------------------------------------------------------------------ 转录

    def _import_corpus(self, *, dry_run: bool, verbose: int = 1) -> None:
        cfg = settings.LLM
        embed = None
        if cfg.get("api_key") and cfg.get("embedding_model"):
            from apps.agent.services import llm

            def embed(texts):
                return llm.embed(texts).vectors

            self.stdout.write(f"嵌入模型：{cfg['embedding_model']}")
        else:
            # 不是兜底：解析与嵌入是两个真实状态，缺凭据时只写解析结果，
            # 并把「未嵌入」显式记在 embedding_model 空串上，供检索层据此拒绝服务
            self.stdout.write(
                self.style.NOTICE("未配置 LLM 凭据：本轮只写文本与定位符，向量留空")
            )

        root = Path(settings.TRANSCRIPTS_DIR)
        # 本轮不写向量时期望值必须是空串：否则「配了模型名但没跑嵌入」会与文档上记的
        # 实际情况永久不等，每次重跑都全量重写一遍
        wanted_embedding_model = (cfg.get("embedding_model") or "") if embed else ""
        # 只读红线：爬虫断点文件是事实源，入库全程 MUST NOT 改动该目录
        with assert_readonly(root):
            report = ingest_corpus(
                root=root,
                corpus_key="lidaxiao",
                parser_version=settings.INGEST["parser_version"],
                embedding_model=wanted_embedding_model,
                target_chars=settings.RETRIEVAL["chunk_target_chars"],
                embed=embed,
                batch_chars=settings.INGEST.get("embed_batch_chars", 6000),
                progress=(lambda msg: self.stdout.write(f"  {msg}")) if verbose > 1 else None,
            )

        for issue in report.issues[:10]:
            self.stdout.write(
                self.style.WARNING(
                    f"  {issue['stage']} {issue['external_id']}: {issue['reason'][:90]}"
                )
            )
        if len(report.issues) > 10:
            self.stdout.write(self.style.WARNING(f"  ...另有 {len(report.issues) - 10} 条"))

        self.stdout.write(
            f"解析汇总：文件 {report.files}（坏文件 {report.files_failed}），"
            f"视频 {report.documents_parsed}，"
            f"写入 {report.documents_written}，跳过 {report.documents_skipped}，"
            f"失败 {report.documents_failed}，"
            f"块 {report.chunks_written}（含向量 {report.chunks_embedded}）"
        )
        for key, value in report.self_check.items():
            self.stdout.write(f"  self_check.{key} = {value}")

        if dry_run:
            raise CommandError("dry-run 不适用于 corpus：解析与写库在同一事务内按篇提交")

        if report.status == "failed":
            _record_run(report, root, status="failed")
            raise CommandError(
                f"整批失败（坏文件 {report.files_failed}，失败文档 {report.documents_failed}），"
                "详见 IngestRun"
            )

        _record_run(report, root, status=report.status)
        self.stdout.write(self.style.SUCCESS(f"转录入库完成，状态 {report.status}"))
