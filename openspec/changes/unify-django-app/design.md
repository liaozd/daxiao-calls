# Design

## Context

动机见 proposal.md「Why」。这里只列决定做法的现状与约束。

**两条线的现状**

- `main`：Astro 站（9 个文件、2252 行）。四类页面共用 `BaseLayout.astro`；首页的派生数据（图表标注、点位层、情绪、节奏、散点、名场面）在构建期由 `src/lib/data.ts` 计算；时间线卡片由内嵌 JSON 经客户端 `innerHTML` 渲染；ECharts 经 Vite 按需注册。
- `refactor-dev`：Django 在 `backend/`，已有提问、答案、原文上下文、登录四类页面与一个极简的 `base.html`。Tailwind 令牌与 `.pill*` 已迁入 `backend/assets/css/app.src.css`（平台变更任务 1.5）。
- TS 管线 `scripts/`：非测试代码约 2000 行、测试约 1100 行。流程为 `extract`（按 BV 增量调模型 → `data/extracted/*.json` + `manifest.jsonl`）→ 聚合成 `calls.json` → `build-insights` 出 `insights.json` → `meta.json`、`changelog.json`；另有金标抽样 `gold` 与评测 `eval`。
- `main` 是 `refactor-dev` 的直接祖先；仓库没有任何 CI；`data/calls.json` 为空，金标 41 个视频零标注。

**已经核实、会决定做法的事实**

- 站点点位层与问答工具的触及口径不同：站点的 `verifyPointLevel` 以宣称日**当日及之后**的第一个交易日收盘为基准、点位与收盘相等时判为向上；`apps/kb/services/levels.first_touch` 以**当日及之前**的交易日为基准、相等时判平。两者分别受 `point-claim-tracking` 与 `hybrid-retrieval` 约束。
- TS 用 `toFixed` 舍入：按双精度的精确十进制值取整，平局取较大的值。Python 的 `round` 与格式化在平局上取偶。涨幅恰为 0.25% 时（如 4000.00 → 4010.00）JS 得 `0.3`、Python 得 `0.2`。
- Django 的 `base.html` 用了 `py-[--spacing-section]`，Tailwind v4 产物是 `padding-block:--spacing-section`，少一层 `var()`，浏览器会丢弃；`py-section` 才生成正确的 `padding-block:var(--spacing-section)`。
- Tailwind v4.3.5 官方发行版附带独立可执行文件（`tailwindcss-macos-arm64`、`tailwindcss-linux-x64`、`tailwindcss-linux-x64-musl` 等及 `sha256sums.txt`），不依赖 Node。Tailwind CLI 能从独立 JS 文件的模板字符串里扫出类名（已在隔离目录实测，主题色类同样生成）。
- `persona` 风格手册在模块导入时校验 `data/transcripts/`，目录缺失会让整个 agent 栈导入失败。
- 平台变更的开放任务 1.2 记录了 Celery 与既有 Redis 5.0 的兼容问题（`inspect ping` 失败、任务积压），尚未解决。

**约束**

`data/transcripts/` 路径被爬虫写死且只读；平台未上线，数据、接口、产物格式一律不做向后兼容；后端只做 Django + 模板；可溯源与内容边界由确定性代码保证；入库文件不得出现实例地址、角色名与口令；动效遵循 `prefers-reduced-motion`。

## Goals / Non-Goals

**Goals**

- 一个仓库、一个分支、一个部署单元、一种后端语言；Node 退出工具链。
- 页面文本、内嵌数据与全部已发布数字与现状等价，且等价有可重复的证据，而不是靠读代码保证。
- 观点、验证、年度统计只在一处计算，首页、年度战报、观点卡共用同一来源。

**Non-Goals**

- 不统一站点层与问答工具的触及口径（见 D4，留作后续）。
- 不做确定性抽取层，不改任何统计口径，不迁执行可视化与问答页的 WebSocket 客户端。
- 不给抽取加并发，不做页面级 HTTP 缓存或 CDN。
- 不把观点卡与问答引用打通。

