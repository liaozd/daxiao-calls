"""抽取管线与命令的数据库层测试（tasks 3.1–3.11）。

用黄金数据集的合成转录 + 假模型替身驱动完整管线：抽取落库、缓存跳过、
失败重试、指纹失效停止发布、update 全流程（行情同步 / 年度统计 / 摘要 /
运行记录）。数据来源全部是仓库内夹具，不碰真实语料目录。
"""

import json
from pathlib import Path
from unittest.mock import patch as mock_patch

import pytest
from django.contrib import admin as django_admin
from django.core.management import CommandError, call_command
from django.test import override_settings

from apps.agent.services import llm as llm_module
from apps.claims.models import Claim, ClaimExtraction, PipelineRun, RejectedClaim, YearReport
from apps.claims.pipeline import load_transcripts, published_claims, run_extraction
from apps.claims.validation import validate_llm_claims

PARITY = Path(__file__).resolve().parent / "fixtures" / "parity"
DATASET = PARITY / "dataset"

pytestmark = pytest.mark.django_db

DATASET_CALLS = json.loads((DATASET / "calls.json").read_text(encoding="utf-8"))["calls"]


def _transcripts_dir() -> Path:
    return DATASET / "transcripts"


def _index_json() -> Path:
    return DATASET / "index.json"


@pytest.fixture
def dataset_env():
    """把语料与行情指到合成数据集；金标目录指到数据集自带的金标。"""
    with override_settings(
        TRANSCRIPTS_DIR=_transcripts_dir(),
        INDEX_JSON=_index_json(),
        GOLD_DIR=DATASET / "gold",
    ):
        yield


FAKE_LLM = {
    "base_url": "https://example.invalid",
    "api_key": "fake-key",
    "model": "parity-model",
    "embedding_model": "",
    "embedding_dimensions": 1024,
    "temperature": 0.0,
    "seed": 42,
}


@pytest.fixture
def fake_llm(dataset_env):
    """占位凭据 + 打在网关上的假模型：命令层走真实代码路径，模型调用可断言。"""
    chat = DatasetChat()
    with override_settings(LLM=FAKE_LLM):
        with mock_patch.object(llm_module, "chat", chat):
            yield chat


class DatasetChat:
    """按数据集里已发布的观点重放「模型输出」：验证器再跑一遍得到同样的观点。

    键缺失分支（quote 缺失等）不重放——那些是 rejected 条目，单独的用例造。
    """

    def __init__(self, *, fail_bv: set[str] | None = None):
        self.fail_bv = fail_bv or set()
        self.calls = 0

    def __call__(self, messages, **kwargs):
        self.calls += 1
        system = messages[0]["content"]
        assert "证券市场内容分析器" in system
        user = messages[1]["content"]
        bv = next(line for line in user.splitlines() if line.startswith("BV: "))[4:]
        if bv in self.fail_bv:
            raise RuntimeError("LLM 网关超时")

        from apps.claims.types import VideoRecord

        text = _normalized_text(bv)
        raw_items = []
        for row in DATASET_CALLS:
            if row["bv"] != bv:
                continue
            raw_items.append(_raw_from_ts(row))
        validated = validate_llm_claims(
            raw_items,
            VideoRecord(
                bv=bv,
                date=_date_of(bv),
                title="t",
                duration="",
                subtitle="",
                source_file="x",
                text="unused",
            ),
            text,
            "parity-model",
            "2026-12-11T00:00:00.000Z",
        )
        from apps.agent.services.llm import ChatResult, Usage

        # 每块一条响应；重叠块重放会去重，结果与数据集一致
        return ChatResult(
            text=json.dumps([_model_view(call) for call in validated.calls], ensure_ascii=False),
            usage=Usage(input_tokens=11, output_tokens=7, cost_micros=42),
            model="parity-model",
        )


def _normalized_text(bv: str) -> str:
    from apps.claims.extraction_cache import normalize_transcript

    video = next(v for v in load_transcripts(_transcripts_dir()) if v.bv == bv)
    return normalize_transcript(video.text)


