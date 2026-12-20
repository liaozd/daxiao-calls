# 运维手册

把归一后的站点部署到一台 Linux 主机，并维持日常发布与更新。对应变更
`production-deploy`（2026-12-13）；文中的命令都在一台真实主机上执行过，与执行的
差异已回写。设计取舍见 `openspec/changes/production-deploy/design.md`。

约定：

- `<仓库>`：主机上的检出目录（本文以 `/opt/daxiao-calls` 为例）。
- `<分支>`：`refactor-dev`——切换闸门执行前 `main` 仍是旧静态站，直接克隆会拿到它。
- 域名、主机地址、数据库与 Redis 的连接信息只出现在**服务器上的 `.env`** 与本机的
  SSH / git 配置里，不进任何入库文件。手册里一律用 `<占位符>`。
- 标【维护者】的步骤在云控制台或主机面板里完成。

## 总览

```
上线前置 ─→ 主机预检 ─→ 主机初始化 ─→ 首次发布（内部核对）
                                              │
                       反向代理配置【维护者】 ─┴─→ 对外核对 ─→ 切换前核对 ─→（闸门）切换

日常：本机改代码 / 采集文件 ─→ git push 到主机 ─→┬─ 只有采集文件：自动重新入库
                                                 └─ 含代码：./deploy.sh 发布
```

## 上线前置

- **主机**：能常驻运行容器的 Linux 主机，装有容器运行时与 compose 插件。与其它服务
  同主机时，留给本项目的内存在 1G 以上（实测两个容器合计约 0.76G）。
- **依赖**：PostgreSQL（需 pgvector 与 pg_trgm）与 Redis，且主机的地址在两者的访问
  白名单里。既可以是托管实例，也可以是主机上自带的。
- **域名**：解析到主机。中国内地节点要求域名已完成备案，否则域名访问会被拦截、
  证书也签发不了。
- **对外入口**：主机上一个终止 TLS 的反向代理，占用 80 与 443 并把请求转发到
  应用端口。应用只绑回环地址，仓库不提供自带的 TLS 入口。
- **本机到主机**：免密 SSH。
- **模型凭据**：没有也能完成部署，站点以空态运行，见「内容状态」。

## 主机预检

在主机上、仓库根目录下执行（只读，不改主机，不输出任何口令）：

```bash
ops/preflight.sh
```

它依次给出：系统与地域、资源、端口占用、容器运行时与镜像源、出网可达性、`.env`
所指依赖的连通性。结论与处置的对应关系：

| 预检结论 | 处置 |
|---|---|
| 80 或 443 已被占用 | 沿用既有反向代理：`.env` 里设 `BEHIND_REVERSE_PROXY=1`，站点配置见「反向代理配置」 |
| 80 与 443 都空闲 | 主机上还没有反向代理：先准备一个（终止 TLS 并转发到应用端口），再按「反向代理配置」操作 |
| 应用端口（默认 8000）已被别的服务占用 | `.env` 里设 `APP_PORT=<空闲端口>` |
| 应用端口显示由容器转发、且提示「本项目的应用已在监听」 | 发布后的正常状态，不用处理 |
| 代码托管不可达 | 主机拉不了仓库：代码与数据从本机推送，见「主机初始化」与「日常推送」 |
| 镜像仓库不可达且没有镜像源 | 先为容器运行时配置镜像源，否则拉不到基础镜像 |
| 基础镜像仓库可达，但构建停在拉取镜像层（进度一直是 `0B`） | 取得到清单、取不到数据：按「首次发布」一节的办法经镜像站把基础镜像拉到主机 |
| 数据库或 Redis 不可达 | 检查对端访问白名单是否包含本主机的地址 |

预检只给结论，不替人做决定：在共享主机上自动改配置，出问题时无法归因。

## 主机初始化

### 1. 建立接收推送的仓库

主机能访问代码托管平台时，`git clone -b <分支> <仓库地址>` 即可。拉不到时改为从本机
推送——主机上建一个普通仓库，并允许推送直接更新工作区：

```bash
mkdir -p /opt/daxiao-calls && cd /opt/daxiao-calls
git init -b <分支> .
git config receive.denyCurrentBranch updateInstead
```

`updateInstead`：推送到达时工作区随之更新；工作区不干净则推送被拒，而不是被覆盖。

本机加一个远端并推送（主机地址只进本机的 git 配置）：

```bash
git remote add prod ssh://<登录用户>@<主机地址>:<端口>/opt/daxiao-calls
git push prod <分支>
```

