#!/bin/bash
# 主机预检（specs/production-operations「主机预检」）：发布前对主机做一次只读体检。
#
# 只输出结论，不修改主机上的任何内容，也不输出任何口令。在主机上、仓库根目录下
# 执行（有 .env 时顺带探测其中所指依赖的连通性）：
#     ops/preflight.sh
#
# 每项结论后面是对应的处置提示；修复动作不在这里做——在共享主机上自动改配置，
# 出问题时无法归因。写法兼容 macOS 自带的 bash 3.2。

set -uo pipefail
cd "$(dirname "$0")/.."

env_value() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n 1; }

# 只取「主机:端口」：去掉协议、凭据、路径与查询串——凭据不进输出
endpoint_of_url() {
  sed -E 's#^[a-z][a-z0-9+.-]*://##; s#^[^/@]*@##; s#[/?].*$##' <<<"${1:-}"
}

tcp_probe() {  # 主机 端口 → 0 可达 / 1 不可达
  [[ -n "$2" ]] || return 1
  timeout 5 bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null
}

http_probe() {  # 地址 → 状态码（000 表示连不上）
  # curl 连不上时自己会输出 000 并以非零退出：不能再补一个 000，否则判不出「不可达」
  local code
  code="$(curl -s -m 8 -o /dev/null -w '%{http_code}' "$1" 2>/dev/null)" || true
  echo "${code:-000}"
}

section() { echo; echo "== $1"; }
row() { printf '  %-34s %s\n' "$1" "$2"; }

port="$(env_value APP_PORT)"; port="${port:-8000}"

section "系统与地域"
if [[ -r /etc/os-release ]]; then
  row "系统" "$(grep -E '^PRETTY_NAME=' /etc/os-release | cut -d'"' -f2) / $(uname -m)"
else
  row "系统" "$(uname -s) / $(uname -m)"
fi
region="无法判定（不是可识别的云主机，或元数据服务不可达）"
for url in http://metadata.tencentyun.com/latest/meta-data/placement/region \
  http://100.100.100.200/latest/meta-data/region-id \
  http://169.254.169.254/latest/meta-data/placement/region; do
  value="$(curl -s -m 3 "$url" 2>/dev/null || true)"
  if [[ -n "$value" && "$value" != *"<"* ]]; then region="$value"; break; fi
done
row "地域" "$region"
# 中国内地节点（腾讯云 ap-<内地城市>、其它云的 cn-*）对外提供网站服务要求域名已备案；
# 港澳台与境外节点无此要求。判定不了的就不提示
case "$region" in
  无法判定*) ;;
  ap-hongkong* | ap-taipei* | ap-singapore* | ap-tokyo* | ap-seoul* | ap-bangkok* | ap-jakarta* \
    | ap-mumbai* | ap-karachi* | ap-kuala-lumpur* | ap-manila* | ap-osaka* | ap-chuncheon*) ;;
  cn-* | ap-*)
    echo "    提示：中国内地节点对外提供网站服务要求域名已完成备案（港澳台与境外节点无此要求）"
    ;;
esac

section "资源"
row "CPU" "$(nproc) 核"
awk '/^MemTotal:/ {t=$2} /^MemAvailable:/ {printf "  %-34s 总 %.1fG，可用 %.1fG\n", "内存", t/1048576, $2/1048576}' /proc/meminfo 2>/dev/null \
  || row "内存" "$(free -h 2>/dev/null | awk 'NR==2 {print "总 "$2"，可用 "$7}')"
# --bytes：不带的话给的是「1.6G」这类人类可读的大小，没法求和
row "swap" "$(swapon --show --bytes --noheadings 2>/dev/null | awk '{u+=$4} END {printf "已用 %.1fG\n", u/1073741824}')"
row "磁盘（仓库所在分区）" "$(df -h . 2>/dev/null | awk 'NR==2 {print "余 "$4" / 共 "$2"（已用 "$5"）"}')"

