# Proposal

## Why

项目现在是两条线、两套工具链、两个分支：`main` 是 Astro 静态站（EdgeOne Pages 自动部署），`refactor-dev` 在其上叠加 Django 后端（尚未部署）。对外发布、数据更新与日常维护都要在两条线之间对齐，部署成了两件独立的事。维护者于 2026-12-11 决定**归一为一个 Django + 模板项目**：一个分支、一种后端语言、一个部署单元。

调研结论是可行且代价可控：Astro 站只有 9 个文件、2252 行；设计令牌与徽标样式已在 Django 的 Tailwind 构建链中；`main` 是 `refactor-dev` 的直接祖先（领先 13 个提交、落后 0 个），归一可以是一次 fast-forward；`data/calls.json` 为空，不存在需要搬迁的线上观点数据。按维护者的选择，本变更**同时把 TypeScript 抽取管线迁入 Django**，使 Node.js 整体退出工具链。

本变更即 `django-agent-platform` 圈定但从未写出规格的 Phase 5（站点迁移），并把它提前、把终态从「两条线并存」改为「归一」。

## What Changes

- **BREAKING** 站点改由 Django 模板承载：首页、年度战报、观点卡迁入 `backend/templates/`，与既有的提问、答案、原文上下文页共用一个外壳；公开页路径保持 `/`、`/report/`、`/report/<年>/`、`/cards/<id>/`。Astro 与 EdgeOne Pages 部署退役。
- **BREAKING** TypeScript 抽取管线（抽取、校验、关系回填、行情验证、年度统计、金标抽样与评测，约 2000 行）迁为 Django 管理命令；`scripts/*.ts` 删除。命令面对应：`npm run update / extract / insights / gold / eval` → `manage.py update / extract / insights / gold / eval`。
- **BREAKING** 观点数据入库：新增 `apps/claims`，观点、抽取缓存、复核队列、年度摘要与更新记录存 Postgres；派生产物 `data/{calls,insights,meta,changelog,eval-report}.json` 删除。**采集落盘文件保持原位**：`data/transcripts/`（路径被爬虫写死）与 `data/index.json` 仍是只读输入。
- **BREAKING** Node.js 退出工具链：Astro、tsx、tsc、npm 版 Tailwind 全部移除。样式由 Tailwind 官方独立可执行文件重建且产物入库；页面脚本是不经转译的原生 ES 模块；ECharts 按需包一次性构建并入库。镜像构建与运行时只依赖 Python。
- **BREAKING** 首页 `/` 由提问页（`persona-qa-mode` 落地）改为公开的追踪首页；提问页迁到 `/ask/`。公开页匿名可访问，提问、分身问答与运行详情仍需管理员创建的账号。
- 新增**等价闸门**：迁移前先用旧实现产出黄金样本与参考渲染（TS 纯函数输出、Astro 四类页面的规范化文本与内嵌数据），新实现逐项对齐后才删除旧代码。
- 新增**单节点 Docker 部署**：同一镜像起应用（ASGI）与 worker 两个容器，连既有的 PostgreSQL 与 Redis；一条命令完成发布。
- 年度 LLM 摘要增加**时效保护**：只在它所依据的统计事实未变时展示，事实变化后回退为确定性摘要。
- 与现状的**有意差异**（均记录在 design.md）：等计数条目的并列排序按码点；年度空摘要去掉对访客无意义的操作指引；更新记录的指数更新时间取本次运行的实际值；抽取请求带 seed；站点名与 `html lang` 统一为「大霄市场预测追踪」/ `zh-CN`；模型变更即视为缓存失效（原实现只校验 Prompt 与 Schema 版本）。
- **化解一处既有的规格矛盾**：主规格 `insight-presentation`「抽取未运行的空状态」要求显示「LLM 抽取尚未运行」及运行方式说明，而 `site-shell`「面向访客的文案」禁止正文出现维护者指引。自 2026-12-05 起上线的实际行为是后者（「观点数据生成中」）。本变更把前者改写为与后者一致，消除两条主规格的冲突，站点行为不变。

## Capabilities

### New Capabilities