### 2. 写入运行配置

```bash
cd /opt/daxiao-calls
cp .env.example .env && chmod 600 .env
```

按实际情况填写，其余保持默认：

| 变量 | 说明 |
|---|---|
| `DJANGO_SECRET_KEY` | 现生成一个：`python3 -c 'import secrets; print(secrets.token_urlsafe(48))'` |
| `DJANGO_ALLOWED_HOSTS` | 站点域名；**保留 `127.0.0.1`**——容器内健康检查的 Host 是它，漏掉会让容器被判不健康 |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | 站点的 HTTPS 地址（形如 `https://<域名>`，不带结尾斜杠） |
| `BEHIND_REVERSE_PROXY` | 位于反向代理之后时为 `1` |
| `DATABASE_URL`（或分项变量）、`REDIS_*` | 依赖的连接信息 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | 模型凭据；没有就留空 |
| `APP_PORT` | 应用端口被占时填一个空闲端口 |
| `WORKER_CONCURRENCY` | 默认 1；与其它服务同主机时不要调高 |
| `APP_MEM_LIMIT` / `WORKER_MEM_LIMIT` | 与其它服务同主机时建议设置。实测应用约 360MiB、worker 约 400MiB，上限取两倍左右（如 `640m` / `1g`） |
| `SITE_URL` | 站点的 HTTPS 地址；反向代理配好之前留空，或发布时加 `--internal` |

手改容易出错的地方：`.env` 里不要出现 `DJANGO_SETTINGS_MODULE` 或 `DJANGO_ENV=dev`——
镜像里已经把生产配置钉死，`.env` 的值会覆盖它。

### 3. 安装推送钩子

```bash
ln -sfn ../../ops/hooks/post-receive .git/hooks/post-receive
```

推送到达后自动运行：只有采集文件变化时重新入库，含代码变更时提示发布。钩子是一个
软链，指向仓库里的文件——要临时换掉它时先 `rm` 这个软链再写新文件，直接 `cat >`
会顺着软链覆盖仓库里受版本管理的那一份。

## 首次发布

```bash
./deploy.sh --internal
```

一条命令依次完成：构建镜像（纯 Python，不需要 Node）→ 迁移 → 启动应用与 worker →
核对。首次构建要装全部依赖，视网络需要几分钟。`--internal` 表示反向代理还没配好，
只核对内部两项（健康检查、worker 就绪）；核对不通过时命令以非零退出并指明失败项。

**基础镜像拉不动时**：有的主机取得到镜像清单，却下不动镜像层（构建日志里每一层的
进度一直是 `0B`）。先经一个可达的镜像站把基础镜像拉到主机，再打回 Dockerfile 里
写的名字，构建会直接用本地已有的那一份：

```bash
docker pull <镜像站>/astral-sh/uv:python3.12-bookworm-slim
docker tag  <镜像站>/astral-sh/uv:python3.12-bookworm-slim ghcr.io/astral-sh/uv:python3.12-bookworm-slim
docker rmi  <镜像站>/astral-sh/uv:python3.12-bookworm-slim
```

从主机之外确认。应用只接受回环地址上的连接，经 SSH 隧道访问它映射到主机的端口：

```bash
ssh -N -L 18461:127.0.0.1:<APP_PORT> <主机> &
curl -s http://127.0.0.1:18461/healthz/      # {"status": "ok"}
```

**位于反向代理之后时，其余路径对这种明文直连一律回答 301**——应用只对带着
`X-Forwarded-Proto` 的请求认定 HTTPS，这是设计如此。要预览页面，带上代理会加的两
个头：

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  -H 'X-Forwarded-Proto: https' -H 'Host: <域名>' http://127.0.0.1:18461/
```

随后。三条命令都放在一次性容器里执行，**不要**用 `docker compose exec` 进应用容器：
应用容器带内存上限，进去执行的命令与 web 进程共用这一份内存，实测会把 web 进程挤到
被系统杀掉（见「已知局限」）。

```bash
# 环境自检：除模型凭据与归属地库两项外应全部通过（归属地库见「匿名提问」）
docker compose run --rm --no-deps app /app/backend/.venv/bin/python manage.py doctor

# 数据引导：行情与语料入库不需要模型凭据，幂等可重跑
docker compose run --rm --no-deps app /app/backend/.venv/bin/python manage.py ingest

