"""源目录只读护栏。

`data/transcripts/` 是爬虫的直接写入目标，且其中混有不可再生的断点状态文件
（2026-11-29 曾发生管线清理误删 manifest + backup + 索引的事故）。因此只读不是
「小心一点」的约定，而是必须在每次入库后核验的不变量。
"""

from contextlib import contextmanager
from pathlib import Path

from .fingerprint import sha256_file


def snapshot(root: Path) -> dict[str, str]:
    root = Path(root)
    return {
        str(p.relative_to(root)): sha256_file(p)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class SourceMutatedError(RuntimeError):
    pass


@contextmanager
def assert_readonly(root: Path):
    """进入时记录全目录哈希，退出时逐字节比对；任何变化立即抛错。"""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"语料源目录不存在：{root}")
    before = snapshot(root)
    yield before
    after = snapshot(root)

    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    if added or removed or changed:
        detail = "; ".join(
            [
                *(f"新增 {p}" for p in added),
                *(f"删除 {p}" for p in removed),
                *(f"内容变化 {p}" for p in changed),
            ]
        )
        raise SourceMutatedError(f"入库过程修改了只读源目录 {root}：{detail}")
