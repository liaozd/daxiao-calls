# deploy 规格

## ADDED Requirements

### Requirement: EdgeOne Pages 自动构建
项目应可通过 EdgeOne Pages 绑定 GitHub 仓库，push 到 main 自动构建部署。
构建命令 `npm run build`（Astro），产物目录 `dist/`，走 EdgeOne 的 Astro 预设置。
先用默认 `edgeone.app` 域名（免备案），自定义域名（需 ICP 备案）不在一期范围。

#### Scenario: push 后自动上线
- **WHEN** 管线 push 后
- **THEN** EdgeOne 检测到 push，自动构建部署，无需人工干预

#### Scenario: 构建环境零密钥要求
- **WHEN** EdgeOne 构建环境只有 GitHub 仓库内容（无 Python、无 LLM 密钥）
- **THEN** `npm run build` 仍能构建完整站点（data/*.json 已入库）；
  抽取/指数管线不在 EdgeOne 构建中运行

### Requirement: 日更流水线（一条命令）
`npm run update` 一条命令完成日更：抽取管线（增量）→ 指数管线（akshare）→
git commit（`data: 更新至 YYYY-MM-DD`）→ push。命令幂等：无新数据时
"nothing to commit" 正常退出，不触发 EdgeOne 构建。支持 `--no-push` 本地预览模式。

#### Scenario: 幂等日更
- **WHEN** 当日已跑过 update 且无新数据
- **THEN** 正常退出且不触发 EdgeOne 构建；
  data/meta.json 的 generated_at 只反映最后一次实际数据变更

#### Scenario: LLM/指数源不可用时日更不中断
- **WHEN** LLM API 失败或指数接口重试后仍失败
- **THEN** 管线降级（用缓存或跳过指数更新）但命令最终成功退出，
  页面照常构建上线，data/meta.json 标记 `llm_used`/指数最后更新日

### Requirement: 密钥与本地配置安全
LLM 密钥必须只存本机 `.env`（`LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`），
`.env` 与运行缓存必须不入库（.gitignore）。若密钥意外入库必须立即吊销轮换。

#### Scenario: 意外提交密钥的处置
- **WHEN** 发现 .env 或密钥被提交进 git 历史
- **THEN** 立即吊销并轮换该密钥；用 git filter-repo/历史重写清除残留，
  并在 README 记录处置过程

### Requirement: 产物入库边界
发布数据（`data/calls.json`/`index.json`/`meta.json`）必须入库（EdgeOne 构建依赖）；
运行缓存（`data/manifest.jsonl`、`data/extracted/`）与 `dist/`、`node_modules/`、
`.env` 不入库。一句话：**发布数据入库，运行缓存与构建产物不入库**。

#### Scenario: 缓存丢失可重建
- **WHEN** data/manifest.jsonl 或 data/extracted/ 被清空（换机器/误删）
- **THEN** 重跑 `npm run update`（或加 `--force`）可完整重建缓存并重新生成
  发布数据，站点功能不受影响
