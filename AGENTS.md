# AGENTS.md — daxiao-calls

## Purpose

李大霄喊单追踪与可溯源问答平台（2026-12-11 起**单项目**，`unify-django-app` 归一）：
从 in-repo 口播转录（`data/transcripts/`）出发，提供观点与点位的逐字溯源检索与问答。
Django + 模板 + Postgres（pgvector/pg_trgm）+ Celery/Redis + LangGraph agent harness；
公开追踪页匿名可浏览，提问（溯源/分身双模式）未登录也可用——共用全站每日额度。代码 MIT，转录衍生数据
CC BY-NC-SA 4.0。Node.js 已退出工具链（样式用 Tailwind 独立可执行文件，产物入库；
脚本为原生 ES 模块；ECharts 按需包入库）。

## Status

- **`unify-django-app` 实现完成（2026-12-11）**：四类公开页（`/`、`/report/`、
  `/report/<年>/`、`/cards/<id>/`）与问答页（`/ask/`、`/runs/<id>/`）全部由 Django
  模板承载；观点域 `apps/claims`（抽取→校验→行情验证→年度统计）与 TS 管线逐项对齐
  （黄金样本在 `backend/tests/fixtures/parity/`，TS 删除后不可再生成）。单节点部署
  交付：`Dockerfile` + `compose.prod.yaml` + `deploy.sh` + `/healthz/`。
- 545 单元 + 166 集成测试全绿（集成层跑 compose 本机容器；默认层另有 48 个
  `*_db` 用例同样依赖该容器），`ruff check .` 干净。
- **已上线（https://daxiao.lumiq.top/ ；2026-12-13 部署，2026-12-14 对外核对通过，
  `production-deploy` 23/24）**：站点运行在单节点 Docker 主机上——连外部
  PostgreSQL 与 Redis，面板 Nginx 终止 TLS（配置稿在 `ops/nginx/`），应用只绑回环
  端口；`deploy.sh` 构建 → 迁移 → 启动 → 核对；主机拉不到仓库，代码与采集文件经
  SSH 推送，钩子在只有采集文件变化时自动入库。余两项：登录后实时推送的人工确认、
  一次真实的仅采集文件推送。数据库于 2026-12-19 重建（外部实例 12-16 起不可用，
  持续近三天无告警），派生数据已重新入库，账号已重建。内容侧仍缺 `LLM_API_KEY`
  与金标标注，站点以空态运行（行情曲线可用、观点空态、提问以明确错误收尾）。
  运维手册 `docs/runbook.md`。
- **判断链路已落地（2026-12-13，`judgment-agent-trace` 48/49）**：核对阶段
  （成帧 → 交易日口径 → 四态裁定）先于作答，闸门反馈修订（上限 1，共享作答
  预算），执行过程可视化（轨迹投影 / 流水线 / 决策卡 / 节点详情 / 回放），
  `agent_eval` 评测闭环，公开示例与历史入口。设计走读：`docs/agent-design.md`。
- **匿名提问已实现（2026-12-19，`anonymous-asking`）**：未登录访客共用全站每日
  额度（`settings.ANONYMOUS_ASK`，默认 10，站点时区自然日，先到先得）；没有账号的
  提问以来源记录为标记并对所有人公开，提问页下方是最近的匿名提问；IP / 归属地
  只进后台；外壳不再提供登录入口（`/login/` 地址保留给维护者账号直接访问）。
  线上入口在模型凭据配好之前显示「问答暂未开放」。
- **切换闸门未动**：`main` 上的 EdgeOne 静态站仍是对外门面（与新站点并行运行）；
  EdgeOne 停用、`main` fast-forward 需维护者确认（task 8.6）。
- 观点数据非空的前置未变：LLM 凭据 + 金标标注（`data/gold/` 41 个视频零标注）。
- 问答 worker 可用（celery/kombu 降级到 5.5 线解决 Redis 5.0 兼容，见下）；
  真实回答与真实评测基线仍缺 LLM_API_KEY（`seed_demo` 可无凭据走通全链路，
  `showcase` 可发布公开示例）。

## Commands

- 后端（`backend/` 下执行，`uv run` 用 `backend/.venv`）：
  `python manage.py doctor`（自检：连通/扩展/凭据/语料/归属地库/样式/迁移）→ `migrate` →
  `ingest`（bars+corpus，幂等）→ `update`（日更：金标门槛→抽取→行情→年度→运行记录；
  试点 `extract -- --limit 150`）→ `runserver 8000`。一个进程即全栈，没有第二套前端构建。