## Decisions

### D1. 等价证据先行：黄金样本与参考渲染，旧代码过闸后才删

`data/calls.json` 为空，无法用线上数据验证迁移。因此在删除旧实现**之前**，用旧实现产出两份证据：

1. **TS 黄金样本**：一次性生成器（放 `scripts/migration/`，随 TS 一并删除）用固定种子合成一批覆盖各分支的输入，调用每个 TS 纯函数，把输出存为 `backend/tests/fixtures/parity/*.json`。Python 实现必须逐项相等。
2. **Astro 参考渲染**：用同一批合成数据经 `SITE_DATA_DIR` 构建四类页面，保存规范化文本与内嵌 JSON 载荷；截图（1440×900、390×844，reduce 与 no-preference 双态）留作人工并排对照。

等价的边界是页面文本、内嵌数据与交互行为；HTML 标记与类名的差异不在范围内。

**备选（否决）**：逐个移植现有 TS 单测而不比对输出——用例只覆盖作者想到的分支，无法证明实现等价。现有单测仍然移植，但黄金样本才是等价证据。

### D2. 分层：纯函数、薄模型、验证结果读时计算

新增 `apps/claims`。对齐、校验、关系回填、行情验证、点位触及、启发式、年度统计、页面载荷全部是**不碰数据库的纯函数**，输入是内存中的观点与行情列表；模型与视图只做加载与落库。

30/90 日涨跌、方向判断、点位触及**不落库**，每次渲染时由 `IndexBar` 现算。理由：新行情入库后数字自动更新，不存在「行情变了、验证结果还是旧的」的失效问题；首页、年度战报、观点卡天然共用同一来源。

**备选（否决）**：把验证结果存成列——行情每次更新都要全量回填，且漏填即发布过期数字。

### D3. 数据模型与缓存失效

| 现有产物 | 归一后的承载 |
| --- | --- |
| `calls.json` | `Claim`（字段与 `Call` 一一对应，含 `extraction.*` 展平列；`(bv, quote_start, quote)` 唯一） |
| `manifest.jsonl` + `extracted/*.json` | `ClaimExtraction`（每个 BV 一行：指纹、转录哈希、Prompt/Schema 版本、模型、是否当前、用量与成本） |
| `review.jsonl` 的 `rejected_llm_call` | `RejectedClaim`（拒绝原因 + 模型原始输出） |
| `review.jsonl` 的 `llm_call` | `claim_status = needs_review` 的 `Claim`，可直接查询 |
| `insights.json` 的统计 | 读时计算；LLM 摘要存 `YearReport`（见 D7） |
| `meta.json` + `changelog.json` | `PipelineRun`（每次更新一行；最近 50 条成功记录即首页的更新记录） |
| `eval-report.json` | 标准输出，可选 `--out` |

`data/transcripts/` 与 `data/index.json` 是采集落盘文件，保持原位，继续只读。

**已发布观点的定义**：所属 `ClaimExtraction.is_current` 为真的观点。更新命令开始时先对全部视频重算当前指纹，指纹不符的记录标为非当前，其观点立即停止发布并在本轮重抽。这保留了原实现「Prompt 或 Schema 变化后旧结果不再聚合」的行为，并把它延伸到模型变更——原实现在聚合时只校验 Prompt 与 Schema，换模型后旧模型的观点会一直混在新数据里，这是有意收紧。

### D4. 口径与数值语义逐字保持