- `single-app-deployment`: 单项目部署 —— 单一部署单元、复用既有 PostgreSQL 与 Redis、应用与 worker 同镜像、纯 Python 构建链、一条命令发布、健康检查、生产配置闸门。

### Modified Capabilities

- `insight-presentation`: 「纯静态展示」被移除，由「发布数据渲染」取代（浏览不得触发模型、行情或抽取调用；行情更新后验证数字自动反映）；新增「年度摘要时效保护」；「抽取未运行的空状态」与「可验证观点卡」的场景按新承载方式与访客文案改写。
- `site-shell`: 新增「外壳覆盖全部页面」（公开页、需登录页与错误页共用同一布局）与「访问入口与登录态」。
- `site-extras`: 「数据更新 changelog」的记录来源由 `data/changelog.json` 改为入库的管线运行记录。
- `claim-extraction`: 「失败与未配置语义」的场景中的命令与产物名随管线迁移更新，语义不变。
- `gold-evaluation`: 「评测命令与指标」中的命令名随管线迁移更新，口径不变。

## Impact

- **受影响代码**：`src/`、`astro.config.mjs`、`scripts/`、根 `package.json` / `pnpm-lock.yaml` / `pnpm-workspace.yaml` / `tsconfig.json`、`backend/package.json` 全部删除；`public/avatar/` 迁入 `backend/static/`；新增 `backend/apps/claims/`；`backend/apps/site/`、`backend/templates/`、`backend/assets/` 扩展；`backend/config/settings/prod.py` 补全；新增 `Dockerfile`、`compose.prod.yaml` 与发布脚本；`update.sh` 改写。
- **可直接复用、不重写的部分**：月度转录解析 `apps/kb/ingest/md_transcript.py`（与 TS 解析器行为对齐且多保留出处元数据）、行情入库 `apps/kb/ingest/bars.py` 与 `IndexBar`、模型网关 `apps/agent/services/llm.py`、Tailwind 令牌与 `.pill*`。
- **不可替换的部分**：站点点位层的触及口径（基准取宣称日当日及之后的第一个交易日）与问答工具的 `first_touch`（当日及之前）不同，迁移必须原样保留前者，否则已发布数字会变；两者的口径统一不在本次范围。
- **数值语义**：TS 用 `toFixed` 舍入（平局取较大值），Python 的 `round` 是银行家舍入；涨幅恰为 0.25% 这类情形两者相差 0.1，迁移需实现同语义的舍入。
- **与前端的等价边界**：等价指页面文本、内嵌数据与交互行为一致；HTML 标记与类名的细微差异不在等价范围内。
- **与在途变更的关系**：
  - `django-agent-platform`：Phase 5（站点迁移）移交本变更；D17「两条线并存」的终态改为归一。其提案把 `insight-presentation`、`claim-extraction`、`point-claim-tracking` 列为修改能力却从未写出 delta —— 前两者中与归一相关的条目由本变更的 delta 承担，其余条目仍归该变更。
  - `persona-qa-mode`：提问页由 `/` 迁至 `/ask/` 并同步其用例；其规格文本不含路径，无需改 delta。
  - `init-calls-site`：其未归档的 `calls-site`、`deploy` delta 中「纯静态约束」「EdgeOne Pages 自动构建」「产物入库边界」「日更流水线」被归一推翻，需改写并补齐场景后才能归档；任务 4.3（EdgeOne 接入）作废。
  - `deterministic-baseline`：已被标记 `superseded_by: django-agent-platform`；TS 删除后其任务彻底失效，路线图阶段 1.1 需同步作废。
- **仍未解决的前置条件**：观点数据非空依然需要 LLM 凭据与金标标注门槛，本变更不改变这一点；归一后的站点在首次真实抽取前保持空态。
- **对外动作**：`main` 的 fast-forward 与 EdgeOne 停用是切换动作，设为需要维护者确认的闸门任务；在确认之前 `main` 上的静态站仍是对外退路。
- **不做**：不实现确定性抽取层（`deterministic-baseline` 的目标）；不迁执行可视化与问答页的 WebSocket 客户端（路线图阶段二）；不做自助注册；不改观点、点位触及、启发式、金标的任何统计口径；不把观点卡与问答引用打通（归一后具备条件，留作后续变更）。
