#!/bin/bash
# 一键发布：转写数据入库 -> npm run update (extract -> index -> meta -> commit/push)
# 数据已在 data/transcripts/ 与 data/index.json（爬虫是维护者本地私有步骤，见 crawl.sh，不入库）
# 用法: ./update.sh [--force|--no-push|--no-commit]
set -e
cd "$(dirname "$0")"
export UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
# 1) 转写数据入库（无变化跳过；--no-commit 时跳过）
case "$*" in *--no-commit*) ;; *) git add data/transcripts; git diff --cached --quiet || git commit -m "data: 转写更新 $(date +%Y-%m-%d)";; esac
# 2) 提取管线：calls.json/index.json/meta.json 入库并推送（EdgeOne 部署）
npm run update -- "$@"
