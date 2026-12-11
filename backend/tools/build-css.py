"""样式构建（unify-django-app task 5.3）：Tailwind 官方独立可执行文件。

「Node 退出工具链」的样式侧：版本钉死的 Tailwind 独立二进制 + sha256 校验，
产物 `static/css/app.css` 入库 —— 服务器与镜像构建都不需要任何 Node。

用法（backend/ 下）::

    python tools/build-css.py          # 产物入库
    python tools/build-css.py --watch  # 本机开发监视

二进制缓存在 `backend/.tools/tailwindcss-*`（gitignored），已存在且校验通过时
不会重新下载。若构建机拉不动 GitHub，可用 `TAILWINDCSS_DOWNLOAD_URL` 指向镜像。
"""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
TOOLS_DIR = BACKEND / ".tools"
SOURCE_CSS = BACKEND / "assets" / "css" / "app.src.css"
OUTPUT_CSS = BACKEND / "static" / "css" / "app.css"

# 钉版本：v4.3.5 与既有设计令牌体系同代；升级时同步更新 SHA256SUMS
TAILWIND_VERSION = "v4.3.5"
RELEASE_BASE = f"https://github.com/tailwindlabs/tailwindcss/releases/download/{TAILWIND_VERSION}"
SUMS_URL = f"{RELEASE_BASE}/sha256sums.txt"

_PLATFORM_BINARY = {
    ("Darwin", "arm64"): "tailwindcss-macos-arm64",
    ("Darwin", "x86_64"): "tailwindcss-macos-x64",
    ("Linux", "x86_64"): "tailwindcss-linux-x64",
    ("Linux", "aarch64"): "tailwindcss-linux-arm64",
}


def _binary_name() -> str:
    system = platform.system()
    machine = platform.machine()
    name = _PLATFORM_BINARY.get((system, machine))
    if name is None:
        raise SystemExit(f"不支持的构建平台：{system} {machine}")
    return name


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remote_sums() -> dict[str, str]:
    import urllib.request

    with urllib.request.urlopen(SUMS_URL, timeout=30) as response:
        text = response.read().decode()
    sums: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            sums[parts[1]] = parts[0]
    return sums


def ensure_binary() -> Path:
    name = _binary_name()
    binary = TOOLS_DIR / name
    if binary.exists():
        return binary
    url = os.environ.get("TAILWINDCSS_DOWNLOAD_URL") or f"{RELEASE_BASE}/{name}"
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[css] 下载 {name}（{TAILWIND_VERSION}）…")
    import urllib.request

    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    expected = _remote_sums().get(name)
    actual = hashlib.sha256(data).hexdigest()
    if not expected or actual != expected:
        raise SystemExit(
            f"sha256 校验失败：下载的 {name} 与官方 {TAILWIND_VERSION} 清单不符"
            f"（expected={expected} actual={actual}）。若使用镜像请确认镜像可信。"
        )
    binary.write_bytes(data)
    binary.chmod(0o755)
    print(f"[css] 校验通过 {actual[:12]}… → {binary}")
    return binary


def build(*, watch: bool) -> int:
    if shutil.which("git") is None:  # pragma: no cover
        print("[css] 警告：git 不可用，无法核对仓库状态", file=sys.stderr)
    binary = ensure_binary()
    OUTPUT_CSS.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(binary),
        "-i",
        str(SOURCE_CSS),
        "-o",
        str(OUTPUT_CSS),
        "--minify",
    ]
    if watch:
        command.append("--watch")
    print("[css] 构建中…")
    result = subprocess.run(command)
    return result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true", help="监视样式变更（本机开发用）")
    return build(watch=parser.parse_args().watch)


if __name__ == "__main__":
    sys.exit(main())
