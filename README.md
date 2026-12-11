# 大霄市场预测追踪 (daxiao-calls)

从 [lidaxiao-transcripts](https://github.com/liaozd/lidaxiao-transcripts)（每日更新的
李大霄视频口播转录）自动抽取可验证的市场预测，附上证指数走势验证的**纯静态站点**。
部署于腾讯 EdgeOne Pages，无后端、无数据库，运行时零外部请求。
`refactor-dev` 分支在此之上增加 Django 后端（语料入库 + 可溯源问答），见下文「后端」。

![screenshot](https://github.com/liaozd/daxiao-calls/raw/main/docs/screenshot.png)

路线图见 [docs/roadmap.md](./docs/roadmap.md)。

## 在线访问

部署后填入 EdgeOne 默认域名（`*.edgeone.app`，免备案）。绑定自定义域名需 ICP 备案。

## 站点内容

- **首屏大图**：上证指数 2019→今 折线，市场预测按日期标注（红=看多、绿=看空，
  国内红涨绿跌约定），点击标注点弹出详情卡片（原文摘录、预测日收盘、30/90 交易日
  涨跌幅、B 站原视频链接）
- **预测时间线**：候选预测卡片流，按年/类型筛选
- **点位追踪表**：预测日收盘与 30/90 交易日涨跌幅
- **年度战报**：按透明口径汇总年度语义观点、方向分布、验证结果与代表案例
- **可验证观点卡**：为已确认语义观点生成独立静态页，包含原文、条件、验证状态和 BV 链接
- **关于**：数据来源、AI 字幕声明、免责声明、开源协议

## 数据管线

公开仓库只消费已经提交的数据，不包含爬虫、cookies 或自动联网采集步骤：

```bash
npm run update
```

流程：LLM 全文直抽（每视频整篇转写 + 元数据 → 结构化观点 → 原文对齐/归属/置信度校验）→
读取 `data/index.json` → 生成 `data/*.json` 与年度事实 → 自动 commit + push →
EdgeOne Pages 自动构建上线。正则召回已退役：无 LLM 凭据时管线报错退出，不产出数据。

维护者先在私有仓库完成采集：B 站转写写入 `data/transcripts/`，上证指数日线写入
`data/index.json`；提交数据后再运行上述公开管线。公开贡献者不需要私有爬虫或登录凭据。

- LLM 结果必须通过引用对齐（逐字或编辑距离 ≤3 的 ASR 同音纠正）、说话人归属、枚举和置信度
  校验；低置信度或归属不明的结果进入本地复核队列，不进入公开统计或观点卡。
- 缓存键包含 BV、转录哈希、Prompt/Schema 版本和模型版本；升级抽取规则后会自动重抽受影响视频。
- 视频标题、发布日期和时长从转录元数据按 BV 关联到观点，不调用 LLM，也不改变原文。
- 全量重抽以金标评测为门槛：`npm run gold` 生成分层抽样标注清单（`data/gold/`，人工标注），
  `npm run eval` 输出精确率/召回率与字段准确率；标注未完成时 `npm run update` 阻断
  （试点可用 `npm run extract -- --limit 150`，越过门槛用 `--skip-gate`）。
- 数据清空后站点显示"LLM 抽取尚未运行"空状态，行情曲线不受影响。
- `--no-commit` / `--no-push` 用于本地预览，不触发部署。

```bash
cp .env.example .env   # 填 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL（OpenAI 兼容接口）
```

## 本地开发

在项目根目录执行：

```bash
npm install       # 首次运行或依赖变化时执行
npm run dev       # http://localhost:4321
```

仓库已包含行情与转录数据，浏览站点不需要配置 `.env`；观点数据在首次 LLM 抽取实跑前为空，
页面显示空状态。只有调用 LLM 抽取观点时，才需要配置 `.env`。

常用命令：

```bash
npm run build     # 构建静态网站，产物 dist/
npm run preview   # 预览构建产物，默认 http://localhost:4321
npm test          # 抽取、缓存、验证与年度统计夹具测试
npm run insights   # 仅从现有 calls/index 数据重建 data/insights.json
```

如需让开发服务在关闭当前终端后继续运行，可后台启动：

```bash
nohup npm run dev -- --host 127.0.0.1 > /tmp/daxiao-calls-dev.log 2>&1 &
```

访问 http://127.0.0.1:4321/ ，日志位于 `/tmp/daxiao-calls-dev.log`。前台运行时按
`Ctrl+C` 停止；后台运行时先执行 `lsof -ti:4321 | xargs kill` 停止服务。

## 后端（`refactor-dev` 分支）

`refactor-dev` 在本仓库内增加 Django 后端：转写语料入 Postgres（`pgvector` + `pg_trgm`）、
关键词与向量双路混合检索、以及带引用闸门与追加式事件日志的问答 agent harness。
上面的静态站与它互不依赖，各占一个端口，可同时运行。

以下命令均在 `backend/` 下执行（`uv run` 会自动使用 `backend/.venv`）：

```bash
uv sync                                  # 依赖装在 backend/.venv
cp .env.example .env                     # DSN / Redis / LLM 凭据；.env 不入库
uv run python manage.py doctor           # 只读自检：连通性、扩展、建扩展权限、凭据、语料、样式产物
uv run python manage.py migrate
uv run python manage.py ingest           # bars + corpus，幂等可重跑；缺 LLM 凭据时只写文本与定位符
uv run python manage.py search "3300点"  # 返回命中片段 + 定位符 + 溯源元数据
uv run python manage.py runserver 8000   # http://127.0.0.1:8000/admin/
```

仓库根的 `.env` 也会被读取（与既有 TS 管线共用 LLM 凭据），`backend/.env` 中的同名键优先。

一个进程即前后端一体：页面由 Django 模板渲染。样式由 Tailwind 独立可执行文件构建
（`backend/` 下 `python tools/build-css.py`，产物入库；改样式时加 `--watch`），
全链路不需要 Node。公开页（首页 / 年度战报 / 观点卡）匿名可访问；提问入口在
`/ask/`（登录后），答案页在 `/runs/<id>/`。
`DJANGO_ENV` 选择 `dev` / `test` / `prod` 配置层，默认 `dev`。

两种回答方式（提问页可选）：

- **溯源问答**（默认）：平台口吻给出结论与逐字引用。
- **分身问答**：先用同一套流水线产出通过全部闸门的溯源答案，再由 AI 分身以
  李大霄的口吻重述。引用一字不改、逐字复核；复核不过（含润色预算超限）时自动
  回退为中性答案并在页面明示。分身模式强制呈现「AI 分身、非本人」声明；
  拒答（含越界类）不进润色层，两种模式的拒答口径完全一致。
  分身口吻来自 in-repo 风格手册（`backend/apps/agent/services/persona.py`），
  每个风格样本都带 BV 号出处，加载时逐字核对。

数据与凭据边界（由配置与测试强制，不依赖约定）：

- 语料目录对后端**只读**；`ingest` 幂等可重跑，单篇失败隔离，不产生半成品记录。
- 每条观点必须携带逐字原文、视频编号与日期；未通过原文对齐闸门的结论不进入回答。
- 模型消息正文默认不采集（`TRACING_CAPTURE_MODE=NO_CONTENT`），开启采集需显式配置脱敏键。
- 仓库内不保存实例地址、数据库角色名与口令；`.env*` 模板只有占位符。
- 测试默认不连库；需要真实 Postgres 的集成层跑在 `compose.yaml` 的本机容器上，
  凭据不写入仓库。

## 部署（EdgeOne Pages）

1. 控制台创建 Pages 项目，绑定 GitHub 仓库 `liaozd/daxiao-calls`
2. 框架预设置选 Astro，构建命令 `npm run build`，产物目录 `dist`
3. push 即自动部署；数据更新由 `npm run update` 的 push 触发，无需人工干预

## 开源协议

- 代码：[MIT](./LICENSE)
- 转录衍生数据（`data/*.json`）：[CC BY-NC-SA 4.0](./DATA-LICENSE.md)

## 免责声明

本站内容为对公开视频言论的自动摘录与统计，AI 字幕与自动抽取可能有误，
引用请以 B 站原视频为准。所有内容仅为信息整理与记录，**不构成任何投资建议**。
股市有风险，投资需谨慎。