section "端口占用"
for p in 80 443 "$port"; do
  owner="$(ss -ltnpH "sport = :$p" 2>/dev/null | sed -E 's/.*users:\(\("([^"]+)".*/\1/' | sort -u | tr '\n' ' ')"
  if [[ -n "$owner" ]]; then
    row ":$p" "已被占用 → ${owner}"
    if [[ "$p" == "$port" ]] && curl -s -m 3 "http://127.0.0.1:${port}/healthz/" 2>/dev/null | grep -q '"status"'; then
      # 本项目发布后，这个端口就是由应用容器转发的——属正常，不是冲突
      echo "    本项目的应用已在监听（发布后属正常）"
    elif [[ "$p" == "$port" ]]; then
      echo "    提示：应用端口被别的服务占用，在 .env 里把 APP_PORT 改成空闲端口"
    elif [[ "$p" == 80 || "$p" == 443 ]]; then
      echo "    提示：对外入口已被占用 → 沿用既有反向代理（BEHIND_REVERSE_PROXY=1），不启用 tls profile"
    fi
  else
    row ":$p" "空闲"
    if [[ "$p" == 80 || "$p" == 443 ]]; then
      echo "    提示：对外入口空闲 → 可启用 tls profile（--profile tls），或接入既有反向代理"
    fi
  fi
done

section "容器运行时"
row "docker" "$(docker --version 2>/dev/null || echo '未安装 → 先安装 Docker Engine 与 compose 插件')"
row "compose" "$(docker compose version --short 2>/dev/null || echo '未安装')"
row "镜像源" "$(docker info 2>/dev/null | sed -n '/Registry Mirrors:/,/^[^ ]/p' | grep -oE 'https?://[^ ]+' | tr '\n' ' ' | sed 's/ $//' || true)"
[[ -z "$(docker info 2>/dev/null | sed -n '/Registry Mirrors:/,/^[^ ]/p' | grep -oE 'https?://[^ ]+')" ]] \
  && echo "    （未配置镜像源）"
row "Docker 占用" "$(docker system df --format '{{.Type}} {{.Size}}（可回收 {{.Reclaimable}}）' 2>/dev/null | tr '\n' ';' | sed 's/;/；/g; s/；$//')"
row "工具" "git $(git --version 2>/dev/null | cut -d' ' -f3 || echo 缺失) / $(command -v curl >/dev/null && echo curl || echo 'curl 缺失') / $(command -v openssl >/dev/null && echo openssl || echo 'openssl 缺失')"

section "出网可达性"
probe_http() {
  code="$(http_probe "$2")"
  if [[ "$code" == 000 ]]; then
    row "$1" "不可达"
    echo "    提示：$3"
  else
    row "$1" "可达（HTTP $code）"
  fi
}
probe_http "代码托管（github.com）" https://github.com "主机拉不到远端仓库 → 代码与数据改为从本机经 SSH 推送（见 docs/runbook.md「日常推送」）"
probe_http "镜像仓库（Docker Hub）" https://registry-1.docker.io/v2/ "直连不通时依赖上面的镜像源；镜像源也没有则需配置"
probe_http "基础镜像仓库（ghcr.io）" https://ghcr.io/v2/ "应用镜像的构建基础拉不到 → 先在本机构建再 docker save / load 传到主机"
probe_http "Python 包源（lock 文件所指）" https://pypi.tuna.tsinghua.edu.cn/simple/ "构建时 uv sync 会失败 → 更换 uv.lock 的索引后重新构建"

if [[ -f .env ]]; then
  section ".env 所指依赖（只取主机与端口探测，不显示凭据）"
  db="$(endpoint_of_url "$(env_value DATABASE_URL)")"
  db_host="${db%%:*}"; db_port="${db#*:}"
  [[ "$db_port" == "$db_host" ]] && db_port=5432
  if [[ -z "$db_host" ]]; then
    row "PostgreSQL" ".env 未配置 DATABASE_URL（或使用分项变量）"
  elif tcp_probe "$db_host" "$db_port"; then
    row "PostgreSQL" "可达（${db_host}:${db_port}）"
  else
    row "PostgreSQL" "不可达（${db_host}:${db_port}）"
    echo "    提示：检查数据库侧的访问白名单是否包含本主机"
  fi
  redis_host="$(env_value REDIS_HOST)"; redis_port="$(env_value REDIS_PORT)"; redis_port="${redis_port:-6379}"
  if [[ -z "$redis_host" ]]; then
    row "Redis" ".env 未配置 REDIS_HOST（或使用 REDIS_URL）"
  elif tcp_probe "$redis_host" "$redis_port"; then
    row "Redis" "可达（${redis_host}:${redis_port}）"
  else
    row "Redis" "不可达（${redis_host}:${redis_port}）"
    echo "    提示：检查 Redis 侧的访问白名单与绑定地址"
  fi
  llm="$(env_value LLM_BASE_URL)"
  if [[ -z "$llm" ]]; then
    row "模型接口" ".env 未配置 LLM_BASE_URL（问答与观点抽取不可用）"
  else
    code="$(http_probe "$llm/models")"
    row "模型接口" "$( [[ "$code" == 000 ]] && echo "不可达（${llm}）" || echo "可达（HTTP $code；未带凭据时 401 属正常）")"
  fi
else
  section ".env 所指依赖"
  echo "  仓库根没有 .env：跳过（按 .env.example 填好后再跑一次）"
fi

echo
echo "预检完成（只读，未修改主机上的任何内容）"