- 行情验证与点位触及按 TS 语义逐行移植，**不复用** `first_touch`：两者的基准日与相等判定不同（见 Context），替换会让已发布数字变化。
- 舍入实现 `toFixed` 的语义：由双精度的精确十进制值取整，平局取较大的值。
- 引用对齐保持原有窗口（长度在引用 ±2 内、编辑距离 ≤3、取最小距离）与决胜规则。
- 字符串偏移按码点计。JS 按 UTF-16 码元计，两者只对增补平面字符（生僻字、表情）不同；偏移只用于内部去重与金标匹配，不影响对外内容。
- **接受的不等价**：等计数条目的并列排序按码点。原实现用 ICU `localeCompare`，随宿主区域设置变化，本就不是稳定口径；只影响同计数条目的先后。

### D5. 抽取调用走既有模型网关

抽取与年度摘要通过 `apps/agent/services/llm.chat` 发出，与问答共用同一客户端、同一确定性解码（temperature 0 + seed），用量与成本记入 `ClaimExtraction` 与 `PipelineRun`。Prompt 正文逐字迁移，版本号保持 `2026-12-01.1`、Schema 保持 v3——现有金标集与标注格式因此继续有效。

请求流程保持不变：宽松解析第一个 `[` 到最后一个 `]`；不是合法数组时带纠正提示重发一次；仍失败则该视频不写缓存，下次自动重试。

**备选（否决）**：照搬 TS 的裸 `fetch`——第二套模型客户端，且拿不到成本归集。

### D6. 命令面与日更流程

| 现在 | 归一后 | 说明 |
| --- | --- | --- |
| `npm run update` | `manage.py update` | 金标门槛 → 失效清理 → 抽取 → 关系回填 → 行情同步 → 年度摘要 → 运行记录 |
| `npm run extract` | `manage.py extract` | `--force`、`--limit N`，试点不受金标门槛限制 |
| `npm run insights` | `manage.py insights` | 只重算年度摘要 |
| `npm run gold` | `manage.py gold` | 不覆盖已编辑的标注模板 |
| `npm run eval` | `manage.py eval` | 不需要模型凭据 |

行情同步复用 `ingest bars` 的现有逻辑，保证验证读到的是最新 `data/index.json`。

`./update.sh` 仍是日更的一条命令：提交采集文件 → `manage.py update` → push。派生数据不再进 git，站点内容随数据库更新，无需重新构建镜像。命令可以在任何能连到数据库的检出上运行（通常在维护者本机，与现在的做法一致）。

命令名 `eval` 沿用 `npm run eval` 的含义（抽取金标评测）。平台变更 Phase 6 设想的 agent 评测命令尚未落地，届时需另取名或做成子命令。

### D7. 年度摘要时效保护

LLM 年度摘要写入 `YearReport` 时，同时记录它所依据的统计事实的指纹（该年的窗口统计、方向分布、主题与代表案例 ID）。页面只有在指纹与当前事实一致时才展示 LLM 摘要，否则回退为确定性摘要。

原实现每次更新都重写 `insights.json`，摘要天然不会过期；摘要入数据库后这层保护是必需的，否则行情更新后页面会展示与数字不符的文字。

### D8. 页面投影

`src/lib/data.ts` 的全部派生逻辑迁为 `apps/claims/services/pages.py` 里的纯函数。视图把结果序列化后交给模板；时间线保持由内嵌 JSON 在客户端渲染，载荷相同则行为相同。行情列表、观点行集与序列化后的载荷按**数据集版本**做进程内缓存，版本键取自几条廉价聚合查询（观点数与最新校验时间、行情数与最新日期、年报与运行记录数）。

**备选（否决）**：页面级 HTTP 缓存——外壳含登录态，响应带 `Vary: Cookie`，共享缓存实际不会命中；单机下每请求的投影成本很低。

### D9. 统一外壳

`base.html` 取代 `BaseLayout.astro` 与现有 Django 外壳：吸顶页眉、窄屏菜单、只指向当前页面已渲染板块的导航、提问与登录入口、页脚 `footnote` 槽、`og` 元信息。全部页面（公开页、需登录页、404/403/500）继承它。

