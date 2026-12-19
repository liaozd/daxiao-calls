"""归属地离线库的数据文件（specs/anonymous-asking「来源记录」）。

ip2region 的 IPv4 数据文件约 11 MB，不入库：按钉死的提交号下载并核对 sha256，
放在 `backend/.tools/`（gitignored）。镜像构建与本机开发共用这一份——本机只有
要跑真实解析的用例时才需要它（缺失时那几条用例明确跳过）。

用法（任意目录）::

    python backend/tools/fetch_ip2region.py

已存在且校验通过时不会重新下载。构建镜像时同一规则：构建上下文里带着这个文件
（`.dockerignore` 对它单独放行）就直接用，没有才下载。

下载来源按顺序试，全部核对同一个 sha256——来源不需要被信任，校验值才是关卡。
GitHub 的域名在国内网络下时通时不通、通了也慢，所以另列了两个中转；某个来源
迟迟送不出数据就换下一个，不在慢源上干等。都下不动时可用
`IP2REGION_DOWNLOAD_URL` 指向别的地址。更新数据时同步改 COMMIT 与 SHA256。
"""

import hashlib
import os
import sys
import time
import urllib.request
from pathlib import Path

COMMIT = "cbedc5162f6f6731ce94ce9b11af3205f5ccbe0d"
SHA256 = "b2a4513fb7f0a2fb4c7e17f47cb6628f5c7bf9a701678ebd49d09636ec861996"
FILENAME = "ip2region_v4.xdb"
_UPSTREAM = f"lionsoul2014/ip2region/{COMMIT}/data/{FILENAME}"
SOURCES = (
    f"https://api.github.com/repos/lionsoul2014/ip2region/contents/data/{FILENAME}?ref={COMMIT}",
    f"https://raw.githubusercontent.com/{_UPSTREAM}",
    f"https://gh-proxy.com/https://raw.githubusercontent.com/{_UPSTREAM}",
    f"https://ghproxy.net/https://raw.githubusercontent.com/{_UPSTREAM}",
)

# 慢源的判定：起头 1 MB 超过这个秒数还没到齐就换源；单个来源的总时长另有上限
FIRST_MEGABYTE_SECONDS = 20.0
BUDGET_SECONDS = 300.0

DEFAULT_DEST = Path(__file__).resolve().parent.parent / ".tools" / FILENAME


def digest_of(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _download(url: str, part: Path, *, open_url, clock=time.monotonic) -> str:
    """边下边算 sha256；起头太慢或超过总时长就放弃这个来源。"""
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github.raw+json"})
    digest = hashlib.sha256()
    received = 0
    started = clock()
    with open_url(request, timeout=60) as response, part.open("wb") as out:
        while chunk := response.read(1 << 16):
            digest.update(chunk)
            out.write(chunk)
            received += len(chunk)
            elapsed = clock() - started
            if elapsed > FIRST_MEGABYTE_SECONDS and received < 1 << 20:
                raise TimeoutError(f"起头太慢：{elapsed:.0f} 秒只收到 {received} 字节")
            if elapsed > BUDGET_SECONDS:
                raise TimeoutError(f"超过 {BUDGET_SECONDS:.0f} 秒：已收到 {received} 字节")
    return digest.hexdigest()


def fetch(dest: Path, *, open_url=urllib.request.urlopen, clock=time.monotonic) -> Path:
    """把数据文件放到 dest：已有的那份校验通过就不动，否则下载；都不成则报错退出。"""
    if dest.is_file():
        if digest_of(dest) == SHA256:
            return dest
        dest.unlink()  # 半截或损坏的旧文件不能冒充
    override = os.environ.get("IP2REGION_DOWNLOAD_URL")
    urls = (override,) if override else SOURCES
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    errors: list[str] = []
    for url in urls:
        try:
            digest = _download(url, part, open_url=open_url, clock=clock)
            if digest != SHA256:
                raise ValueError(f"sha256 不符：{digest}")
        except Exception as exc:  # 网络错误、坏文件都只是「这一个来源没成」
            errors.append(f"{url}: {exc}")
            part.unlink(missing_ok=True)
            continue
        part.replace(dest)
        return dest
    sys.exit("归属地数据文件没有下载成功：\n  " + "\n  ".join(errors))


def main() -> int:
    dest = DEFAULT_DEST
    before = dest.is_file()
    fetch(dest)
    print("已存在且校验通过：" if before else "已下载并核对 sha256：", dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