# 管理员账号（交互式输入，口令不进命令历史）
docker compose run --rm --no-deps app /app/backend/.venv/bin/python manage.py createsuperuser
```

主机可用内存不足 1G 时，一次性容器也会让主机吃紧：入库这类命令改在开发机上执行
同一条 `manage.py`，数据库是同一个。

观点数据（`manage.py update`）需要模型凭据，并且受金标标注门槛约束，见「内容状态」。

**问答链路（worker）**：提问是经队列交给 worker 执行的，要单独确认 worker 真的在
消费。`seed_demo` 是在调用进程里同步跑图的，**不经过队列**，不能用来验证这一点。
用维护者账号登录后在页面上提交一次提问即可——未登录访客在没有模型凭据时看到的是
「问答暂未开放」，提交不了；登录地址 `/login/` 不在导航里，直接访问。没有模型
凭据时，运行应由 worker 消费并以
「LLM 未配置，缺少 LLM_API_KEY」收尾，worker 的日志里有处理记录：

```bash
docker compose logs worker | tail -n 30
# 共享实例上每个节点消费哪些队列：daxiao_calls 应当只由本主机的 worker 消费
docker compose exec -T worker /app/backend/.venv/bin/celery -A config inspect active_queues --timeout 15
```

运行与事件日志是追加式的，写进去就不能删——自检用的运行请走演示来源
（`manage.py seed_demo`），它不会进入任何人的提问历史。

## 反向代理配置

应用只监听主机回环地址上的 `<APP_PORT>`，由反向代理终止 TLS 并转发。

本站现成的完整配置在 `ops/nginx/<站点域名>.conf`：以主机上面板生成的站点配置为底，
只改了请求处理部分，交付前用主机上的 Nginx 做过语法检查——按本节末尾的步骤整份
粘贴即可。下面五点是这份配置必须满足的约束，换了域名或面板、需要重新生成时照此
核对，缺一个都会出问题：

1. **转发 `X-Forwarded-Proto`**。缺了它，应用不知道自己在 TLS 后面——要么无限跳转，
   要么生成 http 链接。不少面板的默认反代模板不带这一行。
2. **转发 WebSocket 升级头**。运行页的实时推送走 `/ws/`，没有升级头就连不上。
3. **去掉静态站点专用的规则**。按扩展名拦截 `.js` / `.css` 的缓存规则会把请求截在
   代理这一层，到不了应用（静态资源由应用自己带哈希文件名与长缓存提供）。
4. **应用端口不要对外暴露**。只转发，不要在代理上再监听一个对外的应用端口。
5. **关掉代理缓存**。面板的全局配置常开着共享缓存，登录后的页面与运行页不能进
   缓存。

`location` 部分（`<APP_PORT>` 换成 `.env` 里的值）：

```nginx
location ^~ /ws/ {
    proxy_pass http://127.0.0.1:<APP_PORT>;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_cache off;
    # 模型调用期间可能几十秒没有事件，默认的 60 秒会掐断连接
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
}

location / {
    proxy_pass http://127.0.0.1:<APP_PORT>;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_cache off;
    proxy_connect_timeout 60s;
    proxy_send_timeout 60s;
    proxy_read_timeout 60s;
    proxy_buffering on;
}
```

`$connection_upgrade` 是 Nginx 的惯用映射，多数面板已在 http 层定义；没有的话在
http 层加一次（重复定义会让 Nginx 起不来）：

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}
```

**【维护者】在面板里生效**：打开站点的「配置文件」，整份粘贴替换后保存（面板会先做
语法检查再重载）。改动面板生成的文件时把握两条——保留它的证书与强制跳转区块
（证书续期与开关都靠它们），只替换请求处理部分。

配置生效后，把 `.env` 里的 `SITE_URL` 填上，重跑核对：

```bash
ops/verify.sh
```

对外核对各项：经站点地址访问健康检查、`/videos/` 与 `/search/` 可达（语料为空时是
说明页，同样是 200）、明文跳转到 HTTPS、HSTS 头、WebSocket 握手
到达应用。最后一项的判据是未登录的握手拿到应用的 **403**——入口还指着静态站点时
是 404，入口自己出错是 5xx，都不算。登录态下的实时推送只能人工核对：登录后打开
一次运行页，阶段变化无需刷新即可看到。

## 日常发布

```bash
git push prod <分支>
ssh <主机> 'cd /opt/daxiao-calls && ./deploy.sh'
```

`deploy.sh` 依次：构建并打时间戳标签 → 迁移 → 启动当前生效的全部服务 → 核对 →
（核对通过后）清理超出留存上限的历史镜像（保留最近 5 个；镜像约 1.35GB，各版本
共享依赖层，每多一版只多百余 MB）。