def _date_of(bv: str) -> str:
    return next(row["date"] for row in DATASET_CALLS if row["bv"] == bv)


def _raw_from_ts(row: dict) -> dict:
    """从数据集观点反推「模型原始输出」的形状。"""
    side = row.get("side")
    return {
        "quote": row["quote"],
        "corrected": row.get("corrected"),
        "type": row["type"],
        "indexLevel": row.get("indexLevel"),
        "side": {"up": "向上", "down": "向下"}.get(side) if side else None,
        "direction": row["direction"],
        "confidence": row["confidence"],
        "reason": row.get("reason") or "",
        "speaker": row.get("speaker") or "李大霄",
        "claimStatus": row.get("claimStatus") or "confirmed",
        "subject": row.get("subject") or "未知",
        "horizon": row.get("horizon") or "未声明",
        "condition": row.get("condition") or None,
        "certainty": row.get("certainty") or "未知",
        "isRecap": bool(row.get("isRecap")),
        "supersedes": row.get("supersedesHint") or None,
    }


def _model_view(call):
    """校验后的观点 → 模型 JSON 视图（quote 用原写法，ASR 纠正时给 corrected）。"""
    return {
        "quote": call.corrected or call.quote,
        "corrected": call.corrected,
        "type": call.type.value,
        "indexLevel": call.index_level,
        "side": {"up": "向上", "down": "向下"}.get(call.side) if call.side else None,
        "direction": call.direction.value,
        "confidence": call.confidence,
        "reason": call.reason,
        "speaker": call.speaker.value,
        "claimStatus": call.claim_status.value,
        "subject": call.subject.value,
        "horizon": call.horizon.value,
        "condition": call.condition,
        "certainty": call.certainty.value,
        "isRecap": call.is_recap,
        "supersedes": call.supersedes_hint,
    }


# ---------------------------------------------------------------- 抽取运行器


def test_no_credentials_errors_without_writing(dataset_env):
    with pytest.raises(CommandError, match="LLM 未配置"):
        call_command("extract")
    assert Claim.objects.count() == 0
    assert ClaimExtraction.objects.count() == 0


def test_extract_persists_claims_cache_and_rejections(dataset_env):
    chat = DatasetChat()
    result = run_extraction(chat=chat)

    assert result["total_videos"] == 9
    assert result["processed"] == 9
    assert result["failed"] == 0
    # 全部数据集观点落库（含 needs_review；rejected 在数据集中没有原始条目）
    assert Claim.objects.count() == len(DATASET_CALLS)
    assert ClaimExtraction.objects.filter(llm_success=True, is_current=True).count() == 9
    # 已发布口径 == 数据集 calls.json
    got = {
        (row.bv, row.quote_start): row.quote
        for row in published_claims()
    }
    want = {(row["bv"], row["quoteStart"]): row["quote"] for row in DATASET_CALLS}
    assert got == want
    # 改口关系回填：2024 年的看空观点回链 2019 年的 2440 点看多
    assert Claim.objects.filter(supersedes="上证指数|2440|看多").count() == 1
    # 第二次运行：缓存全部命中，零模型调用
    chat = DatasetChat()
    result = run_extraction(chat=chat)
    assert result["skipped"] == 9 and chat.calls == 0


def test_failed_video_not_cached_and_retried(dataset_env):
    chat = DatasetChat(fail_bv={"BV1par000001"})
    result = run_extraction(chat=chat)
    assert result["processed"] == 8 and result["failed"] == 1
    assert not ClaimExtraction.objects.filter(bv="BV1par000001").exists()
    assert Claim.objects.filter(bv="BV1par000001").count() == 0

    result = run_extraction(chat=DatasetChat())
    assert result["processed"] == 1 and result["failed"] == 0
    assert Claim.objects.filter(bv="BV1par000001").count() == 3


