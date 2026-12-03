#!/bin/bash
# 一键发布：转写数据入库 -> npm run update (extract -> index -> meta -> commit/push)
# 数据已由私有仓库预采集到 data/transcripts/ 与 data/index.json（维护流程见 my-spider/README.md）
# 用法: ./update.sh [--force|--no-push|--no-commit]
set -e
cd "$(dirname "$0")"
# 1) 转写数据入库（无变化跳过；--no-commit 时跳过）
case "$*" in *--no-commit*) ;; *) git add data/transcripts; git diff --cached --quiet || git commit -m "data: 转写更新 $(date +%Y-%m-%d)";; esac
# 2) 提取管线：calls.json/index.json/meta.json 入库并推送（EdgeOne 部署）
npm run update -- "$@"
