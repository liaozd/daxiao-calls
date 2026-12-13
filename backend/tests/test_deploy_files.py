"""部署件的静态核对（specs/production-operations；docs/runbook.md）。

部署件没有行为测试：本机默认没有容器守护进程，不在测试里模拟 compose 的合并与
渲染。这里守住几件不需要容器就成立的事——脚本语法正确、环境变量契约闭合、
入库的运维文件不含敏感形态。行为的实测在目标主机上做，步骤见运维手册。
"""

import re
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

SHELL_SCRIPTS = [
    Path("deploy.sh"),
    Path("update.sh"),
    Path("ops/verify.sh"),
    Path("ops/preflight.sh"),
    Path("ops/hooks/post-receive"),
]

# 面板站点配置：维护者整份粘贴进面板的稿子。面板不做变量替换，站点域名只能按字面
# 写入——这是「运维文件不带地址」的唯一例外，且只许是文件名里的那一个域名
NGINX_DIR = Path("ops/nginx")

# 入库的运维文件：手册与脚本一样会被人照抄，所以一并守红线
OPS_FILES = [
    Path("Dockerfile"),
    Path("Caddyfile"),
    Path("compose.prod.yaml"),
    Path(".env.example"),
    Path("deploy.sh"),
    Path("docs/runbook.md"),
    *sorted(path.relative_to(REPO) for path in (REPO / NGINX_DIR).glob("*.conf")),
    *SHELL_SCRIPTS,
]

# 被代码读取、但有意不进模板的变量：各自有默认值，不属于运行配置
UNLISTED_BY_DESIGN = {
    # compose 的原生变量；主机有本地覆盖时才需要，模板里以注释说明写法
    "COMPOSE_FILE",
    # pytest 专用：把测试库指到别处，不写则连 .env 所指的真实库
    "TEST_DATABASE_URL",
    # 样式构建工具的下载源覆盖
    "TAILWINDCSS_DOWNLOAD_URL",
}

# 回环、任意地址与云主机元数据服务：探测它们不等于暴露某个实例
ALLOWED_IPV4 = {"127.0.0.1", "0.0.0.0", "169.254.169.254", "100.100.100.200"}
# 公共服务端点：文档占位、代码托管、云主机元数据、镜像与包仓库
ALLOWED_HOSTNAMES = {
    "example.com",
    "github.com",
    "metadata.tencentyun.com",
    "registry-1.docker.io",
    "ghcr.io",
    "pypi.tuna.tsinghua.edu.cn",
}


def _read(name: Path) -> str:
    return (REPO / name).read_text(encoding="utf-8")


def _template_keys() -> set[str]:
    return set(re.findall(r"^([A-Z][A-Z0-9_]+)=", _read(Path(".env.example")), flags=re.M))


def _consumed_names() -> dict[str, set[str]]:
    """所有会读环境变量的位置：settings 与代码、编排文件、脚本。"""
    consumers: dict[str, set[str]] = {}

    def add(name: str, where: str) -> None:
        consumers.setdefault(name, set()).add(where)

    py_files = [
        path
        for path in (REPO / "backend").rglob("*.py")
        if not {".venv", "tests", "migrations", "staticfiles"} & set(path.parts)
    ]
    readers = [
        re.compile(r"\benv(?:_int|_bool)?\(\s*['\"]([A-Z][A-Z0-9_]+)['\"]"),
        re.compile(r"\b_repo_path\(\s*['\"]([A-Z][A-Z0-9_]+)['\"]"),
        re.compile(r"os\.environ(?:\.get\(|\[)\s*['\"]([A-Z][A-Z0-9_]+)['\"]"),
    ]
    for path in py_files:
        text = path.read_text(encoding="utf-8")
        for pattern in readers:
            for match in pattern.finditer(text):
                add(match.group(1), str(path.relative_to(REPO)))

    shell_files = [REPO / "compose.prod.yaml", *(REPO / name for name in SHELL_SCRIPTS)]
    shell_patterns = [
        re.compile(r"\$\{([A-Z][A-Z0-9_]+)[:}]"),
        re.compile(r"env_value\s+([A-Z][A-Z0-9_]+)"),
    ]
    for path in shell_files:
        text = path.read_text(encoding="utf-8")
        for pattern in shell_patterns:
            for match in pattern.finditer(text):
                add(match.group(1), str(path.relative_to(REPO)))
    return consumers