def test_prompt_change_invalidates_and_stops_publishing(dataset_env):
    run_extraction(chat=DatasetChat())
    # 模拟「Prompt 版本升级后指纹不再匹配」：直接改写缓存行指纹
    extraction = ClaimExtraction.objects.get(bv="BV1par000001")
    extraction.fingerprint = "stale"
    extraction.save(update_fields=["fingerprint"])
    from apps.claims.pipeline import invalidate_stale

    videos = load_transcripts(_transcripts_dir())
    invalidated = invalidate_stale(videos)
    assert invalidated == 1
    assert not ClaimExtraction.objects.get(bv="BV1par000001").is_current
    # 该视频的观点立即停止发布，其余不受影响
    assert published_claims().filter(bv="BV1par000001").count() == 0
    assert published_claims().count() == len(DATASET_CALLS) - 3
    # 重抽后恢复
    run_extraction(chat=DatasetChat())
    assert published_claims().filter(bv="BV1par000001").count() == 3


def test_source_directory_stays_readonly(dataset_env):
    from apps.kb.ingest.source_guard import snapshot

    before = snapshot(_transcripts_dir())
    run_extraction(chat=DatasetChat())
    assert snapshot(_transcripts_dir()) == before


# ---------------------------------------------------------------- update 命令


def test_update_blocks_without_gold_gate(dataset_env):
    with override_settings(GOLD_DIR=DATASET / "gold-empty"):
        with pytest.raises(CommandError, match="金标标注未完成"):
            call_command("update")
    # 失败的运行也留痕（审计口径）
    assert PipelineRun.objects.filter(status=PipelineRun.Status.FAILED).count() == 1


def test_update_full_flow(fake_llm):
    call_command("update", "--skip-gate")

    # 行情入库（数据集 index.json → IndexBar）
    from apps.kb.models import IndexBar

    dataset_bars = json.loads(_index_json().read_text())
    assert IndexBar.objects.count() == len(dataset_bars)

    # 运行记录：成功、含全部计数
    run = PipelineRun.objects.get(kind=PipelineRun.Kind.UPDATE, status=PipelineRun.Status.OK)
    assert run.videos_total == 9
    assert run.processed == 9
    assert run.claims_published == len(DATASET_CALLS)
    assert run.index_updated_at is not None

    # 年度摘要：每个有观点的年度都有事实指纹；空年度（2023）摘要为空
    years = {report.year: report for report in YearReport.objects.all()}
    assert set(years) == {2019, 2020, 2021, 2023, 2024, 2026}
    assert years[2023].summary == "" and years[2023].summary_fingerprint


def test_update_twice_dedupes_changelog(fake_llm):
    call_command("update", "--skip-gate")
    call_command("update", "--skip-gate")
    # 同日同量：第二条更新记录被去重，只剩一条
    ok_runs = PipelineRun.objects.filter(kind=PipelineRun.Kind.UPDATE, status=PipelineRun.Status.OK)
    assert ok_runs.count() == 1


def test_update_without_credentials_leaves_data_untouched(fake_llm):
    call_command("update", "--skip-gate")
    before_claims = Claim.objects.count()
    from apps.claims.pipeline import invalidate_stale

    invalidate_stale(load_transcripts(_transcripts_dir()))  # no-op，保证可调用
    # 无凭据时明确失败且不改已发布数据
    with override_settings(
        LLM={"base_url": "", "api_key": "", "model": "", "embedding_model": "",
             "embedding_dimensions": 1024, "temperature": 0.0, "seed": 42}
    ):
        with pytest.raises(CommandError):
            call_command("update", "--skip-gate")
    assert Claim.objects.count() == before_claims
    assert published_claims().count() == before_claims


# ---------------------------------------------------------------- insights / gold / eval 命令


def test_insights_command_refreshes_fingerprints(fake_llm):
    call_command("update", "--skip-gate")
    YearReport.objects.all().delete()
    call_command("insights")
    assert YearReport.objects.count() == 6
    # 无凭据路径：只刷指纹，不生成 LLM 摘要
    assert all(report.summary == "" for report in YearReport.objects.all())


