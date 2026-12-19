"""doctor 自检命令的无数据库部分。

数据库相关的检查项只在真实连接下有意义，这里只锁定纯逻辑：
版本号解析（决定 HNSW 是否可用）、语料目录探测、归属地库在位、样式产物新旧判断。
"""

import os
from pathlib import Path

from django.conf import settings

from apps.kb.management.commands.doctor import (
    FAIL,
    PASS,
    PGVECTOR_MIN,
    WARN,
    Command,
    _version_tuple,
)


class _override:
    """临时改写 settings，不依赖 pytest-django 的 db 夹具。"""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.saved = {}

    def __enter__(self):
        for key, value in self.kwargs.items():
            self.saved[key] = getattr(settings, key)
            setattr(settings, key, value)
        return self

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            setattr(settings, key, value)
        return False


# 一套完整凭据：LLM 检查项要区分「缺对话模型」和「缺嵌入模型」两种事实
FULL_LLM = {
    "base_url": "https://example.com/v1",
    "api_key": "sk-test",
    "model": "qwen-max",
    "embedding_model": "bge-m3",
}


# ------------------------------------------------------- pgvector 版本比较


def test_version_tuple_parses_release_forms():
    assert _version_tuple("0.5.0") == (0, 5, 0)
    assert _version_tuple("0.8.1") == (0, 8, 1)
    assert _version_tuple("1.0") == (1, 0, 0)


def test_version_tuple_pads_short_forms():
    """补足三段：否则 (0, 5) 在元组比较下小于 (0, 5, 0)，恰好达标的版本会被误拒。"""
    assert _version_tuple("0.5") >= PGVECTOR_MIN
    assert _version_tuple("1") >= PGVECTOR_MIN


def test_version_tuple_ignores_non_numeric_suffix():
    """打包版本常带后缀，不得因此把可用扩展判成不满足。"""
    assert _version_tuple("0.7.0rc1") == (0, 7, 0)
    assert _version_tuple("0.5.0-dev") == (0, 5, 0)


def test_pgvector_min_rejects_versions_without_hnsw():
    """低于 0.5.0 没有 HNSW：此时必须提示改用 IVFFlat，而不是让建索引失败。"""
    assert _version_tuple("0.4.4") < PGVECTOR_MIN
    assert _version_tuple("0.5.0") >= PGVECTOR_MIN
    assert _version_tuple("0.8.0") >= PGVECTOR_MIN


# ------------------------------------------------------- 归属地离线库


def test_geo_check_passes_when_data_file_is_present(tmp_path):
    data = tmp_path / "ip2region_v4.xdb"
    data.write_bytes(b"x" * 4096)
    with _override(IP2REGION_XDB=data):
        assert Command()._check_geo()[0] == PASS


def test_geo_check_warns_when_data_file_is_missing(tmp_path):
    """缺库只让归属地记「未知」、不挡提问：是警告而不是失败，doctor 不因此非零退出。"""
    with _override(IP2REGION_XDB=tmp_path / "missing.xdb"):
        status, _item, detail = Command()._check_geo()
    assert status == WARN
    assert "runbook" in detail


# ------------------------------------------------------- 语料目录


def test_corpus_check_passes_on_real_repo(tmp_path):
    root = tmp_path / "transcripts"
    root.mkdir()
    (root / "2026-01.md").write_text("## x\n", encoding="utf-8")
    (root / "manifest.jsonl").write_text('{"bv": "BV1"}\n', encoding="utf-8")
    with _override(TRANSCRIPTS_DIR=str(root)):
        status, _, detail = Command()._check_corpus()
    assert status == PASS
    assert "月度文件 1 个" in detail
    assert "manifest.jsonl 1 行" in detail


def test_corpus_check_warns_when_manifest_missing(tmp_path):
    """manifest 是爬虫断点续跑的事实源，缺失要报警但不能阻断入库。"""
    root = tmp_path / "transcripts"
    root.mkdir()
    (root / "2026-01.md").write_text("## x\n", encoding="utf-8")
    with _override(TRANSCRIPTS_DIR=str(root)):
        status, _, detail = Command()._check_corpus()
    assert status == WARN
    assert "manifest.jsonl" in detail


