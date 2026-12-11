"""跨测试模块共享的装置：合成数据集环境与假模型。"""

import json
from pathlib import Path
from unittest.mock import patch as mock_patch

import pytest
from django.test import override_settings

from apps.agent.services import llm as llm_module
from apps.claims.validation import validate_llm_claims

PARITY = Path(__file__).resolve().parent / "fixtures" / "parity"
DATASET = PARITY / "dataset"
DATASET_CALLS = json.loads((DATASET / "calls.json").read_text(encoding="utf-8"))["calls"]


def _normalized_text(bv: str) -> str:
    from apps.claims.extraction_cache import normalize_transcript
    from apps.claims.pipeline import load_transcripts

    video = next(v for v in load_transcripts(_transcripts_dir()) if v.bv == bv)
    return normalize_transcript(video.text)


def _transcripts_dir() -> Path:
    return DATASET / "transcripts"


def _index_json() -> Path:
    return DATASET / "index.json"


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


class DatasetChat:
    """按数据集里已发布的观点重放「模型输出」：验证器再跑一遍得到同样的观点。"""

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

        from apps.agent.services.llm import ChatResult, Usage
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
        return ChatResult(
            text=json.dumps([_model_view(call) for call in validated.calls], ensure_ascii=False),
            usage=Usage(input_tokens=11, output_tokens=7, cost_micros=42),
            model="parity-model",
        )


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
