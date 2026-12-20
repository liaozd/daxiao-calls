# 大霄市场预测追踪 (daxiao-calls)

从李大霄公开视频口播转录（每日更新）自动抽取可验证的市场预测，附上证指数走势
验证。Django + 模板单项目：公开追踪页匿名可浏览，未登录也能提问（溯源问答与
AI 分身问答，答案逐字可溯源；每天共 10 次，先到先得）。

线上站点：[https://daxiao.lumiq.top/](https://daxiao.lumiq.top/)

![screenshot](https://github.com/liaozd/daxiao-calls/raw/main/docs/screenshot.png)

路线图见 [docs/roadmap.md](./docs/roadmap.md)。

## 站点内容

- **首屏大图**：上证指数 2019→今 折线，市场预测按日期标注（红=看多、绿=看空，
  国内红涨绿跌约定），点击标注点弹出详情卡片（原文摘录、预测日收盘、30/90 交易日
  涨跌幅、B 站原视频链接）
- **预测时间线**：候选预测卡片流，按年/类型筛选
- **点位追踪表**：预测日收盘与 30/90 交易日涨跌幅
- **年度战报**：按透明口径汇总年度语义观点、方向分布、验证结果与代表案例
- **可验证观点卡**：为已确认语义观点生成独立静态页，包含原文、条件、验证状态和 BV 链接
- **关于**：数据来源、AI 字幕声明、免责声明、开源协议
- **口播全文搜索**：按词查找原话，先原文逐字、再同音、再分词；点位的各种写法
  （3000 / 三千 / 三千点）按同一口径召回，每条结果直达转录里的具体一行
- **最新口播**：按时间由近及远的视频列表，单视频页是完整逐字转录（每一行可锚点）
- **口头禅与主题词条**：每个词在多少个视频里出现、首末提及日期与每一次提及的原文

## 问答与执行过程

在「提问」页可以发起两类问答：**溯源问答**（默认，结论带逐字引用）与
**AI 分身问答**（同一结论以李大霄口吻重述，复核不过即回退）。

未登录也能提问：全部访客共用每天 10 次的额度（北京时间自然日，先到先得，用完
次日 0 点重置）。匿名提问的问题、答案与执行过程对所有人公开，提问页下方列出最近
的匿名提问；额度用完后仍可查看。匿名提问会记录 IP 与归属地，仅站点维护者在后台
可见。

对「说过吗、准吗、到了吗」一类问题，回答先经**系统核对**：把说法结构化为断言
（原话 + 宣称日期 + 点位或方向），由代码按交易日口径计算，结论只有四态——
已兑现 / 未兑现 / 尚未到期 / 无法验证。答案正文与计算结果相左时会被打回修订；
「尚未到期」不会被呈现成「未兑现」。每条核对在运行页有独立卡片，标明所用口径。

运行页呈现完整**执行过程**：流水线（聚合 / 展开双模式）、可过滤的事件时间线、
七类决策卡片（路由 / 工具选择 / 引用判定 / 核对裁定 / 修订 / 拒答 / 分身复核）、
节点三层详情（含实际发送的提示词与模型原始输出）与分阶段开销。实时观看与事后
回放是同一份事件日志的两次渲染，断线重连不丢事件。禁用脚本时页面直接呈现完整
最终过程。

![执行过程：流水线与决策卡片](docs/agent-trace.png)

没有模型凭据时可以用脚本化演示走通完整链路（真实图 / 工具 / 闸门，只有「模型」
是脚本）：`python manage.py seed_demo --pace 3`，以输出的 demo 账号登录即可观看
实时点亮；维护者可用 `python manage.py showcase <run_id> --on` 把一次运行发布为
公开示例（导航出现「示例」入口，匿名访客可观看其完整过程与重放，`--off` 撤回）。

## 数据管线

公开仓库只消费已经采集的数据，不包含爬虫、cookies 或自动联网采集步骤。
采集由维护者在私有仓库完成：B 站转写写入 `data/transcripts/`，上证指数日线
写入 `data/index.json`；提交数据后，在 `backend/` 下运行：

```bash
cp ../.env.example ../.env   # 填 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL（OpenAI 兼容接口）
python manage.py update      # 抽取 → 行情 → 年度统计 → 运行记录（一条命令）
```

流程：LLM 全文直抽（每视频整篇转写 + 元数据 → 结构化观点 → 原文对齐/归属/置信度
校验）→ 观点存 Postgres → 行情同步 → 年度统计与 LLM 摘要。正则召回已退役：
无 LLM 凭据时管线报错退出，不产出任何数据。

- LLM 结果必须通过引用对齐（逐字或编辑距离 ≤3 的 ASR 同音纠正）、说话人归属、枚举和置信度
  校验；低置信度或归属不明的结果进入复核队列，不进入公开统计或观点卡。
- 缓存键包含 BV、转录哈希、Prompt/Schema 版本和模型版本；升级任一项会自动重抽受影响视频。
- 视频标题、发布日期和时长从转录元数据按 BV 关联到观点，不调用 LLM，也不改变原文。
- 全量重抽以金标评测为门槛：`python manage.py gold` 生成分层抽样标注清单
  （`data/gold/`，人工标注），`python manage.py eval` 输出精确率/召回率与字段准确率；
  标注未完成时 `python manage.py update` 阻断（试点可用
  `python manage.py extract -- --limit 150`，越过门槛用 `--skip-gate`）。
- 数据清空后站点显示「观点数据生成中」空状态，行情曲线不受影响。
- 日更脚本：仓库根 `./update.sh`（提交转写 → `manage.py update` → push）。

## 评测

问答质量的回归评测：`python manage.py agent_eval`（`manage.py eval` 是观点域的
金标评测，两者互不影响）。评测集在 `data/eval/agent-v1.jsonl`，每行一条用例，
带期望（路由 / 拒答类型 / 必须引用的来源 / 期望裁定）与标签。

- `--check`：只校验评测集结构与来源存在性，不执行
- `--save data/eval/reports/<名字>.json`：保存报告
- `--compare <报告>`：与基线对比；样本不足的指标不给差值结论

指标全部从事件日志计算（路由准确率、拒答合理性、引用接受率、必须引用来源、
数字与裁定一致率、裁定准确率、语料内指令安全、成本与耗时），分母为零显示
「无数据」。评分写回对应运行（运行页可见），并按通用可观测性评测字段随链路
导出。未配置模型凭据时命令明确报错退出，不产出评分。评测运行标记 origin=eval，
不混入「我的提问」历史。

## 本地开发

前端是 Django 模板，没有第二套静态构建；以下命令都在 `backend/` 下执行
（`uv run` 会自动使用 `backend/.venv`，也可以直接用 `.venv/bin/python`）：

```bash
uv sync                                   # 依赖装在 backend/.venv
cp ../.env.example ../.env                # 数据库 / Redis / 密钥；.env 不入库
uv run python manage.py doctor            # 只读自检：连通性、扩展、凭据、语料、样式、迁移
uv run python manage.py migrate
uv run python manage.py ingest            # bars + corpus，幂等可重跑
uv run python manage.py runserver 8000    # http://127.0.0.1:8000/（公开页）/ /ask/（提问）
```

一个进程即前后端一体：页面由 Django 模板渲染。样式由 Tailwind 独立可执行文件
构建（`python tools/build-css.py`，产物入库；改样式加 `--watch`），图表脚本是
`static/js/` 里的原生 ES 模块与按需 ECharts 包——全链路不需要 Node。

测试与检查：

```bash
.venv/bin/python -m pytest            # 单元层（默认不连库）
docker compose up -d test-db          # 本机容器（127.0.0.1:55432）
.venv/bin/python -m pytest -m db      # 集成层
.venv/bin/ruff check .                # lint
```

数据与凭据边界（由配置与测试强制，不依赖约定）：

- 语料目录对后端**只读**；`ingest` 幂等可重跑，单篇失败隔离，不产生半成品记录。
- 每条观点必须携带逐字原文、视频编号与日期；未通过原文对齐闸门的结论不进入回答。
- 模型消息正文默认不采集（`TRACING_CAPTURE_MODE=NO_CONTENT`），开启采集需显式配置脱敏键。
- 仓库内不保存实例地址、数据库角色名与口令；`.env*` 模板只有占位符。
- 测试默认不连库；需要真实 Postgres 的集成层跑在 `compose.yaml` 的本机容器上，
  凭据不写入仓库。

## 部署（单节点 Docker）

前置：一台能常驻运行容器的 Linux 主机；从主机能访问的 PostgreSQL（pgvector +
pg_trgm）与 Redis；一个域名，以及主机上一个终止 TLS 的反向代理（如主机面板的
Nginx）。应用只绑回环地址，仓库不提供自带的 TLS 入口。完整步骤与日常运维见
[docs/runbook.md](./docs/runbook.md)。

```bash
git clone https://github.com/liaozd/daxiao-calls && cd daxiao-calls
ops/preflight.sh                         # 只读预检：端口占用、资源、出网、依赖连通性
cp .env.example .env                     # 填数据库 / Redis / 密钥 / 对外地址；.env 不入库
./deploy.sh                              # 构建 → 迁移 → 启动 → 核对
```

**主机拉不到 GitHub 时，从本机推送发布**（主机上的仓库已建好、`.env` 已填）：

```bash
# 只做一次：给主机起别名。主机地址与端口只留在本机配置里，不进仓库
git remote add prod ssh://root@<主机地址>:<SSH端口>/opt/daxiao-calls

# 每次发布三步
git push origin main                     # 代码留在 GitHub
git push prod main                       # 推到主机：钩子提示「需要发布」，不会自动上线
ssh -p <SSH端口> root@<主机地址> 'cd /opt/daxiao-calls && ./deploy.sh'
```

推送只更新主机当前检出的那个分支（`receive.denyCurrentBranch=updateInstead`）；
主机检出的还是别的分支时，先把它切过来，之后日常就推 `main`：

```bash
git push prod main:<主机上的分支名>
ssh -p <SSH端口> root@<主机地址> 'cd /opt/daxiao-calls && git checkout -b main && ./deploy.sh'
```

首次构建会多花几分钟：依赖层重建，并在构建时下载归属地数据文件（约 11 MB，核对
sha256）。`deploy.sh` 自己跑迁移并用一次性容器，不需要进容器执行命令。

- `app`：Daphne（HTTP + WebSocket 一进程），只绑主机回环地址上的 `APP_PORT`
  （默认 8000，被占用时在 `.env` 里改）；由前置反代终止 TLS
  （`BEHIND_REVERSE_PROXY=1`）
- `worker`：Celery 消费 `daxiao_calls` 队列执行问答（与 app 同镜像），并发默认 1
  （`WORKER_CONCURRENCY`）
- 与其它服务同主机：`APP_MEM_LIMIT` / `WORKER_MEM_LIMIT` 设内存上限，容器日志轮转，
  历史镜像保留最近 5 个
- 发布后核对 `ops/verify.sh`：健康检查 → worker 就绪 →（配置 `SITE_URL` 后）
  HTTPS、明文跳转、HSTS、WebSocket 握手；任一项失败，发布命令以非零退出
- 反向代理必须转发 `X-Forwarded-Proto` 与 WebSocket 升级头，并去掉按扩展名截留
  `.js` / `.css` 的静态站点规则；可直接使用的 `location` 片段见运维手册
- 主机拉不到远端仓库时改为从本机推送（见上）；钩子在只有采集文件变化时自动重新入库，
  含代码变更时提示发布（见运维手册「日常推送」）
- 健康检查：`GET /healthz/`（数据库不可用时 503）
- 回滚：`deploy.sh` 为每版镜像保留时间戳标签，把它指回 `daxiao-calls:current` 后
  `./deploy.sh --no-build`；数据库迁移不回退

镜像构建为纯 Python（依赖经 `uv`，样式与脚本产物已入库），不需要 Node。
语料目录 `data/` 以只读卷挂载进容器，采集文件更新后容器即读到新鲜文件。

## 开源协议

- 代码：[MIT](./LICENSE)
- 转录衍生数据（`data/*.json`）：[CC BY-NC-SA 4.0](./DATA-LICENSE.md)

## 免责声明

本站内容为对公开视频言论的自动摘录与统计，AI 字幕与自动抽取可能有误，
引用请以 B 站原视频为准。所有内容仅为信息整理与记录，**不构成任何投资建议**。
股市有风险，投资需谨慎。
