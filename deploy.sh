#!/bin/bash
# 发布（unify-django-app task 7.6）：一条命令完成构建 → 迁移 → 重启。
#
# 用法：./deploy.sh          # 构建镜像、跑迁移、重启 app 与 worker
#       ./deploy.sh --no-build   # 跳过构建，直接用现有镜像重启（回滚用）
#
# 回滚：上一版镜像按日期打标保留，把它重新指向 daxiao-calls:current 后重启
#   docker tag daxiao-calls:<上一版> daxiao-calls:current
#   docker compose -f compose.prod.yaml up -d --no-deps app worker
#
# 前置：仓库根 .env 已按 .env.example 填好（数据库、Redis、凭据）。

set -euo pipefail
cd "$(dirname "$0")"

if [[ "${1:-}" != "--no-build" ]]; then
  stamp="$(date +%Y%m%d-%H%M%S)"
  docker build -f Dockerfile -t "daxiao-calls:${stamp}" -t daxiao-calls:current .
  echo "已构建 daxiao-calls:${stamp}（回滚时指向它）"
fi

# 迁移在一次性容器里跑（与运行容器同一镜像与凭据）
docker compose -f compose.prod.yaml run --rm --no-deps app \
  /app/backend/.venv/bin/python manage.py migrate --no-input

docker compose -f compose.prod.yaml up -d --no-deps app worker
docker compose -f compose.prod.yaml ps

# 健康检查：等待 /healthz/ 返回 200（最多 60 秒）
for i in $(seq 1 30); do
  status="$(docker compose -f compose.prod.yaml exec -T app \
    /app/backend/.venv/bin/python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/healthz/', timeout=5).status)" 2>/dev/null || echo 0)"
  if [[ "$status" == "200" ]]; then
    echo "发布完成：/healthz/ 返回 200"
    exit 0
  fi
  sleep 2
done
echo "警告：健康检查 60 秒内未通过，查看日志：docker compose -f compose.prod.yaml logs app" >&2
exit 1
