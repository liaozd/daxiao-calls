# Tasks

> 开工前置（不计入任务）：数据库层用例依赖 `docker compose up -d test-db`（127.0.0.1:55432）；并发用例需要真实 Postgres 的多连接，不能跑在测试事务里。

## 1. 归属模型与访问边界

- [x] 1.1 模型与迁移：`Run.user` 改为可空，新增 `AnonymousAsk`（与运行一对一：IP、归属地、运营商、User-Agent），改写 `Run.user` 上方的注释；verify: 迁移在测试库上可应用；数据库层用例——登录用户、评测（`agent_eval`）与演示（`seed_demo`）的运行照常带账号；匿名提交路径建立的运行 `user` 为空且有来源记录。2026-12-19：迁移 `0012_run_user_nullable_anonymous_ask`；`tests/test_anonymous_asking_db.py` 覆盖匿名运行无账号、来源记录为标记、按运行时间由近及远；`test_seed_demo_db.py` 与 `test_agent_eval_db.py` 各补一条「运行照常带账号」的断言
- [x] 1.2 统一可见性判定（`apps/agent/services/access.py`）：维护者看全部、登录用户看自己的、任何人看公开运行（公开示例或匿名提问）、其余不可见；接入 `_owned_run`、`_run_for_viewing`、`login_or_showcase` 与 `RunConsumer`（公开运行的实时通道对未登录连接开放）；verify: 数据库层用例——任何人（含从未提交过问题的未登录访客）能打开匿名提问的运行页、轨迹片段、节点详情与引用出处，并能建立 WebSocket 观看进行中的运行；登录用户的非公开运行对他人仍与不存在同形；公开示例的行为不变；`test_run_push_db.py`、`test_showcase_db.py`、`test_trace_page_db.py`、`test_run_history_db.py` 既有用例不回退。2026-12-19：装饰器改名 `login_or_public`；相关模块 65 个数据库层用例通过。顺带的变化：已登录的非归属者现在也能打开公开示例的运行页，与匿名访客、与匿名提问一致

## 2. 每日额度与提问页

- [x] 2.1 配置与额度推导：`config/settings/base.py` 新增 `ANONYMOUS_ASK`（每日总量默认 10）；`apps/agent/services/anonymous_asking.py` 给出日界、今日占用数、剩余数与状态；verify: 单元用例——Asia/Shanghai 零点前后分属两天；失败且零用量不计入，拒答计入，产生用量后失败计入，排队 / 执行中 / 中断待续跑计入；总量为 0 与当日用完得到同一个状态；不读取任何新的环境变量（`test_env_template_*` 保持通过）。2026-12-19：日界、状态优先级、凭据判定共用在 `tests/test_anonymous_asking.py`（单元层）；占用口径与同态在 `tests/test_anonymous_asking_db.py`（数据库层）
- [x] 2.2 提交路径：凭据未配置或剩余额度为 0 时不创建运行并返回相应页面；否则在同一事务内取事务级咨询锁 → 数数 → 创建运行与来源记录 → 提交后投递任务；verify: 数据库层用例——总量为 N 时第 N+1 次被拒且运行数不变；总量为 0 时任何提交都不创建运行；多线程同时抢最后一个名额恰有一个成功（真实 Postgres、多连接）；每次被接受的提交都留下一条来源记录。2026-12-19：提交在 `apps/site/views.py` 的匿名分支，占位在 `anonymous_asking.reserve`（同一事务内取事务级咨询锁 → 数数 → 建运行与来源记录）。用例在 `tests/test_anonymous_asking_db.py`：第 N+1 次提交返回 429 且运行数不变；总量为 0（429）与凭据未配置（503）时都不创建运行；空白问题返回 400 且不占名额；8 个线程同时抢最后一个名额恰有一个成功；先取咨询锁后数数；每次被接受的提交都带一条来源记录
- [x] 2.3 提问页状态与告知：凭据判定从 `doctor._check_llm` 抽成共用函数（`doctor` 与提问页读同一判定）；提问页按「可用 / 今天的额度已经没有了 / 问答暂未开放」三种状态呈现——可用时显示表单、今日剩余与重置时间，另外两种不显示表单并说明原因（额度用完时写明明天 0 点重置）；三种状态下方都列出最近的匿名提问；表单旁给出两处告知（问答将公开展示；会记录 IP 与归属地，仅维护者可见）；verify: 数据库层用例逐一覆盖三种状态的 GET 与 POST，断言不能提问的两种状态仍渲染历史列表、告知位于表单之前；`test_persona_db.py` 与 `test_site_pages_db.py` 中「提问需登录」的两条用例改写为「未登录访客按状态看到提问页」并保持通过；`test_doctor.py` 不回退。2026-12-19：凭据判定抽成 `apps/agent/services/llm.py` 的 `missing_chat_keys`（网关、`doctor`、提问页三处共用）；不可用状态的 POST 返回 429（额度用完）或 503（凭据未配置）。用例抓到一处真问题：模板注释跨了两行，被当成正文渲染进页面，已改为单行
- [x] 2.4 最近的匿名提问与回提问页：提问页下方按时间由近及远列出最近的匿名提问（问题、时间、状态，可逐条打开），没有任何匿名提问时不渲染该区块；运行页给匿名提问「回提问页」的途径；verify: 数据库层用例——有匿名提问时按由近及远列出且不含登录用户的提问，没有时不渲染；模板用例覆盖运行页的回提问页链接
- [x] 2.5 外壳：`base.html` 的桌面与窄屏导航对所有人显示「提问」，移除窄屏菜单里的「登录」项，桌面端不补登录入口；verify: 模板用例断言未登录时桌面与窄屏导航都有提问入口、页面不含登录入口，已登录时的「提问 / 我的提问 / 用户名退出」不变；headless Chrome 经 CDP 在 1440 与 390 两种视口、减弱动效开关两种状态下截取提问页三种状态与匿名提问列表，窄屏无横向溢出（维护者本机默认看不到动效，必须走 CDP 模拟）。2026-12-19：顺带把 403 页的「去登录」换成「去提问」；样式产物无需重建（用到的类都已存在）；12 张截图（三种状态 × 两种视口 × 两种动效偏好）窄屏下 `scrollWidth` 均等于视口宽度、页面上登录入口为 0