- 样式：`backend/` 下 `python tools/build-css.py`（Tailwind 独立可执行文件，钉版本
  sha256 校验，二进制缓存在 gitignored `backend/.tools/`；改样式加 `--watch`）。
  产物 `static/css/app.css` **入库**。
- 测试：`.venv/bin/python -m pytest`（单元层默认不连库）；集成层
  `docker compose up -d test-db` 后 `pytest -m db`（127.0.0.1:55432）。
  lint：`.venv/bin/ruff check .`——**不要**跑 write-mode 格式化。
- 日更：仓库根 `./update.sh`（git add 转写 → `manage.py update` → push；
  `--no-commit/--no-push` 为脚本层开关）。
- 部署：主机拉得到仓库时 `ops/preflight.sh` → 填 `.env` → 仓库根 `./deploy.sh`
  （build → migrate → up → 核对；`--internal` 只做内部核对，`--no-build` 用于回滚，
  回滚步骤见脚本头注释）。主机拉不到时从本机推送：`git push <主机上的仓库> <分支>`
  （钩子按变化自动入库或提示发布），再在主机上 `./deploy.sh`。反向代理的站点配置稿
  在 `ops/nginx/`，由维护者粘贴进面板。发布后核对可单独重跑 `ops/verify.sh`。
  完整步骤见 `docs/runbook.md`。
- worker：`celery -A config worker -l info -Q daxiao_calls --pool solo -c 1`；
  **celery/kombu 必须钉在 5.5 线**（kombu 5.7 的 ZRANGE BYSCORE 需要 Redis≥6.2，
  宿主 Redis 是 5.0.14——这是 django-agent-platform task 1.2 的真因，降级即解）。

## Data source

Transcripts live **in this repo** at `data/transcripts/` (committed; monthly
`YYYY-MM.md` files). `data/index.json`（指数日线）与 `data/gold/`（金标）同为
采集落盘文件。派生数据一律存 Postgres，`data/` 不再有派生 JSON。

**Update 2026-11-29（项目合并）**: maintainer-private crawlers (NOT part of this
repo) write directly into `data/transcripts/` and `data/index.json`. The canonical
flow is: private Bilibili crawl → private index fetch → repo-root `./update.sh`。
The sibling repo `lidaxiao-transcripts` is frozen; do not rely on it.
Cookies and crawler code MUST never be committed to this repo (.gitignore guards
`secrets/`, `*cookies*`, and crawler state files).

**⚠️ 不可删除 `data/transcripts/manifest.jsonl`**（爬虫断点续跑的事实源）。
`data/transcripts/` 同时包含月度 `YYYY-MM.md`（解析输入）和爬虫的 manifest/backup/索引
文件（这些状态文件**本地私有，已 gitignore**），是磁盘上一个不可拆分的整体：
管线 MUST 以只读方式使用；任何清理/同步工具 MUST NOT 删除其中的非月度文件。
2026-11-29 曾发生管线清理误删 manifest+backup+索引 的事件（已从冻结归档恢复），勿重蹈。

Format of its monthly files `YYYY-MM.md`:

- YAML frontmatter: `up` (李大霄), `mid` ("2137589551" = bilibili user id), `year`,
  `month`, `videos`, `updated`.
- One `## [YYYY-MM-DD title](bilibili URL)` section per video, then a metadata line:
  `**BV**: BVxxx ｜ **发布**: date ｜ **时长**: mm:ss ｜ **字幕**: ai-zh ｜ [原始出处](URL)`
  (`字幕: ai-zh` = AI-generated subtitles, so transcripts contain ASR errors).
- Transcript body is raw, unpunctuated Chinese ASR text — no sentence boundaries;
  any parsing/segmentation must handle this.

Coverage spans roughly 2022-05 → present, one file per month, sizes from <1KB to ~370KB.

## Conventions

- Content language is Chinese; keep extracted claims (quotes) verbatim in Chinese.
  Meta/documentation may be English or Chinese.
- 栈：**Django 5 + 模板**（不做前后端分离）、Postgres + pgvector + pg_trgm、
  Celery + Redis（问答执行）、Channels WebSocket（执行过程推送）、
  Tailwind v4 独立可执行文件（样式，产物入库）、原生 ES 模块 + ECharts 按需包
  （无转译、无 bundler）。图表遵循国内红涨绿跌（red=up, green=down）。
- **抽取与验证口径的迁移对齐**：观点域 `apps/claims` 与 TS 参考实现逐项对齐，
  黄金样本在 `backend/tests/fixtures/parity/`（toFixed 平局、非交易日基准、
  窗口未成熟等锚点）；改抽取/验证行为前先看该目录 README。
  两套触及口径并存：站点点位层（`apps/claims/points.py`，基准=宣称日当日及之后）
  与问答工具（`apps/kb/services/levels.py` first_touch，基准=当日及之前）——
  不要互相替换，统一口径另起变更。
