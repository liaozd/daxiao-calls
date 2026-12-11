#!/bin/bash
# 日更（unify-django-app task 8.1）：转写数据入库 -> manage.py update（抽取 →
# 行情 → 年度统计 → 运行记录）-> commit/push。
# 语料已由私有仓库预采集到 data/transcripts/ 与 data/index.json（维护流程见
# my-spider/README.md）；派生数据存 Postgres，站点随库更新，无需重新构建镜像。
# 用法: ./update.sh [--force|--skip-gate|--no-push|--no-commit]
set -e
cd "$(dirname "$0")"
# 1) 转写数据入库（无变化跳过；--no-commit 时跳过）
case "$*" in *--no-commit*) ;; *) git add data/transcripts; git diff --cached --quiet || git commit -m "data: 转写更新 $(date +%Y-%m-%d)";; esac
# 2) 抽取管线：观点与年度统计写库（需要 LLM 凭据；金标门槛见 --skip-gate）。
#    --no-commit/--no-push 是本脚本的 git 开关，不下传给 manage.py
UPDATE_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --force|--skip-gate) UPDATE_ARGS+=("$arg");;
  esac
done
cd backend
uv run python manage.py update ${UPDATE_ARGS[@]+"${UPDATE_ARGS[@]}"}
cd ..
# 3) 语料随仓库分发，push 同步给协作者；站点不依赖 push（读库）
case "$*" in *--no-push*) ;; *) git push;; esac
