#!/bin/bash
# 发布（unify-django-app task 7.6；production-deploy 补全发布后核对）：
# 一条命令完成 构建 → 迁移 → 重启 → 核对。
#
# 用法：./deploy.sh              # 构建镜像、跑迁移、重启、发布后核对
#       ./deploy.sh --no-build   # 跳过构建，直接用现有镜像重启并核对（回滚用）
#       ./deploy.sh --internal   # 只做内部核对（反向代理还没配好时）
#
# 回滚：历史镜像按时间戳打标保留（最近 5 个），把上一版重新指向 daxiao-calls:current
# 后重启。迁移不回退——含迁移的版本不能只靠换回旧镜像回滚：
#   docker tag daxiao-calls:<上一版时间戳> daxiao-calls:current
#   ./deploy.sh --no-build
#
# 编排文件：默认 compose.prod.yaml；主机有本地覆盖时在 .env 里设 COMPOSE_FILE
# （compose 原生支持，形如 compose.prod.yaml:compose.host.yaml）。
#
# 前置：仓库根 .env 已按 .env.example 填好（数据库、Redis、凭据）。
# 写法兼容 macOS 自带的 bash 3.2：不用 mapfile / 关联数组 / ${var,,}。

set -euo pipefail
cd "$(dirname "$0")"

build=true
verify_args=()
for arg in "$@"; do
  case "$arg" in
    --no-build) build=false ;;
    --internal) verify_args+=("$arg") ;;
    *) echo "未知参数：$arg（可用：--no-build、--internal）" >&2; exit 2 ;;
  esac
done

# compose 自己也会从 .env 读 COMPOSE_FILE；这里只给出未配置时的默认值
export COMPOSE_FILE="${COMPOSE_FILE:-compose.prod.yaml}"
compose() { docker compose "$@"; }

# 历史镜像留存上限：只认本项目带时间戳的标签，当前版与上一版必在保留范围内。
# 被容器占用的镜像删不掉，留到下次发布再试
keep_recent_images() {
  local keep="$1" old remaining
  docker images --format '{{.Tag}}' daxiao-calls \
    | grep -E '^[0-9]{8}-[0-9]{6}$' | sort -r | tail -n +"$((keep + 1))" \
    | while read -r old; do docker rmi "daxiao-calls:${old}" >/dev/null 2>&1 || true; done \
    || true
  remaining="$(
    docker images --format '{{.Tag}}' daxiao-calls | grep -cE '^[0-9]{8}-[0-9]{6}$' || true
  )"
  if (( remaining > keep )); then
    echo "提示：仍有 $((remaining - keep)) 个历史镜像未被清理（可能正被容器占用）"
  fi
}

if $build; then
  stamp="$(date +%Y%m%d-%H%M%S)"
  docker build -f Dockerfile -t "daxiao-calls:${stamp}" -t daxiao-calls:current .
  echo "已构建 daxiao-calls:${stamp}（回滚时指向它）"
fi

# 迁移在一次性容器里跑（与运行容器同一镜像与凭据）
compose run --rm --no-deps app \
  /app/backend/.venv/bin/python manage.py migrate --no-input

# 启动当前生效的全部服务：启用 tls profile 时入口也在内。
# worker 等应用的健康检查通过才启动——应用在期限内有任何一步起不来，这里就会失败
if ! compose up -d; then
  echo "启动失败：应用没有在健康检查期限内就绪（或端口被占用）。" >&2
  echo "    看日志：docker compose logs app" >&2
  exit 1
fi
compose ps

# 发布后核对：健康检查 → worker 就绪 →（配置了站点地址时）对外访问。
# 任一项失败即以非零退出——发布命令不说「通过」就不算发布完成
if ! ops/verify.sh ${verify_args[@]+"${verify_args[@]}"}; then
  echo "发布未通过核对：见上方失败项。排查后可直接重跑 ops/verify.sh；" >&2
  echo "需要回退时：docker tag daxiao-calls:<上一版时间戳> daxiao-calls:current && ./deploy.sh --no-build" >&2
  exit 1
fi

# 核对通过才清理超额的历史镜像：发布失败时，回滚候选必须还在
keep_recent_images 5