- **执行轨迹只由服务端渲染**：`apps/agent/services/trace.py` 把事件日志投影成
  流水线 / 时间线 / 决策卡片，`templates/agent/trace.html` 是唯一渲染实现；
  浏览器端（`static/js/trace.js`）只搬运游标与动效，不重复实现结构。实时与
  回放走同一个片段端点 `/runs/<id>/trace/?until=<seq>`。
- **模型调用记录的访问边界与运行页一致**：`ModelCallRecord` 存完整提示词与原始
  输出，只有归属者与维护者可读（`records.fetch`，视图层经 `_owned_run`）；
  正文不进 `RunEvent.payload`（观看者每条事件都会收到 payload）。
- **修订上限**在 `settings.HARNESS["answerer"]["max_revisions"]`（默认 1），
  作答预算跨修订轮共享（预算对象在 `build_graph` 创建而非每轮新建）；
  闸门触发收集在 `graph._gate` / `graph._verifier`，回边中转是 `_revise` 节点。
- 年度 LLM 摘要有时效指纹（`YearReport.summary_fingerprint`）：事实变化即回退
  确定性摘要，不得展示与数字不符的旧摘要。
- 分身问答（`persona-answer`）：两段式——先溯源作答过全部闸门，再由分身角色按
  版化风格手册重述；复核不过即降级发布原答案。散文里的第一人称不构成归因。
- Pipeline: 抽取为 LLM 全文直抽（每视频整篇转写 >8000 字切块重叠、按 quoteStart
  去重、Prompt/Schema/模型/转录哈希四联指纹，任一变化即失效重抽）；
  `canonicalClaimKey` 由代码生成；无凭据时报错退出，不产出数据（无降级路径）。
- Treat transcript-derived data as noisy ASR output (`字幕: ai-zh`); every call keeps
  verbatim quote + BV + date provenance; UI surfaces "AI 抽取可能有误" disclaimers.
- Planning artifacts in `openspec/` (schema `spec-driven`)。已完成归档于
  `openspec/changes/archive/`；在途：`django-agent-platform`（48/50，余 3.2 / 7.1
  待凭据）、`judgment-agent-trace`（48/49，8.2 待凭据）、`unify-django-app`
  （55/56，仅 8.6 闸门未动）、`production-deploy`（23/24，余人工确认实时推送与
  一次真实的仅采集文件推送）、`split-deployment`（提案待审）、`anonymous-asking`
  （代码已落地，余上线核对；它的规格改写落在 `unify-django-app` 与
  `judgment-agent-trace` 的在途增量里，随它们归档）。
- **部署件**：主机地址、数据库与 Redis 的地址、角色名、口令不进任何入库文件，只进
  服务器上的 `.env`（`.env` 按键取值，不要 `source` 整个文件）；域名经环境变量注入，
  按字面出现的地方只有两处：`ops/nginx/` 下交给维护者粘贴进面板的站点配置（面板
  不做变量替换，文件名即域名——测试只放行这一个），以及 README 等仓库说明里的
  线上地址（运行手册与运维脚本里仍然不写）。仓库不提供自带的 TLS 入口：对外入口
  一律是主机上已有的反向代理。
  镜像的 `ENV` 只允许进程级设置——连接串与密钥一经 ENV 固化就会带进运行期（占位的
  `REDIS_URL` 会压过 `.env` 的分项变量），构建期占位值只作用于 `collectstatic`
  那一条命令。健康检查端点列入跳转豁免（`SECURE_REDIRECT_EXEMPT`）：探针是明文
  直连的，位于反向代理之后时不豁免就永远拿不到 200。`ops/` 下的脚本兼容 macOS
  自带的 bash 3.2；推送钩子运行时工作目录是 `.git`，工作区按脚本路径推算。
  `seed_demo` 不经过队列，验证 worker 要往队列里投一条真实提问。应用容器带内存
  上限，`docker compose exec` 进去跑管理命令会把 web 进程挤到被系统杀掉
  （2026-12-19 实测）——管理命令用一次性容器（`docker compose run --rm --no-deps`）
  或在开发机上执行。`RunEvent` 追加式、
  数据库层拒绝删除，自检用的运行走演示或评测来源。
- Site shell & tokens: 全部页面共用 `backend/templates/base.html`（吸顶页眉、
  窄屏菜单、提问入口、已登录时的用户名与退出、`og` 元信息）；视觉令牌在 `backend/assets/css/app.src.css`
  的 `@theme static` 块（与旧 Astro 版同值），`.pill*` 是真实类名（时间线卡片经
  `innerHTML` 渲染）。Never put maintainer instructions in page bodies — footer
  `footnote` slot only. 空态收缩与导航「只指向真实板块」由 `has_calls` 驱动。