顺带修正：`py-[--spacing-section]` 改为 `py-section`；站点名统一为「大霄市场预测追踪」，`html lang` 统一为 `zh-CN`（现有 Django 页面为「李大霄喊单追踪」与 `zh-hans`）。首页保留较宽容器，其余页面沿用较窄容器，与现状一致。

### D10. 无 Node 的前端资产链

- **CSS**：用 Tailwind 独立可执行文件重建，**产物 `backend/static/css/app.css` 改为入库**（推翻现行「产物不入库」的约定）。样式很少变动，入库后镜像构建完全不需要样式工具链；`doctor` 的陈旧检查保留。
- **页面脚本**：不经转译的原生 ES 模块，源文件即发布文件。代价是失去 TypeScript 类型检查，由黄金样本测试与浏览器级核对补位。
- **ECharts**：迁移期间用仓库里现有的 esbuild **一次性**构建按需注册的自定义包（折线、散点、柱状，含缩放、提示、图例组件）并入库，附 Apache-2.0 许可与再构建说明。升级 ECharts 时需要一个临时的 Node 环境。
- **哈希文件名**：生产沿用 manifest 存储。页面用一段引导脚本以 `{% static %}` 解析出的地址分别引入 ECharts 与页面模块，再把 ECharts 作为参数传给页面模块——模块内的相对引用不经 manifest 改写，这样绕开该限制。

**备选（否决）**：在 Docker 里保留一个 Node 构建阶段（esbuild + Tailwind）——与「Node 退出工具链」的决定相悖，且开发机也仍需 Node。

### D11. URL 与访问边界

公开页沿用 Astro 的路径：`/`、`/report/`、`/report/<年>/`、`/cards/<id>/`。提问页由 `/` 迁到 `/ask/`，登录后默认落到 `/ask/`。`/runs/...`、`/login/`、`/admin/`、`ws/runs/<id>/` 不变。新增 `/healthz/`。

### D12. 单节点 Docker 部署，连既有 PostgreSQL 与 Redis

- **镜像**：单阶段、纯 Python——`uv sync` → `collectstatic`。包含 `data/`（风格手册的导入期校验需要转录目录，也让 `doctor`、`ingest` 能在容器内运行），以非 root 运行。
- **编排**：`compose.prod.yaml` 起 `app`（Daphne）与 `worker`（Celery）两个容器，同一镜像；数据库与 Redis 用环境变量接入既有实例。提供可选的 Caddy profile，在主机没有反向代理时自动签发 HTTPS。（2026-12-19：可选的 Caddy profile 与 `Caddyfile` 已整体移除——对外入口一律是主机上已有的反向代理，见 `production-deploy` 任务 6.5。）
- **生产配置**：静态资源由 WhiteNoise 从 `collectstatic` 产物提供，带哈希的文件输出长期缓存。TLS 相关开关（安全跳转、HSTS、安全 Cookie、`SECURE_PROXY_SSL_HEADER`）只在「位于反向代理之后」时启用；现行 `prod.py` 无条件开启安全跳转，却又不信任 `X-Forwarded-Proto`，在代理后面会无限重定向。`CSRF_TRUSTED_ORIGINS` 同理显式配置。
- **发布**：一条命令完成构建 → `migrate` → 重启；带标签的旧镜像保留一版用于回滚。
- **环境变量契约**：根目录与 `backend/` 的两份 `.env.example` 合并为一份。

### D13. 退役与切换闸门

全部工作在 `refactor-dev` 上完成。删除 Astro 与 TS 在先（此时 `main` 上的静态站不受影响）。切换是对外动作，设为需要维护者确认的闸门：先把域名指向新主机，再停用 EdgeOne 项目，最后把 `main` fast-forward 到 `refactor-dev` 并推送——顺序不能反，否则 push 会触发一次必然失败的 EdgeOne 构建。

