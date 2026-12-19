"""归属地数据文件的下载与校验（backend/tools/fetch_ip2region.py）。

不联网：取数入口与计时都是参数，这里给假的。守住的是「坏文件不落地」与
「不在慢源上干等」。
"""

import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location(
        "fetch_ip2region", REPO / "backend" / "tools" / "fetch_ip2region.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def fetcher(monkeypatch):
    module = _load()
    monkeypatch.setattr(module, "SHA256", hashlib.sha256(b"xdb-bytes").hexdigest())
    return module


def _serving(payload: bytes, *, per_read: int = 1 << 16):
    class Response(io.BytesIO):
        def read(self, size=-1):
            return super().read(min(size if size > 0 else per_read, per_read))

    def open_url(request, timeout=None):
        return contextlib.closing(Response(payload))

    return open_url


def test_a_verified_download_lands_at_the_destination(tmp_path, fetcher):
    dest = tmp_path / ".tools" / "ip2region_v4.xdb"
    assert fetcher.fetch(dest, open_url=_serving(b"xdb-bytes")) == dest
    assert dest.read_bytes() == b"xdb-bytes"
    assert sorted(p.name for p in dest.parent.iterdir()) == ["ip2region_v4.xdb"]


def test_a_tampered_download_is_refused_and_leaves_nothing(tmp_path, fetcher):
    """内容不符：报错退出，半截文件与目标文件都不留下。"""
    dest = tmp_path / "ip2region_v4.xdb"
    with pytest.raises(SystemExit):
        fetcher.fetch(dest, open_url=_serving(b"something-else"))
    assert not dest.exists()
    assert not dest.with_name(dest.name + ".part").exists()


def test_an_existing_verified_file_is_kept_without_downloading(tmp_path, fetcher):
    """构建上下文里带着校验过的文件时直接用，不联网。"""
    dest = tmp_path / "ip2region_v4.xdb"
    dest.write_bytes(b"xdb-bytes")
    before = dest.stat().st_mtime_ns

    def open_url(request, timeout=None):
        raise AssertionError("不应该联网")

    assert fetcher.fetch(dest, open_url=open_url) == dest
    assert dest.stat().st_mtime_ns == before


def test_a_damaged_existing_file_is_replaced(tmp_path, fetcher):
    """上次留下的半截文件不能冒充：校验不过就删掉重下。"""
    dest = tmp_path / "ip2region_v4.xdb"
    dest.write_bytes(b"half-of-a-file")
    fetcher.fetch(dest, open_url=_serving(b"xdb-bytes"))
    assert dest.read_bytes() == b"xdb-bytes"


def test_a_slow_source_is_abandoned_for_the_next_one(tmp_path, fetcher):
    """起头 1 MB 迟迟到不了就换源：不在慢源上等到超时。"""
    dest = tmp_path / "ip2region_v4.xdb"
    now = [0.0]

    def clock():
        now[0] += 5.0  # 每读一次都过去 5 秒：半 MB 没读完就超过了 20 秒
        return now[0]

    tried = []

    def open_url(request, timeout=None):
        tried.append(request.full_url)
        if len(tried) == 1:
            return contextlib.closing(io.BytesIO(b"x" * (1 << 19)))
        return contextlib.closing(io.BytesIO(b"xdb-bytes"))

    fetcher.fetch(dest, open_url=open_url, clock=clock)
    assert len(tried) == 2


def test_the_override_address_is_the_only_one_tried(tmp_path, fetcher, monkeypatch):
    """拉不动默认来源时可以把下载源指到别处：只试这一个地址，校验值不变。"""
    monkeypatch.setenv("IP2REGION_DOWNLOAD_URL", "https://example.com/mirror.xdb")
    tried = []

    def open_url(request, timeout=None):
        tried.append(request.full_url)
        return contextlib.closing(io.BytesIO(b"xdb-bytes"))

    fetcher.fetch(tmp_path / "ip2region_v4.xdb", open_url=open_url)
    assert tried == ["https://example.com/mirror.xdb"]


def test_every_source_serves_the_same_pinned_file():
    """提交号与校验值都是完整长度：短提交号或截断的校验值挡不住被替换的文件；
    所有来源指向的都是同一个提交下的同一个文件。"""
    module = _load()
    assert len(module.COMMIT) == 40 and all(c in "0123456789abcdef" for c in module.COMMIT)
    assert len(module.SHA256) == 64 and all(c in "0123456789abcdef" for c in module.SHA256)
    assert len(module.SOURCES) >= 2
    assert all(module.COMMIT in url and module.FILENAME in url for url in module.SOURCES)
