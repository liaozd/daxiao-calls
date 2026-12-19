"""抽取运行器与发布聚合（tasks 3.3 / 3.4，specs/claim-extraction）。

职责对应 TS 的 extract.ts + aggregateCalls：按指纹增量抽取、失效清理、
落库与关系回填。与 TS 的两点结构性差异（design D3）：

- 缓存与产物同在数据库：ClaimExtraction.is_current 即「已发布」开关，
  指纹漂移立即停止发布，不再依赖聚合时的版本比对；
- 模型参与指纹（TS 只校验 Prompt/Schema 版本，换模型后旧结果会一直混在
  新数据里 —— 这是本变更记录的有意收紧）。

`data/transcripts/` 全程只读，运行前后用 source_guard 逐字节核对。
"""

import logging
from datetime import date, datetime

from django.db import transaction
from django.utils import timezone

from apps.kb.ingest.md_transcript import parse_month_file
from apps.kb.ingest.source_guard import assert_readonly

from .extraction import extract_video_claims
from .extraction_cache import chunk_transcript, extraction_fingerprint, normalize_transcript
from .models import Claim, ClaimExtraction, PipelineRun, RejectedClaim
from .relations import backfill_claim_relations
from .types import Call, VideoRecord

logger = logging.getLogger(__name__)

__all__ = [
    "invalidate_stale",
    "load_transcripts",
    "published_claims",
    "refresh_relations",
    "run_extraction",
]


def load_transcripts(root) -> list[VideoRecord]:
    """解析月度转录文件（复用 kb 解析器），顺序与 TS 管线一致（文件名字典序）。"""
    from pathlib import Path

    root = Path(root)
    out: list[VideoRecord] = []
    for path in sorted(
        p
        for p in root.iterdir()
        if p.is_file() and p.suffix == ".md" and len(p.stem) == 7
    ):
        for video in parse_month_file(path).videos:
            out.append(
                VideoRecord(
                    bv=video.external_id,
                    date=video.published_at.isoformat() if video.published_at else "",
                    title=video.title,
                    duration=str(video.meta.get("duration") or ""),
                    subtitle=str(video.meta.get("subtitle") or ""),
                    source_file=path.name,
                    text=video.text,
                )
            )
    return out


def published_claims():
    """已发布观点 = 所属抽取记录 is_current 且抽取成功。"""
    return Claim.objects.filter(extraction__is_current=True, extraction__llm_success=True)


def _fingerprint_of(video: VideoRecord):
    return extraction_fingerprint(video.text, _current_model())


def _current_model() -> str:
    from django.conf import settings

    return settings.LLM.get("model") or ""


def invalidate_stale(videos: list[VideoRecord]) -> int:
    """把指纹不再匹配的抽取记录标为非当前（停止发布），返回失效条数。

    指纹 = 转录哈希 + Prompt 版本 + Schema 版本 + 模型（design D3）。
    """
    current: dict[str, str] = {}
    for video in videos:
        current[video.bv] = _fingerprint_of(video).fingerprint
    invalidated = 0
    for extraction in ClaimExtraction.objects.all():
        is_current = bool(
            extraction.llm_success
            and current.get(extraction.bv) == extraction.fingerprint
        )
        if extraction.is_current != is_current:
            extraction.is_current = is_current
            extraction.save(update_fields=["is_current", "processed_at"])
            invalidated += 1
    return invalidated


def _persist_video(video: VideoRecord, product) -> None:
    """落库一个视频的抽取产物：缓存行 + 观点 + 被拒条目，单事务提交。"""
    fp = _fingerprint_of(video)
    with transaction.atomic():
        extraction, _created = ClaimExtraction.objects.update_or_create(
            bv=video.bv,
            defaults={
                "llm_success": True,
                "is_current": True,
                "fingerprint": fp.fingerprint,
                "transcript_hash": fp.transcript_hash,
                "prompt_version": fp.prompt_version,
                "schema_version": fp.schema_version,
                "model": fp.model,
                "token_in": product.token_in,
                "token_out": product.token_out,
                "cost_micros": product.cost_micros,
            },
        )
        Claim.objects.filter(bv=video.bv).delete()
        Claim.objects.bulk_create(
            [_claim_row(video, call, extraction) for call in product.calls]
        )
        RejectedClaim.objects.filter(bv=video.bv).delete()
        RejectedClaim.objects.bulk_create(
            [
                RejectedClaim(
                    bv=video.bv,
                    date=_parse_date(rejected.date),
                    position=rejected.index,
                    reason=rejected.reason,
                    raw={"raw": rejected.raw},
                )
                for rejected in product.rejected
            ]
        )