> **2026-12-13 对账（`production-deploy`）**：上面的「先把域名指向新主机」默认了旧站绑有可改指向的自有域名。实际旧站在托管方的默认域名上，改不了指向；新站点已在维护者新增的域名下与旧站并行上线。因此闸门只剩两步：停用 EdgeOne 项目 → `main` fast-forward 并推送。闸门性质不变，仍需维护者确认。

### D14. 与在途变更的对账

- `django-agent-platform`：Phase 5 移交本变更；D17 的终态由「两条线并存」改为归一。其提案列出的三个修改能力中，本变更只为 `insight-presentation` 与 `claim-extraction` 写出与归一相关的 delta；其余条目（例如由 agent 承担语义分类）仍归该变更，且其中关于「正则降级」的表述已因 `llm-only-extraction` 归档而过时。
- `persona-qa-mode`：提问页路径变更，规格文本无需修改。
- `init-calls-site`：两条未归档 delta 里被推翻的需求就地改写并补齐场景；任务 4.3 作废。
- `deterministic-baseline`：已被标记取代，TS 删除后其任务彻底失效；路线图阶段 1.1 同步作废。

## Risks / Trade-offs

- **工作量与周期**（约 2000 行 TS、1100 行测试、2252 行 Astro）→ 分 8 组按依赖推进，每组有独立的等价验收；前三组落地不影响任何现有页面。
- **失去 TypeScript 类型检查与 `npm test`、`tsc`** → 纯函数全部有无数据库的 pytest 覆盖并有黄金样本比对；页面脚本保持小而简单；浏览器级核对走 CDP。
- **ECharts 升级需要临时 Node 环境** → 入库时附再构建说明；图表依赖稳定，升级频率低。
- **已发布数字因实现差异而漂移** → 舍入、基准日、对齐窗口逐项保持；已知差异全部列在 D4，不留在暗处。
- **Celery 与既有 Redis 5.0 的兼容问题未解决**（平台变更任务 1.2）→ 这是部署验收的前置：未解决时问答在归一站点上会停在排队状态。发布说明如实标注，不把「已部署」等同于「问答可用」。
- **观点数据非空仍需模型凭据与金标标注** → 归一不改变此前置条件；站点在首次真实抽取前保持空态。
- **公开页从静态文件变为读库渲染** → 每个请求访问数据库；按数据集版本做进程内缓存；单机足够，数据库不可用时页面返回错误而非陈旧内容。
- **`main` 切换与 EdgeOne 停用是对外且不可轻易撤回的动作** → 闸门任务，需维护者确认后执行；确认前 `main` 始终是对外退路。
- **两套触及口径并存容易被后人误合并** → 在两处代码的文档字符串里互相指认，并注明各自受哪份规格约束。

## Migration Plan

1. **基线**（第 1 组）：旧实现都在时产出黄金样本与参考渲染。
2. **观点域与管线**（第 2–3 组）：Python 实现过黄金样本；TS 保留不动，现有站点不受影响。
3. **页面并入**（第 4–6 组）：Django 页面过参考渲染；Astro 仍在 `main` 上对外服务。
4. **部署**（第 7 组）：新主机与 EdgeOne 并行运行，核对通过后再切换。
5. **闸门 + 退役**（第 8 组）：维护者确认后执行 D13 的切换顺序。

**回滚**：切换前，`refactor-dev` 上各组按提交回退，`main` 不受任何影响。切换后，用保留的上一版镜像重新部署；本变更加入的数据表均为新增，不改动既有表。

## Open Questions

以下问题可以留到部署时回答，不影响规格、做法与任务拆分：

- 主机上是否已有反向代理——决定用可选的 Caddy profile 还是直连应用端口。（2026-12-19 已定：沿用主机既有的反向代理，自带入口已移除。）
- 域名与访问地址——部署时填入环境变量。
- 镜像源——构建主机若拉不动 Docker Hub，需要配置镜像加速；以构建参数预留。
- 切换后是否删除 `refactor-dev` 分支名——两分支内容相同后只是命名取舍。
