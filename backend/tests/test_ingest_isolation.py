"""只读红线与失败隔离。

两条不变量：
* 源语料目录逐字节不变 —— 其中混着不可再生的爬虫断点文件（2026-11-29 有误删事故），
  所以断言用测试自己前后各拍一次快照，而不是依赖 `assert_readonly` 的内部校验。
* 单个源文件坏掉不阻断整批 —— 坏文件被记原因并跳过，其余照常入库，状态为 partial。

坏文件一律在 `tmp_path` 里造，绝不碰真实的 `data/transcripts/`。
"""

from pathlib import Path

import pytest
from django.conf import settings

from apps.kb.ingest.persist import ingest_corpus
from apps.kb.ingest.source_guard import snapshot
from apps.kb.models import Chunk, Document

pytestmark = pytest.mark.db

PARSER = "md_transcript-test"


def _month_file(*, bv: str, title: str, day: str, body: str) -> str:
    url = f"https://www.bilibili.com/video/{bv}"
    return (
        f"## [{day} {title}]({url})\n"
        "\n"
        f"**BV**: {bv} ｜ **发布**: {day} ｜ **时长**: 03:21 ｜ **字幕**: ai-zh"
        f" ｜ [原始出处]({url})\n"
        "\n"
        f"{body}\n"
    )


def _ingest(root, **kwargs):
    return ingest_corpus(
        root=root,
        corpus_key="lidaxiao",
        parser_version=PARSER,
        embedding_model="",
        target_chars=400,
        embed=None,
        **kwargs,
    )


@pytest.mark.django_db
def test_source_directory_untouched_including_crawler_state_files(tmp_path):
    """非月度状态文件不是入库输入，但 MUST 原样保留 —— 这正是事故的成因。"""
    (tmp_path / "2026-01.md").write_text(
        _month_file(bv="BV1aaaaaaaa", title="一月", day="2026-01-05", body="正文一"),
        encoding="utf-8",
    )
    (tmp_path / "manifest.jsonl").write_text('{"bv":"BV1aaaaaaaa"}\n', encoding="utf-8")
    (tmp_path / "backup").mkdir()
    (tmp_path / "backup" / "2025-12.md.bak").write_text("旧备份", encoding="utf-8")

    before = snapshot(tmp_path)
    report = _ingest(tmp_path)
    after = snapshot(tmp_path)

    assert report.documents_written == 1
    assert before == after
    assert (tmp_path / "manifest.jsonl").exists()
    assert (tmp_path / "backup" / "2025-12.md.bak").exists()


@pytest.mark.django_db
def test_corrupt_file_does_not_block_the_batch(tmp_path):
    (tmp_path / "2026-01.md").write_text(
        _month_file(bv="BV1aaaaaaaa", title="一月", day="2026-01-05", body="正文一"),
        encoding="utf-8",
    )
    # 非法 UTF-8：读文件阶段就炸，与解析规则无关
    (tmp_path / "2026-02.md").write_bytes(b"\xff\xfe broken bytes")

    report = _ingest(tmp_path)

    assert report.documents_written == 1
    assert report.status == "partial"
    assert any(issue["source"] == "2026-02.md" for issue in report.issues)
    assert Document.objects.filter(external_id="BV1aaaaaaaa").exists()


@pytest.mark.django_db
def test_document_without_bv_is_rejected_whole(tmp_path):
    """缺 BV 就无从溯源：整篇拒收，MUST NOT 收下再补一个假标识。"""
    (tmp_path / "2026-01.md").write_text(
        "## [2026-01-05 无编号](https://www.bilibili.com/video/x)\n\n正文一\n",
        encoding="utf-8",
    )
    (tmp_path / "2026-02.md").write_text(
        _month_file(bv="BV1bbbbbbbb", title="二月", day="2026-02-05", body="正文二"),
        encoding="utf-8",
    )

    report = _ingest(tmp_path)

    assert report.documents_written == 1
    assert report.documents_parsed == 1
    assert any("BV" in issue["reason"] for issue in report.issues)
    assert Document.objects.count() == 1


@pytest.mark.django_db
def test_all_files_failing_leaves_no_shell_records(tmp_path):
    (tmp_path / "2026-01.md").write_bytes(b"\xff\xfe broken")
    (tmp_path / "2026-02.md").write_bytes(b"\xff\xfe broken too")

    report = _ingest(tmp_path)

    assert report.status == "failed"
    assert report.documents_written == 0
    assert Document.objects.count() == 0
    assert Chunk.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.skipif(
    not Path(settings.TRANSCRIPTS_DIR).is_dir(), reason="仓库内转录目录不存在"
)
def test_real_transcripts_directory_untouched():
    """真实语料目录跑一遍完整入库后必须逐字节不变，且 manifest.jsonl 仍在。"""
    root = Path(settings.TRANSCRIPTS_DIR)
    before = snapshot(root)

    report = _ingest(root)

    assert report.documents_written > 0
    assert snapshot(root) == before
    assert (root / "manifest.jsonl").exists()