## 3. 来源记录

- [x] 3.1 访客地址解析（`apps/agent/services/source.py`）：`BEHIND_REVERSE_PROXY` 开启时取 `X-Real-IP`，否则取对端地址；用 `ipaddress` 校验，非法即回退；IPv4 映射地址归一；不采信 `X-Forwarded-For`；verify: 单元用例——开启代理时以 `X-Real-IP` 为准，伪造的转发链不影响结果，关闭代理时忽略代理头，非法头回退到对端地址。2026-12-19：用例在 `tests/test_anonymous_asking.py`（纯单元，不连库）；另覆盖 IPv4 映射地址归一、User-Agent 超长截断到 300 字符、地址解析不出时记为空而不是报错
- [x] 3.2 归属地解析：ip2region 读取器作为 PyPI 依赖（`py-ip2region==3.0.6`，`uv.lock` 经镜像解析），IPv4 数据文件不入库（`backend/tools/fetch_ip2region.py` 按提交号下载并核对 sha256：本机 `backend/.tools/`，镜像构建时自动执行）；按文件查询，进程内只缓存向量索引；来源、提交号与校验值记在运维手册；verify: `uv sync` 成功，镜像构建在下载数据文件时校验 sha256、不符即失败；用例——公网样例地址解析出省市与运营商，内网地址、IPv6 与库文件缺失都得到「未知」且不抛错；缺库时 `doctor` 给警告而不是失败。2026-12-19：PyPI 上的 3.0.6 与上游提交 `cbedc51` 的绑定只有格式差异，许可 Apache-2.0。首版把读取器与数据文件入库在 `backend/vendor/`——当时记成「不在 PyPI 上」是查询有误；提交推送后维护者要求整个目录不入库，据此改为上面的做法并改写了那个提交。真实解析的两条用例在数据文件缺失时明确跳过（默认输出带 `-ra`，会列出原因）。其间短暂做过「上传到主机再只读挂载」；随后实测云端主机到 GitHub 的域名可用但很慢，改为构建时下载并校验（上下文里已有校验过的文件则直接用）；本机构建走上下文即成，云端主机无文件时下载约 2.5 分钟，主机上不再需要放文件
- [x] 3.3 写入与可见面：后台新增只读列表（按时间，可按 IP 与提问搜索），`RunAdmin` 的搜索在 `user` 为空时不报错；verify: 用例——IP、归属地与 User-Agent 不出现在运行页、轨迹片段与 WebSocket 帧的任何位置；维护者后台能按时间看到记录；非维护者访问后台被拒。2026-12-19：`AnonymousAskAdmin` 只读列表、`RunAdmin` 的「匿名提问」归属栏与来源记录内联；用例在 `tests/test_anonymous_asking_db.py`

