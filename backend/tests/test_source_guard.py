from pathlib import Path

import pytest

from apps.kb.ingest.source_guard import SourceMutatedError, assert_readonly, snapshot


def _mk(root: Path):
    body = "## [2026-11-30 标题](https://x/y)\n\n正文\n"
    (root / "2026-11.md").write_text(body, encoding="utf-8")
    # 爬虫的断点状态文件：不发布，但绝不可被入库逻辑清理
    (root / "manifest.jsonl").write_text('{"bv":"BV1aaa"}\n', encoding="utf-8")


def test_snapshot_covers_state_files(tmp_path):
    _mk(tmp_path)
    snap = snapshot(tmp_path)
    assert set(snap) == {"2026-11.md", "manifest.jsonl"}


def test_unchanged_directory_passes(tmp_path):
    _mk(tmp_path)
    with assert_readonly(tmp_path):
        pass


def test_content_mutation_detected(tmp_path):
    _mk(tmp_path)
    target = tmp_path / "2026-11.md"
    with pytest.raises(SourceMutatedError, match="内容变化"):
        with assert_readonly(tmp_path):
            target.write_text("被改写了\n", encoding="utf-8")


def test_deletion_detected(tmp_path):
    """护栏存在的首要理由就是防止 manifest.jsonl 这类文件被误删。"""
    _mk(tmp_path)
    with pytest.raises(SourceMutatedError, match="删除"):
        with assert_readonly(tmp_path):
            (tmp_path / "manifest.jsonl").unlink()


def test_addition_detected(tmp_path):
    _mk(tmp_path)
    with pytest.raises(SourceMutatedError, match="新增"):
        with assert_readonly(tmp_path):
            (tmp_path / "backup.json").write_text("{}", encoding="utf-8")


def test_nested_files_covered(tmp_path):
    _mk(tmp_path)
    sub = tmp_path / "index" / "deep"
    sub.mkdir(parents=True)
    (sub / "state.json").write_text("{}", encoding="utf-8")
    snap = snapshot(tmp_path)
    assert "index/deep/state.json" in snap


def test_missing_directory_fails_loudly(tmp_path):
    with pytest.raises(FileNotFoundError):
        with assert_readonly(tmp_path / "nope"):
            pass