@pytest.mark.parametrize("name", SHELL_SCRIPTS, ids=lambda name: str(name))
def test_shell_script_parses_and_is_executable(name: Path) -> None:
    """脚本至少要能被解析，且带执行位——钩子与发布命令都靠执行位被直接调用。"""
    result = subprocess.run(["/bin/bash", "-n", str(REPO / name)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert stat.S_IXUSR & (REPO / name).stat().st_mode, f"{name} 缺少执行位"


def test_env_template_lists_every_consumed_variable() -> None:
    """代码、编排、脚本读了而模板里没有的变量：使用者无从得知它存在。"""
    missing = set(_consumed_names()) - _template_keys() - UNLISTED_BY_DESIGN
    assert not missing, f".env.example 缺少：{sorted(missing)}"


def test_env_template_has_no_orphan_variable() -> None:
    """模板里列了却没有任何地方读的变量：改了不生效，比不列更糟。"""
    orphan = _template_keys() - set(_consumed_names())
    assert not orphan, f".env.example 里无人读取：{sorted(orphan)}"


def _allowed_hostnames(name: Path) -> set[str]:
    """面板站点配置另放行文件名里的站点域名；其余文件只认公共服务端点。"""
    if name.parent == NGINX_DIR:
        return ALLOWED_HOSTNAMES | {name.name.removesuffix(".conf").lower()}
    return ALLOWED_HOSTNAMES


def test_ops_files_carry_no_instance_address() -> None:
    """主机与依赖的地址只进服务器上的 .env；入库文件里只允许回环、元数据与公共服务端点，
    面板站点配置另加它自己的站点域名。"""
    ipv4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
    # 只认常见顶级域：`manage.py`、`daxiao.run.<id>` 这类带点的名字不是地址
    hostname = re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|net|org|cn|top|io|app|dev|me|xyz|cc|tv"
                          r"|info|site|online|cloud|tech|ai|hk|tw|sg)\b(?!\w)")
    offenders = []
    for name in OPS_FILES:
        text = _read(name)
        for address in ipv4.findall(text):
            if address not in ALLOWED_IPV4:
                offenders.append(f"{name}: {address}")
        for host in hostname.findall(text):
            if host.lower() not in _allowed_hostnames(name):
                offenders.append(f"{name}: {host}")
    assert not offenders, "入库的运维文件里出现了地址：\n  " + "\n  ".join(sorted(set(offenders)))


def test_ops_files_carry_no_secret_value() -> None:
    """口令类赋值只允许空值或占位符（YOUR_*、${…}、<…>、构建期占位串）。"""
    # 键名以口令类词结尾才算：HARNESS_COMPACT_BUFFER_TOKENS 是预算，不是口令。
    # 键与值之间的空白不吃换行——否则空值会与下一行拼成「有值」
    patterns = [
        re.compile(
            r"(?m)^[A-Z_]*(?:PASSWORD|PASS|SECRET(?:_KEY)?|API_KEY|TOKEN)"
            r"[ \t]*=[ \t]*[\"']?([^\s\"'#]*)"
        ),
        re.compile(r"(?m)^\s*(?:password|passwd|secret|api_key|token)\s*:\s*[\"']?([^\s\"'#]*)"),
    ]
    placeholders = ("YOUR_", "${", "<", "$")
    offenders = []
    for name in OPS_FILES:
        for pattern in patterns:
            for value in pattern.findall(_read(name)):
                if not value or value.startswith(placeholders) or "placeholder" in value:
                    continue
                offenders.append(f"{name}: {value}")
    assert not offenders, "入库的运维文件里疑似出现口令：\n  " + "\n  ".join(offenders)


def test_caddyfile_serves_the_configured_domain() -> None:
    """站点地址必须是域名：写成上游地址时入口监听的是应用端口，证书签不下来。"""
    directives = (
        line for line in _read(Path("Caddyfile")).splitlines() if line and not line.startswith("#")
    )
    assert next(directives).startswith("{$CADDY_DOMAIN}")


def test_image_bakes_in_no_runtime_configuration() -> None:
    """镜像的 ENV 只许有进程级设置：连接串、密钥、主机名一经 ENV 固化就会带进运行期。

    2026-12-13 首次真实部署暴露：构建期占位的 REDIS_URL 被 ENV 固化，压过了 .env 里的
    Redis 分项变量，worker 一直去连占位地址；占位的密钥则会让缺少密钥的部署静默启动。
    """
    instruction, continuation = "", []
    env_keys: set[str] = set()
    for line in _read(Path("Dockerfile")).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.endswith("\\"):
            continuation.append(line.rstrip("\\"))
            continue
        instruction, *rest = (" ".join([*continuation, line])).split(None, 1)
        continuation = []
        if instruction.upper() != "ENV":
            continue
        first = (rest[0] if rest else "").split()[0]
        env_keys.add(first.split("=", 1)[0])
        env_keys.update(part.split("=", 1)[0] for part in (rest[0] if rest else "").split()[1:])

    allowed = {"PYTHONUNBUFFERED", "UV_COMPILE_BYTECODE", "UV_LINK_MODE", "DJANGO_SETTINGS_MODULE"}
    assert env_keys <= allowed, f"Dockerfile 的 ENV 固化了运行期配置：{sorted(env_keys - allowed)}"
    assert "DJANGO_SETTINGS_MODULE" in env_keys


@pytest.mark.parametrize(
    "heading",
    [
        "## 上线前置",
        "## 主机预检",
        "## 主机初始化",
        "## 首次发布",
        "## 反向代理配置",
        "## 日常发布",
        "## 日常推送",
        "## 回滚",
        "## 内容状态",
        "## 已知局限",
        "## 切换前核对",
    ],
)
def test_runbook_covers_required_sections(heading: str) -> None:
    """手册的章节清单与规格一一对应；少了哪一节，那一类操作就只剩口头传承。"""
    assert heading in _read(Path("docs/runbook.md")), f"docs/runbook.md 缺少章节：{heading}"