## 4. 规格对账与文档

- [x] 4.1 规格落点：核对 `site-shell` 的「访问入口与登录态」「外壳覆盖全部页面」此刻在主规格还是在 `unify-django-app` 的增量里——已在主规格则保留本变更的 MODIFIED delta；仍在增量里则就地改写那两条并从本变更撤掉 `site-shell` delta；同样核对 `execution-visualization` 的「轨迹访问边界」（首句与「他人运行」场景）——已在主规格则在本变更追加 MODIFIED delta，仍在途则就地改写；verify: `openspec validate anonymous-asking --type change --strict` 通过，且不再出现「归档会被拒绝」的提示。2026-12-19：两处都还在途——就地改写了 `unify-django-app` 的 `site-shell` delta（两条）与 `judgment-agent-trace` 的 `execution-visualization` delta（「轨迹访问边界」+「他人运行」，新增场景「匿名提问的内容」），本变更的 `site-shell` delta 已撤掉；两个变更的任务里各留了记录；三个变更 `--strict` 校验均通过、无归档被拒提示
- [x] 4.2 文档同步：AGENTS.md、README、`docs/runbook.md` 更新「提问需登录」的表述；手册写明匿名提问的公开范围、每日总量的含义（设为 0 时页面与当日用完同形）、来源记录的后台位置，以及登录地址不再有入口、维护者直接访问 `/login/`；`ops/verify.sh` 更新 WebSocket 判据的注释（判据不变）；verify: 三份文档里关于提问入口的表述与实现一致；`backend/tests/test_deploy_files.py` 全部通过（手册与运维脚本不含主机名与域名）。2026-12-19：三份文档里不再有「需登录」的旧表述；手册新增「匿名提问」一节与「内容状态」表的一行；`test_deploy_files.py` 21 个用例通过

## 5. 上线核对

- [x] 5.1 全量回归与入库红线：`ruff check .`、单元层与数据库层测试全绿；本次新增与改动的每个入库文件按本机 `.env` 逐值 grep 为空；verify: 命令输出记录在本任务。2026-12-19：`ruff check .` → All checks passed；单元层 567 passed（5.40s）；数据库层 199 passed（31.46s，容器 `test-db` 在跑）。逐值 grep 覆盖 57 个新增与改动的文本文件（数据文件与截图除外）：整值只命中转写目录的仓库内相对路径 `data/transcripts`（AGENTS.md 与 settings 注释里既有的说明，不是主机、角色或口令）；数据库与模型网关连接串拆出的主机、账号、口令零命中；Redis 账号名是个常用英文单词，命中的都是同词的无关用法；端口号与库序号不参与比对。`.env` 里 `LLM_API_KEY` 此刻为空——凭据配好后、下次提交前这项要重跑。同日移除入库目录、读取器改走 PyPI 之后重跑：`ruff check .` 通过，单元层 569 passed，数据库层 199 passed，本机 `docker build` 成功（镜像不含数据文件，按编排只读挂载后解析正确）；16 个改动文件逐值比对结论同上
- [ ] 5.2 发布后核对：`ops/verify.sh` 各项通过，对不存在的运行未登录的 WebSocket 握手仍是 403；未登录打开提问页，凭据未配置时看到「问答暂未开放」而不是表单；页面上没有登录入口；verify: 结果记录在本任务

## Workflow follow-up

- 本变更的 delta 只含新能力，归档不依赖顺序；`site-shell` 与 `execution-visualization` 的改写随各自所在的变更（`unify-django-app`、`judgment-agent-trace`）归档进主规格。
- 模型凭据到位后：发布一版，未登录真实提交一次，确认实时过程与回答、另开一个无痕窗口能看到同一次提问、后台出现一条来源记录，结果补记到 5.2。
- 登录用户按人发放点数的额度另起变更；开放注册与登录时恢复外壳的登录入口，另起变更。