def test_corpus_check_accepts_missing_manifest_on_read_only_mount(tmp_path, monkeypatch):
    """部署主机挂的是只读语料卷：爬虫不在那里跑，本就不该有 manifest，不该报警。"""
    root = tmp_path / "transcripts"
    root.mkdir()
    (root / "2026-01.md").write_text("## x\n", encoding="utf-8")
    monkeypatch.setattr("apps.kb.management.commands.doctor.os.access", lambda *args: False)
    with _override(TRANSCRIPTS_DIR=str(root)):
        status, _, detail = Command()._check_corpus()
    assert status == PASS
    assert "只读" in detail


def test_corpus_check_fails_when_dir_absent(tmp_path):
    with _override(TRANSCRIPTS_DIR=str(tmp_path / "nope")):
        status, _, detail = Command()._check_corpus()
    assert status == FAIL
    assert "不得移动" in detail


def test_corpus_check_fails_when_no_monthly_files(tmp_path):
    root = tmp_path / "transcripts"
    root.mkdir()
    (root / "README.md").write_text("x", encoding="utf-8")
    with _override(TRANSCRIPTS_DIR=str(root)):
        status, _, _ = Command()._check_corpus()
    assert status == FAIL


def test_corpus_check_sees_committed_transcripts():
    """仓库里已提交的语料必须能被找到——这是新克隆上唯一能验的事实。"""
    with _override(TRANSCRIPTS_DIR=str(Path(settings.TRANSCRIPTS_DIR))):
        status, _, detail = Command()._check_corpus()
    assert status != FAIL
    assert "月度文件" in detail


# ------------------------------------------------------- 样式产物


def _write_css(root: Path, *, built: bool, stale: bool = False) -> Path:
    (root / "assets" / "css").mkdir(parents=True)
    (root / "static" / "css").mkdir(parents=True)
    source = root / "assets" / "css" / "app.src.css"
    source.write_text("@import 'tailwindcss';", encoding="utf-8")
    if built:
        artifact = root / "static" / "css" / "app.css"
        artifact.write_text(".x{}", encoding="utf-8")
        if stale:
            os.utime(artifact, (source.stat().st_atime - 10, source.stat().st_mtime - 10))
    return source


def test_css_check_passes_when_artifact_is_fresh(tmp_path):
    _write_css(tmp_path, built=True)
    with _override(BASE_DIR=tmp_path):
        status, _, _ = Command()._check_css()
    assert status == PASS


def test_css_check_warns_when_artifact_missing(tmp_path):
    _write_css(tmp_path, built=False)
    with _override(BASE_DIR=tmp_path):
        status, _, detail = Command()._check_css()
    assert status == WARN
    assert "css:build" in detail


def test_css_check_warns_when_artifact_is_stale(tmp_path):
    """源文件改过但没重新构建，是最容易漏掉的一类静默失效。"""
    _write_css(tmp_path, built=True, stale=True)
    with _override(BASE_DIR=tmp_path):
        status, _, detail = Command()._check_css()
    assert status == WARN
    assert "旧" in detail


def test_css_check_fails_when_source_missing(tmp_path):
    (tmp_path / "static" / "css").mkdir(parents=True)
    with _override(BASE_DIR=tmp_path):
        status, _, _ = Command()._check_css()
    assert status == FAIL


# ------------------------------------------------------- LLM 凭据


def test_llm_check_names_every_missing_key():
    """缺凭据时要点名缺哪几个，否则用户要去猜环境变量名。"""
    partial = {**FULL_LLM, "base_url": "", "api_key": ""}
    with _override(LLM=partial):
        status, _, detail = Command()._check_llm()
    assert status == WARN
    assert "LLM_BASE_URL" in detail
    assert "LLM_API_KEY" in detail
    assert "LLM_MODEL" not in detail


def test_llm_check_warns_on_missing_embedding_model():
    with _override(LLM={**FULL_LLM, "embedding_model": ""}):
        status, _, detail = Command()._check_llm()
    assert status == WARN
    assert "EMBEDDING_MODEL" in detail


def test_llm_check_passes_when_fully_configured():
    with _override(LLM=FULL_LLM):
        status, _, detail = Command()._check_llm()
    assert status == PASS
    assert "qwen-max" in detail