- 匿名提问（`anonymous-asking`）：额度配在 `settings.ANONYMOUS_ASK`（为 0 时页面与
  当日用完同形），由运行表推导、事务级咨询锁占位，零用量的失败自动退回；匿名提问
  没有账号（`Run.user` 可空，`AnonymousAsk` 既是来源记录也是标记）并对所有人公开——
  可见性判定只有 `apps/agent/services/access.py` 一份，页面与 WebSocket 共用，不要在
  别处再判一次归属。IP / 归属地 / User-Agent 只进 `AnonymousAsk`、只走后台，不进
  `Run`、页面载荷与事件；访客地址只信 `X-Real-IP` 且仅在反向代理之后。归属地用
  PyPI 依赖 `py-ip2region` 加不入库的离线数据文件（`backend/tools/fetch_ip2region.py`
  按提交号下载并核对 sha256：镜像构建时自动执行，本机放 `backend/.tools/`，位置由
  `settings.IP2REGION_XDB` 指定），解析不出一律「未知」，绝不阻断提问。
  外壳不向访客提供登录入口。
- 语料层页面（`fan-corpus-pages`，`apps/site/corpus_views.py`，服务在
  `apps/kb/services/{corpus,transcripts,snippets,glossary,reader_search,paging}.py`）：
  `/search/`（`?q=&year=&match=pinyin`）、`/videos/`、`/videos/<BV>/`（行锚点 `#L<n>`，
  高亮只用 CSS `:target`）、`/terms/`、`/terms/<词条>/`，以及首页「最新口播」「名场面回顾」。
  只读 `Document` / `Chunk`，作用域只有 `corpus.transcript_*` 一份（在用的口播转录语料）；
  不需要模型凭据，不读访客地址、不按访客限流。搜索三级级联不融合（原文逐字 → 同音 →
  分词），命中以视频为单位；点位写法与「独立出现」判定复用问答检索的 `level_variants` /
  `mentions_form`，不要另写一套。**命中条件必须单独跑在 `kb_chunk` 上**（`_hits`）：带上
  语料连接或 `IN` 子查询后优化器弃用 trigram 索引（全量语料实测 0.3ms → 138ms）；点位正则
  两侧的边界字符类切不出三元组，要先 `ILIKE` 预筛再正则复核；两字中文词只有一个三元组，
  顺序扫描是下限（百毫秒级），几种写法各查一条再合并、不要 OR 进同一条语句。词条索引
  按语料版本指纹（`corpus.corpus_version()`）在进程内缓存、线程锁防并发重建，冷构建秒级。
- Animations: CSS + native APIs only (no libraries); every animation MUST respect
  `prefers-reduced-motion`. `.reveal` 初始隐藏 gated on `html.js`；canvases 带
  `.js-only` + `<noscript>`。维护者 macOS 开着 Reduce Motion——验动效必须 headless
  Chrome 走 CDP `Emulation.setEmulatedMedia`。
- Backend config: `backend/config/settings/{base,dev,test,prod}.py`, selected by `DJANGO_ENV`
  (default `dev`). `.env` is loaded **at settings-import time** from repo-root `.env` first,
  then `backend/.env` with `override=True` — **环境变量不覆盖 .env 文件**：想用环境变量
  指向临时数据库会静默落回真实库（2026-12-11 踩过），重定向用 `TEST_DATABASE_URL`
  （pytest）或改 .env。生产 TLS 开关统一由 `BEHIND_REVERSE_PROXY` 驱动（见 prod.py）。
- WebSocket: `ASGI_APPLICATION` + `apps/agent/routing.py` 映射 `ws/runs/<id>/`；
  `"daphne"` must precede `staticfiles`（否则 `daphne.E001`）；dev 别用裸 daphne CLI
  （不服务静态）。共享 Redis 是 5.0.x：redis-py 回退 RESP2 的 warning 是预期的。
- Secrets redline: `.env` is gitignored and has **never** been committed. Tracked files
  MUST NOT contain instance hosts, database role names, passwords, cookies or tokens —
  `.env.example` carries placeholders only. 提交任何后端文件前用本地 `.env` 逐值 grep 复核。
- `backend/` 自包含（Tailwind 独立可执行 + 原生 JS；无 Node）；生产镜像由根
  `Dockerfile` 构建（含 `data/`；编排把宿主 `data/` 只读挂载保证语料新鲜）。
