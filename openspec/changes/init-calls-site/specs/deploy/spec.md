# deploy 规格

## ADDED Requirements

### Requirement: EdgeOne Pages 自动构建
> **2026-12-12 改写（unify-django-app）**：EdgeOne 托管随归一退役；部署改为
> 单节点 Docker（specs/single-app-deployment：deploy.sh 一条命令、健康检查、
> 回滚标签）。发布动作由 push 触发改为显式 `./deploy.sh`。
项目经 `./deploy.sh` 发布到单节点 Docker（app + worker 同镜像）；
对外的「自动上线」语义由数据层承接——数据写库即时生效，无需重新构建镜像。

#### Scenario: 发布后可访问
- **WHEN** 执行 `./deploy.sh` 完成迁移与重启
- **THEN** 健康检查通过，站点可访问

#### Scenario: 仅数据变化
- **WHEN** 维护者完成日更（数据写库）但代码未变
- **THEN** 无需重新构建镜像，站点内容即时更新

### Requirement: 日更流水线（一条命令）
> **2026-12-12 改写（unify-django-app）**：日更命令由 `npm run update` 改为
> 仓库根 `./update.sh`（git add 转写 → `manage.py update` → push）；无凭据时
> 显式报错不产出数据的语义不变。
`./update.sh` 一条命令完成日更：转写入库 → `manage.py update`（抽取 → 行情 →
年度统计）→ push（`--no-commit/--no-push` 为脚本层开关）。

#### Scenario: 幂等日更
- **WHEN** 当日已跑过 update 且无新数据
- **THEN** 正常退出，运行记录按同日同量去重

#### Scenario: LLM 不可用
- **WHEN** LLM API 失败
- **THEN** 对应视频不写缓存、下次自动重试；整次运行以明确错误退出，不产出半成品

### Requirement: 密钥与本地配置安全
LLM 密钥必须只存本机 `.env`（`LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`），
`.env` 与运行缓存必须不入库（.gitignore）。若密钥意外入库必须立即吊销轮换。

#### Scenario: 意外提交密钥的处置
- **WHEN** 发现 .env 或密钥被提交进 git 历史
- **THEN** 立即吊销并轮换该密钥；用 git filter-repo/历史重写清除残留，
  并在 README 记录处置过程

### Requirement: 产物入库边界
> **2026-12-12 改写（unify-django-app）**：派生数据（calls/insights/meta/changelog）
> 存 Postgres 不再入库；采集落盘文件（`data/index.json`、`data/transcripts/`、
> `data/gold/`）与样式产物（`backend/static/css/app.css`）入库；运行缓存不入库。
一句话：**采集落盘文件与样式产物入库，派生数据存库，运行缓存不入库**。

#### Scenario: 缓存丢失可重建
- **WHEN** 抽取缓存（ClaimExtraction 行）丢失或指纹失效
- **THEN** 重跑 `manage.py update`（或加 `--force`）可完整重建，站点功能不受影响