- **核对不通过**：命令以非零退出并指出失败项。排查后可直接重跑 `ops/verify.sh`，
  不必重新构建。
- **主机上的本地覆盖**：`.env` 里设 `COMPOSE_FILE=compose.prod.yaml:compose.host.yaml`，
  覆盖文件留在主机上，不入库。

## 日常推送

```bash
git push prod <分支>
```

推送钩子按变化分三种情况：

| 本次推送包含 | 主机的动作 |
|---|---|
| 只有 `data/` 下的采集文件，且应用在运行 | 在运行中的容器里执行 `manage.py ingest`（幂等、免凭据），不重建镜像 |
| `data/` 之外的任何文件 | 输出「需要发布」，不自动发布——一次 push 不该让未经核对的提交直接对外服务 |
| 应用尚未运行 | 提示发布后再入库，并给出命令 |

观点抽取（`manage.py update`）需要模型凭据并受金标门槛约束，不在主机上跑：本机
`./update.sh` 写进数据库的结果，主机直接读得到。**这要求服务器与本机连同一个
数据库**；两者分开时，推送钩子需要扩展为同时跑观点抽取。

## 回滚

```bash
docker images daxiao-calls                        # 找到上一版的时间戳标签
docker tag daxiao-calls:<时间戳> daxiao-calls:current
./deploy.sh --no-build
```

`--no-build` 跳过构建，用指回的镜像重启并核对，数据不变。

**边界**：数据库迁移不回退。待回滚的版本若包含新的迁移，只换回旧镜像会让旧代码跑
在新表结构上——此时应当前滚修复，或从备份恢复（本手册的部署不含备份步骤，见
「已知局限」）。

## 内容状态

部署完成不等于内容就绪。站点各功能取决于模型凭据与金标标注：

| 功能 | 无模型凭据 | 有凭据、金标未标注 | 有凭据、金标已标注 |
|---|---|---|---|
| 首页行情曲线、年度页框架 | 可用 | 可用 | 可用 |
| 观点、年度战报、观点卡 | 空态「观点数据生成中」 | 空态 | 可用 |
| 提问（登录用户，溯源与分身） | 由 worker 消费，在首个模型调用处以明确错误收尾 | 可用 | 可用 |
| 匿名提问（未登录访客） | 入口显示「问答暂未开放」，不接受提交 | 可用，每天共 10 次 | 可用，每天共 10 次 |
| 管理后台 | 可用 | 可用 | 可用 |

上线时对照这张表如实告知，不把「已部署」说成「已可用」。

## 匿名提问

未登录访客共用全站的每日提问额度，配在 `backend/config/settings/base.py` 的
`ANONYMOUS_ASK["daily_quota"]`（默认 10）。它是代码里的常量：调整即一次发布。

- **怎么计数**：按站点时区的自然日计，先到先得；额度由当日的运行记录推导，不另设
  计数器——在产生任何模型用量之前就失败的提问自动退回名额。
- **开关**：把总量改成 0 并发布即关闭匿名提问。页面与当日用完同形（提示明天 0 点
  重置），已有的问答照常可看。
- **何时自动开放**：没有模型凭据时提问页显示「问答暂未开放」，不接受提交；凭据
  配好并发布后自动开放。
- **公开范围**：匿名提问的问题、答案与执行过程对所有人公开，提问页下方列出最近
  的匿名提问。
- **来源记录**：每次匿名提问记录 IP、归属地、User-Agent 与时间，长期保留，只在
  管理后台可见（「匿名提问来源记录」）。归属地用离线库在进程内解析，不联网查询
  （数据文件不入库，见下一条）；访客地址取反向代理传入的 `X-Real-IP`，所以入口必须
  按「反向代理配置」把真实对端地址放进这个头，否则记录到的是代理的地址。