def _claim_row(video: VideoRecord, call: Call, extraction: ClaimExtraction) -> Claim:
    validated_at = None
    if call.extraction and call.extraction.validated_at:
        try:
            validated_at = datetime.fromisoformat(call.extraction.validated_at)
        except ValueError:
            validated_at = None
    return Claim(
        extraction=extraction,
        bv=call.bv,
        date=_parse_date(call.date),
        # attachVideoMetadata 的对应物：观点行的标题/时长来自视频记录，
        # 模型输出不携带它们
        video_title=call.video_title or video.title,
        video_duration=call.video_duration or video.duration,
        quote=call.quote,
        context=call.context,
        corrected=call.corrected,
        quote_start=call.quote_start,
        type=call.type.value,
        index_level=call.index_level,
        side=call.side,
        direction=call.direction.value,
        confidence=call.confidence,
        reason=call.reason,
        speaker=call.speaker.value,
        claim_status=call.claim_status.value,
        subject=call.subject.value,
        horizon=call.horizon.value,
        condition=call.condition,
        certainty=call.certainty.value,
        is_recap=call.is_recap,
        canonical_claim_key=call.canonical_claim_key or "",
        repetition_of=_parse_date(call.repetition_of),
        supersedes_hint=call.supersedes_hint or "",
        supersedes=call.supersedes or "",
        extraction_mode=call.extraction.mode if call.extraction else "llm",
        extraction_model=call.extraction.model if call.extraction else "",
        extraction_prompt_version=call.extraction.prompt_version if call.extraction else "",
        extraction_schema_version=call.extraction.schema_version if call.extraction else 0,
        extraction_validated_at=validated_at,
        extraction_rejection_reason=(
            call.extraction.rejection_reason or "" if call.extraction else ""
        ),
    )


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    return date.fromisoformat(value)


def refresh_relations() -> int:
    """对全部已发布观点做关系回填并持久化（重提/改口链）。"""
    rows = list(published_claims().order_by("date"))
    calls = [_call_from_row(row) for row in rows]
    backfill_claim_relations(calls)
    changed = 0
    for row, call in zip(rows, calls, strict=True):
        fields: dict = {}
        repetition = _parse_date(call.repetition_of)
        if row.repetition_of != repetition:
            fields["repetition_of"] = repetition
        if (row.supersedes or "") != (call.supersedes or ""):
            fields["supersedes"] = call.supersedes or ""
        if fields:
            Claim.objects.filter(pk=row.pk).update(**fields)
            changed += 1
    return changed


def _call_from_row(row: Claim) -> Call:
    from .types import (
        ClaimCertainty,
        ClaimHorizon,
        ClaimStatus,
        ClaimSubject,
        ClaimType,
        Direction,
        ExtractionMeta,
        Speaker,
    )

    return Call(
        bv=row.bv,
        date=row.date.isoformat(),
        video_title=row.video_title or None,
        video_duration=row.video_duration or None,
        quote=row.quote,
        context=row.context,
        type=ClaimType(row.type),
        index_level=row.index_level,
        side=row.side,
        direction=Direction(row.direction),
        confidence=row.confidence,
        reason=row.reason,
        schema_version=row.extraction_schema_version,
        speaker=Speaker(row.speaker),
        claim_status=ClaimStatus(row.claim_status),
        subject=ClaimSubject(row.subject),
        horizon=ClaimHorizon(row.horizon),
        condition=row.condition,
        certainty=ClaimCertainty(row.certainty),
        canonical_claim_key=row.canonical_claim_key or None,
        corrected=row.corrected,
        is_recap=row.is_recap,
        quote_start=row.quote_start,
        repetition_of=row.repetition_of.isoformat() if row.repetition_of else None,
        supersedes_hint=row.supersedes_hint or None,
        supersedes=row.supersedes or None,
        extraction=ExtractionMeta(
            mode=row.extraction_mode,
            model=row.extraction_model,
            prompt_version=row.extraction_prompt_version,
            schema_version=row.extraction_schema_version,
            validated_at=(
                row.extraction_validated_at.isoformat() if row.extraction_validated_at else None
            ),
            rejection_reason=row.extraction_rejection_reason or None,
        ),
    )


def run_extraction(
    *,
    force: bool = False,
    limit: int | None = None,
    chat=None,
) -> dict:
    """增量抽取：指纹未变的视频跳过，失败的不写缓存，下次自动重试。

    返回 {total_videos, processed, failed, skipped}。调用方负责确认 LLM
    已配置（无凭据时由模型网关显式报错，本函数不吞掉）。
    """
    from django.conf import settings

    root = settings.TRANSCRIPTS_DIR
    with assert_readonly(root):
        videos = load_transcripts(root)
        model = _current_model()
        if force:
            ClaimExtraction.objects.all().delete()
            Claim.objects.all().delete()
            RejectedClaim.objects.all().delete()

        processed = 0
        failed = 0
        skipped = 0
        for video in videos:
            fp = _fingerprint_of(video)
            cached = ClaimExtraction.objects.filter(bv=video.bv).first()
            if (
                cached is not None
                and cached.llm_success
                and cached.fingerprint == fp.fingerprint
            ):
                skipped += 1
                continue
            if limit is not None and processed + failed >= limit:
                break

            text = normalize_transcript(video.text)
            product = extract_video_claims(
                video, text, chunk_transcript(text), chat=chat, model=model
            )
            if product is None:
                failed += 1
                logger.warning("LLM 抽取失败，不写缓存，下次重试: %s", video.bv)
                continue
            _persist_video(video, product)
            processed += 1

        refresh_relations()
        return {
            "total_videos": len(videos),
            "processed": processed,
            "failed": failed,
            "skipped": skipped,
        }


def record_pipeline_run(kind: str, **counts) -> PipelineRun:
    """记录一次管线运行；与上一条同日同量的 update 记录去重（沿用 changelog 行为）。"""
    run = PipelineRun.objects.create(kind=kind, finished_at=timezone.now(), **counts)
    if kind == PipelineRun.Kind.UPDATE:
        previous = (
            PipelineRun.objects.filter(kind=kind, status=PipelineRun.Status.OK)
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
            return previous
    return run