def test_gold_command_writes_templates_without_overwrite(dataset_env, tmp_path):
    with override_settings(GOLD_DIR=tmp_path / "gold"):
        call_command("gold", "--target", "6")
        index = json.loads((tmp_path / "gold" / "index.json").read_text())
        expected = json.loads((PARITY / "expected" / "gold_selection.json").read_text())
        assert len(index["videos"]) == len(expected["selected"])
        # 已编辑模板不覆盖
        template = tmp_path / "gold" / "templates" / f"{index['videos'][0]['bv']}.json"
        data = json.loads(template.read_text())
        data["annotated"] = True
        template.write_text(json.dumps(data, ensure_ascii=False))
        call_command("gold", "--target", "6")
        assert json.loads(template.read_text())["annotated"] is True


def test_eval_command_blocks_without_annotations(dataset_env):
    with override_settings(GOLD_DIR=DATASET / "gold-empty"):
        with pytest.raises(CommandError, match="金标标注未完成"):
            call_command("eval")


def test_eval_command_reports_metrics(fake_llm):
    call_command("update", "--skip-gate")
    out = Path("tests") / "_eval-out.json"
    with override_settings(GOLD_DIR=DATASET / "gold"):
        call_command("eval", "--out", str(out))
    payload = json.loads(out.read_text())
    assert payload["recall"] == 100  # 数据集观点即按金标可对齐的产出
    out.unlink(missing_ok=True)


# ---------------------------------------------------------------- 后台注册（3.10）


def test_admin_models_registered():
    for model in (Claim, ClaimExtraction, RejectedClaim, YearReport, PipelineRun):
        assert django_admin.site.is_registered(model)


def test_extract_command_with_limit_runs_pilot(fake_llm):
    """试点抽取不受金标门槛限制（specs/gold-evaluation「全量重抽门槛」）。"""
    call_command("extract", "--limit", "2")
    # 只处理了 2 个视频（按月度文件顺序）
    assert ClaimExtraction.objects.filter(llm_success=True).count() == 2


# ---------------------------------------------------------------- 页面投影（4.1 / 4.3）


def test_page_projection_from_database(fake_llm):
    """首页投影从数据库读取：验证数字与图表标注都来自真实入库数据。"""
    call_command("update", "--skip-gate")
    from apps.claims.pages import build_home_projection

    projection = build_home_projection()
    assert projection["hasCalls"] is True
    assert projection["hasIndex"] is True
    assert projection["videoCount"] == 9
    confirmed = sum(
        1
        for row in DATASET_CALLS
        if row.get("claimStatus") == "confirmed"
        and (row.get("speaker") or "李大霄") == "李大霄"
        and row["confidence"] >= 0.6
    )
    assert projection["confirmedCount"] == confirmed
    # 平局锚点出现在图表标注里
    anchor = next(m for m in projection["chart"]["markers"] if m["date"] == "2024-06-03")
    assert anchor["d30"] == 0.3 and anchor["d90"] == 1.3
    # 点位层存在且不含回顾/越界
    levels = {entry["level"] for entry in projection["points"]}
    assert 4000 in levels and 6124 not in levels and 45000 not in levels


def test_dataset_version_invalidates_cache(fake_llm):
    from apps.claims.pages import cached_projection, clear_projection_cache

    clear_projection_cache()
    call_command("update", "--skip-gate")

    counter = {"calls": 0}

    def build():
        counter["calls"] += 1
        return {"claims": Claim.objects.count()}

    first = cached_projection("test-key", build)
    second = cached_projection("test-key", build)
    assert first is second  # 版本未变：复用同一对象，build 只跑一次
    assert counter["calls"] == 1

    # 数据变化 → 版本变化 → 重建
    from apps.kb.models import IndexBar

    IndexBar.objects.create(
        date="2026-12-21", open=3600, high=3610, low=3590, close=3605
    )
    third = cached_projection("test-key", build)
    assert third["claims"] == Claim.objects.count()
    assert counter["calls"] == 2
    clear_projection_cache()