- **归属地数据文件**：读取器是普通依赖（`py-ip2region`），数据文件
  `ip2region_v4.xdb`（IPv4 离线库，约 11 MB）不入库。来源：上游仓库
  `github.com/lionsoul2014/ip2region` 的 `data/ip2region_v4.xdb`，提交
  `cbedc5162f6f6731ce94ce9b11af3205f5ccbe0d`；sha256 为
  `b2a4513fb7f0a2fb4c7e17f47cb6628f5c7bf9a701678ebd49d09636ec861996`。
  - **怎么取**：`backend/tools/fetch_ip2region.py` 按提交号下载并核对 sha256，
    不符或下不动就报错，不留半截文件。来源按顺序试 GitHub 官方与两个中转，全部核对
    同一个校验值；某个来源起头太慢就换下一个。都下不动时设 `IP2REGION_DOWNLOAD_URL`
    指向别的地址，校验值不变。
  - **线上**：镜像构建时自动执行这一步，镜像自带数据文件，主机上不用另外放。
    构建上下文里已经有校验过的文件（本机构建）就直接用、不联网；没有才下载——
    云端主机实测约 2.5 分钟，之后这一层走缓存，源码改动不会重新下载。更新数据：
    改脚本里的提交号与 sha256，重新发布。
  - **本机**：执行 `python backend/tools/fetch_ip2region.py`，放在
    `backend/.tools/`（已被 gitignore，但会进构建上下文）；位置可用 `.env` 的
    `IP2REGION_XDB` 改。没有它时真实解析的几条用例会明确跳过。
  - 文件缺失时归属地一律记「未知」，不影响提问；`manage.py doctor` 的「归属地库」
    一项给出警告。
- **登录入口**：外壳不向访客提供登录入口；维护者账号直接访问 `/login/` 登录。
  登录用户的提问不受匿名额度约束。
- **回滚**：回到匿名提问上线之前的版本时，匿名提问的运行页对访客不可达（旧代码只
  放行公开示例），数据保留，重新发布即恢复。迁移只放宽了一列、新增一张表，表结构
  不需要回退。

## 已知局限

- **没有备份与恢复步骤**。数据库在外部实例上，备份由该实例负责；本手册的部署不
  含这部分。可重建的数据都在仓库与凭据手里，账号、运行记录、反馈与评测评分不可
  重建。
- **与本机开发共用依赖时的相互影响**。若服务器与本机连同一套数据库与 Redis
  （同一个库、同一个队列、同一个缓存前缀）：本机调试线上数据会直接影响线上；本机
  的 worker 开着时会与线上 worker 抢同一个队列；两个代码版本同时在线时，缓存里的
  东西是共享的。
- **自检与演示的运行删不掉**。事件日志是追加式的，数据库层拒绝删除；这类运行走
  演示或评测来源，不进入任何人的提问历史。
- **连接跨越公网**。数据库与 Redis 若不在同一内网，连接走公网，是否加密取决于
  对端是否要求 TLS。
- **管理后台在公网可达**。靠 HTTPS 与强口令防护，没有按来源限制。
- **日志只留在主机上**。容器日志有大小与数量上限，超期即丢，没有集中采集。
- **外部可用性没有探测**。`ops/verify.sh` 是人工触发的核对，不是常驻监控。
  2026-12-16 至 12-19 外部数据库不可用近三天，没有任何告警，是续做时例行探活
  才发现的。
- **应用容器里不能直接跑管理命令**。容器带内存上限，`docker compose exec` 进去
  执行的命令与 web 进程共用这一份内存。实测 web 进程约占 365M、入库命令约占
  340M，在 640M 的上限下内核会杀掉其中一个——2026-12-19 两次把 web 进程杀掉
  （容器自动重启，中断几秒），入库命令自身也以 137 退出。要执行管理命令时用
  一次性容器（`docker compose run --rm --no-deps`）或在开发机上执行。推送钩子的
  自动入库目前仍是 `exec` 方式，在设了内存上限的主机上会失败并殃及 web 进程。

## 切换前核对

新站点与既有静态站并行运行，逐项核对后再交给切换闸门：

1. `ops/verify.sh` 对外各项通过（HTTPS、明文跳转、HSTS、WebSocket 握手）。
2. 登录后打开一次运行页，实时推送可见；禁用脚本时页面呈现完整的最终过程。
3. 首页、年度战报索引、观点卡的路径可访问（无数据时是空态页，不是错误页）。
   发布带语料层页面的版本后，再人工打开 `/videos/`、`/terms/` 与
   `/search/?q=<他常说的词>`：列表有内容、词条有视频数、结果片段链到转录的具体一行。
4. 应用端口从主机之外不可达。
5. `daxiao_calls` 队列只由本主机的 worker 消费，一次提问由它跑至终态。
6. 一次「仅采集文件」的推送走通，站点数据随之更新。
7. 一次回滚演练走通（不含迁移的版本）。
8. 「内容状态」与实际一致，已知局限已告知。

停用旧站、把 `main` 推进到当前分支，是对外且不易撤回的动作：仍归
`unify-django-app` task 8.6，需维护者确认后执行。
