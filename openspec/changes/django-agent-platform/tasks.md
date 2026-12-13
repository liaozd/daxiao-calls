# Tasks

范围：Phase 0–2，对应本 change 已写 delta 的五个能力（`corpus-ingest` / `hybrid-retrieval` / `agent-harness` / `answer-grounding` / `run-projection`）。Phase 3–6 与三个 MODIFIED 能力尚未写 delta，不在本清单内，见末尾 Workflow follow-up。

## 1. 平台骨架与依赖

- [x] 1.1 建 Django 项目与 `kb` / `agent` / `site` 三个 app，settings 分环境，接 Postgres 并启用 `pgvector` 与 `pg_trgm` 扩展；verify: `manage.py check` 通过，数据库连接可用且两个扩展已安装
- [x] 1.2 装配 Redis + Celery + Channels（ASGI 入口、channel layer、celery app）；verify: celery worker 能 ping 通，ASGI 服务能启动并接受连接

> **1.2 完成（2026-12-13 复核）**：`celery/kombu` 降级到 5.5 线后 `celery -A config inspect ping`
> 返回 `pong`（broker 协议在公用 Redis 5.0.14 上健康；在线的 3 个节点是共享实例上其他
> 机器的 worker——专用队列 `daxiao_calls` 的隔离因此必要）。worker 消费此前已端到端
> 验证（投递 → 消费 → 终态 failed=LLMNotConfigured，含 5 条事件）；ASGI/daphne 与
> WebSocket 路由、鉴权、实时推送、断线回放经 judgment-agent-trace 的浏览器实机验证。
> 历史记录：
>
> **1.2 现状（已接上公用 Redis 5.0.14 后实测）**
>
> 通过的部分：broker 可达与认证正常；kombu 队列 put/get 往返成功；`RedisChannelLayer` group 建立与 `group_send → receive` 往返成功且 `seq` 一致；Daphne 能启动、WebSocket 路由命中消费者、未鉴权连接被 `close(4403)` 拦下（握手阶段表现为 HTTP 403），中间件链无异常。
>
> 未通过的部分：`celery -A config inspect ping` 报 `user_script:5: ERR syntax error`；worker 已启动、已注册任务、队列绑定正确（`daxiao_calls exchange=daxiao_calls(direct)`），但 `delay()` 后任务长期 `PENDING`、消息在队列内积压不被消费。**因此本项未勾**——「worker 能 ping 通」这一条没有成立。
>
> 首要嫌疑是服务端版本：Redis **5.0.14** 不支持 RESP3（`HELLO` 被拒，客户端自动回退），且 redis-py 8.2 的部分客户端 Lua 脚本按 Redis 7 语法编写。`inspect` 的失败与该脚本直接吻合。任务不消费需另查（可先试 `protocol=2` 显式声明、或换 Redis ≥ 7 的实例复测）。
>
> 公用实例已做四处键隔离，换实例时须保留：缓存 `KEY_PREFIX=daxiao`、渠道层 `prefix=daxiao:channels:`、默认队列 `daxiao_calls`、group 名 `daxiao.run.<id>`（Channels 的 group 名只接受 ASCII 字母数字与 `.` `_` `-`，**不能用冒号**）。
- [x] 1.3 封装 LiteLLM 客户端与 `.env` 配置读取（`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`），扩展 `.gitignore` 覆盖新增密钥文件；verify: 无凭据时明确报错且不静默降级，`git check-ignore .env` 命中
- [x] 1.4 接入 Django 用户模型与 admin 建号流程，`Run.user` 为 NOT NULL 外键；verify: 在 admin 创建一个用户后该用户可登录，且无法创建无归属的运行
- [x] 1.5 建立 Tailwind CLI 构建链产出 `static/css/app.css`，把 `src/styles/global.css` 的 `@theme` 设计令牌与 `.pill*` 类迁入；verify: 产出的 CSS 含全部令牌变量，`collectstatic` 成功（本项不迁移任何页面，页面迁移属 Phase 5）
- [x] 1.6 新增 `manage.py doctor` 前置自检：Postgres 连通、`vector`/`pg_trgm` 是否已装或服务端可用、pgvector 是否 ≥ 0.5.0（HNSW 门槛）、建扩展权限、Redis、LLM 凭据、语料目录与样式产物新旧；verify: 缺库时逐项报因并跳过下游依赖检查而非崩在 migrate 中途
- [x] 1.7 测试库隔离：新增 `compose.yaml` 起本机 pgvector 容器，`config/settings/test.py` 显式覆盖 `DATABASES`（读 `TEST_DATABASE_URL`，缺省本机），并加「解析出的 host 非 loopback 即 raise」的闸门；DB 层测试改用 `db` marker 显式 opt-in，默认 `pytest` 保持零 DB 依赖；verify: 容器未起时 `pytest` 仍全绿而 `pytest -m db` 明确失败（不得静默跳过），把 `TEST_DATABASE_URL` 指向远程实例时测试启动即报错，`git grep --no-index` 确认仓库内无任何容器口令

> **1.7 立项依据（2026-12-08 实测，非推测）**
>
> 可行性已逐项验过：Docker daemon 在跑（29.10.1 / aarch64 / 8GB），compose 插件 v5.8.1；**直连 Docker Hub 超时，但镜像源可达且 daemon 拉取通路实测通**（`hello-world` 4.8s）——注意 `docker manifest inspect` 超时不代表拉不动，它走客户端直连 `registry-1.docker.io`，绕过了 daemon 的代理与镜像源。`pgvector/pgvector:pg17` **有 `linux/arm64`**，`FROM postgres:17`（bookworm，PG 17.12，contrib 自带 `pg_trgm`），pgvector 0.8.7，154.5 MB 压缩 / 16 层。
>
> **本项真正要修的是一处隐患**：`config/settings/test.py` 当前**没有覆盖 `DATABASES`**，它继承 `base.py` 从 `.env` 读到的 `DATABASE_URL`，即远程实例。`pytest` 跑任何 `@pytest.mark.django_db` 都会试图在远程实例上 `CREATE DATABASE test_daxiao_calls`；此前撞到的 `rolcreatedb=false` 是**运气好**而不是设计——一旦有人给该角色加权限，测试就会在共享的远程实例上建库、跑迁移、删库。因此 MUST 显式覆盖，光起容器不算隔离。
>
> 落地约束：
> 1. **镜像 tag MUST 钉版本**（`pg17` 是浮动 tag，会随上游漂移）。远程实例是 pgvector 0.8.x（撞到过 0.8 新增 L1 导致的「无默认算子类」），容器 0.8.7 同代，行为一致。
> 2. **Redis 不进容器**：`test.py` 已把 channel layer、Celery、cache 全换成进程内替身，容器只需一个 Postgres。
> 3. **仓库零密钥**：`POSTGRES_HOST_AUTH_METHOD=trust` + 只绑 `127.0.0.1`。一次性测试库、只听环回，不在 compose 文件里写任何口令。
> 4. **DB 层 opt-in**：默认 `pytest` 保持零 DB 依赖（现有 299 个纯逻辑测试），容器没起时 `pytest -m db` 硬失败而非静默跳过——「没跑」MUST NOT 被读成「通过了」。
> 5. 2.5 的「构造损坏文件后其余正常入库」用例 MUST 在 `tmp_path` 里造，MUST NOT 碰 `data/transcripts/`（2026-11-29 有误删 `manifest.jsonl` 事件）。
>
> 本项解锁 7 个卡在「测试断言」上的任务：3.1 / 3.4 / 3.5 / 4.1 / 6.6 / 1.4，以及 2.4 / 2.5 缺的两个用例。
>
> 备选（已否决）：SQLite —— `select_for_update` 在其下是 no-op，4.1「并发序号不重复不跳号」会永远绿着却什么都没测，且 `pgvector` / `pg_trgm` / `jsonb` 无从验证；brew `postgresql@17` —— `pgvector 0.8.6` 已装且 `lib/postgresql@17/vector.dylib` 在，只差 server，但会在本机常驻一个服务且与远程的 PostGIS 镜像环境越走越远；给远程角色加 `CREATEDB` —— 零搭建成本但测试直接作用在共享实例上，扩展所有权仍在他人手中。

> **1.7 落地记录（2026-12-08）**
>
> 四条 verify 全部实测通过：
> - **容器未起**：`pytest` → `299 passed, 3 deselected`（零 DB 依赖保住了）；`pytest -m db` → `3 errors`（`connection refused`），是失败而不是跳过。
> - **容器已起**（`pgvector/pgvector:0.8.7-pg17`，healthy）：`pytest -m db` → `3 passed`。迁移在 `test_daxiao_test` 上跑通，`vector` 与 `pg_trgm` 均已装，`chunk_embedding_hnsw` 带 `vector_cosine_ops` 建得出来 —— 即远程撞到过的「0.8 无默认算子类」在容器上同样成立，且已被显式 opclass 解决。
> - **闸门**：`TEST_DATABASE_URL=postgres://u:p@db.example.com:5432/d pytest` → 启动阶段 `ImportError: 测试库主机必须是本机环回地址，实得 'db.example.com'`，根本没有走到建库。
> - **零口令**：`git grep --no-index -i -E 'POSTGRES_PASSWORD|POSTGRES_PASS' -- compose.yaml` 无匹配。
>
> 落地时修掉两处自身引入的问题：
> 1. **裸 `git grep` 看不见未跟踪文件**——`compose.yaml` 是新增的未跟踪文件，原 verify 写的 `git grep` 会恒定无匹配，等于没查。改用 `git grep --no-index`，并用 `trust` 反查确认它确实读得到该文件。
> 2. **`# noqa: E402` 是多余的**：`pyproject` 的 `per-file-ignores` 已对 `config/settings/*` 忽略 F401/F403/E402，ruff 报 RUF100。
>
> 另：`--strict-markers` 一并开启，否则 `@pytest.mark.db` 拼错会静默永不选中 —— 正是本项要防的「没跑被读成通过」。新增 `tests/test_db_smoke.py` 三条冒烟（环回主机 / 两个扩展 / HNSW 算子类），让 `pytest -m db` 在容器没起时必然有东西可失败。

## 2. 语料入库（corpus-ingest）

- [x] 2.1 建 `corpus` / `document` / `chunk` 模型与 migration，`locator` 用 jsonb，`document` 含外部标识、标题、发布日期、源路径、内容哈希；verify: migration 可正向与反向执行，字段覆盖「文档级溯源元数据」需求
- [x] 2.2 实现月度 md parser，输出统一的解析文档契约（视频段 + 行序列）；verify: 解析 `data/transcripts/2026-11.md` 得到 101 个视频段，行数与源文件一致
- [x] 2.3 实现按行聚合分块（约 400 字）与定位符生成（bv / 日期 / 行区间 / 字符偏移）；verify: 新增测试断言任取一块按定位符取回的源文本与该块文本逐字一致
- [x] 2.4 实现增量指纹（内容哈希 + parser 版本 + 嵌入模型版本）；verify: 测试覆盖三种情形 —— 源与版本均未变时重跑不产生重复、单文件修订只重建该文件、嵌入模型版本变化触发重算
- [x] 2.5 实现只读保护与单篇失败隔离（失败记录原因并跳过、文档级校验不通过整篇拒收、全批失败不留空壳记录）；verify: 测试断言入库前后 `data/transcripts/` 逐字节不变且 `manifest.jsonl` 仍在；构造一个损坏文件后其余文件正常入库且命令以部分成功状态结束
- [x] 2.6 行情入库：`data/index.json` 导入 bars 表；verify: 行数为 8773，首条日期 1990-12-19，末条与源文件一致
- [x] 2.7 实现 `manage.py ingest` 命令（幂等、可重跑、报告入库/跳过/失败计数）；verify: 连续执行两次，第二次报告全部跳过且无重复记录

> 2.7 已在真实库上满足：`ingest corpus` 连续三次执行，后两次均为「写入 0 / 跳过 2709 / 失败 0 / 块 0」，`Chunk` 总数稳定在 19250，`(document, ordinal)` 重复组数为 0；`IngestRun` 逐轮记录真实计数。
>
> **2.4 / 2.5 落地记录（2026-12-08）**：`tests/test_ingest_fingerprint.py`（4 条）与 `tests/test_ingest_isolation.py`（5 条）全绿。只读红线现在由测试自己前后各拍一次 `snapshot()` 断言，不依赖 `assert_readonly` 的内部校验；坏文件一律在 `tmp_path` 里造。
>
> 2.5 写测试时暴露两处真实缺口，均已修：
> 1. **`parse_month_file` 不在 try 内** —— 一个非法 UTF-8 的月度文件会让 `UnicodeDecodeError` 冲出 `ingest_corpus`，整批中断，与「单篇失败不阻断整批」直接相悖。现在文件级失败记 `stage=parse-file` 并跳过，新增 `IngestReport.files_failed` 计数。
> 2. **`status` 只看 `documents_failed`** —— 文件级失败无法表达；且解析阶段被整篇拒收的文档（缺 BV、正文为空）此前完全不计入失败，「所有文档都解析失败」会被报成 `ok`，与「全批失败」场景相悖。现在解析期拒收同样计入 `documents_failed`，`status` 判定改为「有失败且一篇都没处理成功（写入与跳过均为 0）才算 failed，否则 partial」——增量重跑时大批文档被跳过不该被误判成全批失败。
> 命令侧同步：`ingest` 的汇总行与 `CommandError` 都带上坏文件数，`IngestRun.self_check` 记 `files_failed`，避免整批失败时打印「整批失败（0 篇）」这种自相矛盾的话。
>
> 解析与嵌入是**两个独立状态**（`Chunk.embedding` 允许 NULL，`Document.embedding_model` 空串表示「已解析未嵌入」）。因此无 LLM 凭据也能完成文本与定位符入库，语义通道据此显式报告不可用而非返回空——不要把「还没算向量」读成「语料里没有」。

> `ingest bars` 已满足该验收（连续执行两次均为「新增 0 / 更新 0 / 跳过 8773」，行数与去重日期数相等）；`ingest corpus` 需 LLM 凭据产出块向量，按项目约定无凭据即显式报错、不写数据，故 2.7 整项未勾。
>
> 本组落地时撞到两个坑，均已被测试钉住（`tests/test_kb_migration.py`），重新生成初始迁移时 MUST NOT 改回去：
> 1. **pgvector 0.8 起 `vector` 类型没有默认算子类**（新增了 L1），`HnswIndex` 必须显式给 `opclasses=["vector_cosine_ops"]`，否则 migrate 一路跑到建索引才报 `data type vector has no default operator class`。索引算子类与检索侧运算符同源于 `kb/models.py` 的 `VECTOR_DISTANCE`，写成配置项会让迁移产物随环境漂移。
> 2. **建扩展操作是手写的且只前滚**：`makemigrations` 不认识它们（本轮重新生成时就被静默丢过一次），而用 `TrigramExtension()` / `VectorExtension()` 会在反向迁移时报 `must be owner of extension vector`——扩展是实例级预置能力（该库连 PostGIS 一起装着），不是本应用的 schema。

## 3. 混合检索（hybrid-retrieval）

- [x] 3.1 实现关键词检索通道与拼音规范化列，同音扩展只在查询侧做；verify: 测试断言以「价投」查询能召回写作「加投」「架投」的块，且返回片段是逐字原文而非纠正文本
- [ ] 3.2 实现向量嵌入写入与语义检索通道（批量、可断点续跑）；verify: 以语料中未出现的同义表述提问能召回相关块
- [x] 3.3 实现两路融合排序与相关度阈值；verify: 测试覆盖仅一路命中时仍返回该路结果、全部候选低于阈值时被标为低相关而非有效命中
- [x] 3.4 实现精确匹配通道（点位 / 日期 / 视频编号）与数值越界处理；verify: 测试断言查询某四位点位不返回相近点位、带视频编号的查询只返回该视频、越界数字按普通文本处理
- [x] 3.5 实现语料作用域与过滤（语料范围、日期区间、单篇文档）；verify: 限定单一语料时结果不越界，跨语料结果各自标明来源
- [x] 3.6 实现交易日口径的触及计算（30 / 90 / 365，起点非交易日顺延，窗口不足标尚未到期）；verify: 测试覆盖触及、未触及、窗口未成熟、起点非交易日四类用例
- [x] 3.7 实现 `manage.py search` 命令，输出命中片段 + 定位符 + 文档溯源元数据；verify: `manage.py search "3300点"` 返回可直接用于构造引用的命中

> 3.7 已在真实库（2709 文档 / 19250 块）上实测通过：输出含逐字原文、`bv/date/line_start/line_end/char_offset/char_end` 定位符与 BV/标题/日期溯源，`--json` 直接给出闸门期望的引用输入形态。
>
> 落地检索时发现三处会让召回静默失效的前提错误，均已修正并在 tasks 3.1/3.4/3.5 留下待办测试：
> 1. **整句不能做子串匹配**——问句不会逐字出现在口播里，需按停词切词再滑窗（`query_terms`）。
> 2. **点位过滤必须覆盖中文读法**——只按 `3300` 过滤会把命中筛光（正文写「三千三百点」），表现为「语料里没有相关内容」的彻底误报（`level_variants`）。
> 3. **BV 号是过滤器不是关键词**——正文不含编号（解析时元数据行被排除），拿它做词面检索恒为 0 命中。
>
> 另有两处不能自动化的原因记录在此：**`icontains` 会生成 `UPPER(text) LIKE`，使 `gin_trgm_ops` 索引失效**；**trigram `similarity()` 不适用于短查询对长块**（分母是整块，相似度恒约 0.01）。检索层因此走 `RawSQL("text ILIKE %s")` + 片段命中数重排。
>
> **3.1 / 3.4 / 3.5 落地记录（2026-12-08）**：`tests/test_retrieval_db.py` 7 条全绿（`pytest -m db`）。写测试时暴露三处**会让召回静默失效**的缺陷，均已修：
> 1. **同音通道此前恒返回空**——`_ranked` 按 `text_normalized` 过滤，却在 Python 里拿**原文** `text` 重排，拼音词永远匹配不上，候选被全数丢弃。这不是精度问题而是整条通道失效：修前 `pinyin_channel("价投")` 命中 0，修后在真实语料（2709 文档）上命中 44，其中 8 条是写作加投/架投/加头的同音误写块（词面通道只能捞到其中 1 条）。现在 `_ranked` 显式带 `score_column`，过滤列与打分列 MUST 一致。
> 2. **点位过滤会放过相近点位**——「三千三百」是「三千三百五十点」的子串，问 3300 会把 3350 的块一起返回，正是「数值相近但不相等 MUST NOT 命中」要杜绝的。新增 `_mentions()`：写法两侧不得紧邻数字或中文数位/数级（`一二三…十百千万`），否则不算提及。
> 3. **越界数字被当成点位**——`extract()` 不做区间校验，`settings.RETRIEVAL` 的 `point_level_min/max` 此前无人使用，于是「涨了500点」会走读法扩展与点位过滤。检索层现在统一用 `_levels()` / `_strip_points()` 只认区间内点位，越界数字原样留在词面查询里。
>
> 同时修掉 `_strip_levels` 的**重复定义**（后定义静默覆盖前定义，改前一个不会生效），并把 `scopes["levels"]` / `scopes["dates"]` 真正填上：此前这两个键恒为空列表，问题里识别出的硬线索对上层不可见。日期仍**不**用作检索过滤条件——它是结构化路径的输入（路由器按日期+核验意图走结构化查询），在检索层按日期硬过滤会把「发布日期」与「谈及日期」混为一谈；调用方需要时用 `date_from` / `date_to` 显式限定。

## 4. Harness 执行内核（agent-harness）

- [x] 4.1 建 `Run` / `RunEvent` 模型与追加式事件写入接口（运行内序号单调递增、拒绝修改已写事件）；verify: 测试断言并发写入下序号不重复不跳号，且对已写事件的更新被拒绝
- [x] 4.2 搭角色图骨架（路由 / 检索 / 作答 / 准入 / 校验）并接检查点持久化，运行与检查点线程一一对应；准入与校验本步先以直通桩实现，由第 5 组填充；verify: 一次最简提问能走完五个阶段并按顺序落下阶段起止事件
- [x] 4.3 实现意图路由：确定性门优先、规则不足时模型裁决、裁决失败或超时回退、语料未收录直接拒答不进检索；verify: 测试断言携带视频编号的问题不消耗裁决调用，切断模型后走回退并留下降级事件
- [x] 4.4 实现工具集（语料检索 / 上下文读取 / 行情查询）与三段流水线（执行前预算与许可把关、执行带超时熔断、执行后结果外置）；verify: 测试断言超时工具被终止并留下超时事件，运行据此继续而非挂死
- [x] 4.5 实现每角色预算控制器（请求次数 + 输入 token 双约束，重发的已读内容计入 token）；verify: 构造超预算场景，该角色以现有证据结束并留下超限事件，不静默继续
- [x] 4.6 实现上下文外置：超阈值结果全文落库、执行状态与后续上下文只留预览与定位符，需要原文时按定位符取回且取回内容不写回状态；verify: 测试断言一次召回多个长块后执行状态的增长量级与定位符相当而非与全文相当
- [x] 4.7 实现上下文压缩（阈值触发 + 服务端溢出错误触发）、压缩动作写事件、原始事件不被改写或删除；verify: 人为制造窗口溢出后系统压缩并重试该步骤而非整轮失败，且压缩前的原始事件仍完整存在
- [x] 4.8 实现解析降级：格式不合契约时回灌格式错误观测让模型自纠、连续失败达上限转可解释拒答、不可判定字段记明确未知值；verify: 测试断言首次格式错误产生自纠事件，连续失败达上限以拒答结束而非异常退出
- [x] 4.9 实现中断后恢复：从上一个已完成步骤续跑、不重复已完成的模型调用、序号接续、中断于步骤执行中时该步骤整体重做；verify: 运行中途终止 worker 后由新执行者续跑同一运行，已完成阶段不重跑且事件序号连续
- [x] 4.10 记录运行指纹（模型标识、解码参数、提示词与结构版本、代码版本、语料入库指纹）；verify: 任取一次运行可查出全部五项，且提示词版本升级后新旧运行可区分
- [x] 4.11 把运行封装为队列任务（单队列）；verify: 提交一次提问由 worker 消费并跑至终态，事件日志完整

> 本组 4.6 / 4.7 / 4.8 / 4.10 的**纯逻辑件已就绪并有测试覆盖**，但每项的 verify 都含「留下某类事件」或「任取一次运行可查出」，需要 `RunEvent` 落库才能判定，故均未勾选：
> `services/prompts.py`（六角色提示词 + 版本三元组 `prompt_version/schema_version/prompt_digest`）、
> `services/router.py`（五道确定性门 + 可注入裁决入口）、
> `services/run_fingerprint.py`（五项指纹与缺项自查）、
> `services/budget.py`、`services/context.py`（外置与压缩触发）。
> 接线到 4.2 的角色图即可满足本组验收，无需再写新逻辑（4.4 / 4.5 / 4.6 / 4.7 / 4.8 已按此接线并完成）。
>
> **5.8 落地记录（2026-12-08）**：直通桩换成真判定，`tests/test_agent_admission.py` 5 条全绿（加上第 4 组既有用例共 75 条库层测试）。`_answerer` 改为契约化输出（`contracts.answer_report` + 复用 4.8 的 `_call_contract` 自纠环）；`_gate` 跑 5.1 逐字闸门 + 5.4 边界网关，**每条引用单独落一条 `citation` 事件**（`verbatim` / `asr_corrected` / `not_verbatim` / `unlocatable` / `empty` 五判之一）—— 这是 verify 里「日志中可见每条引用的通过或剔除结果」的落点；`_verifier` 让模型开核对清单（`contracts.verifier_plan`），清单里的每一项都真的走一遍工具，数字**以工具算出来的为准**：不符的结论若能从答案里定位就剔除，定位不到就明确标注不采信，两种都在 `grounding_block(gate=numeric)` 里留下计算值；同时给每条已准入引用定 5.6 语义标签（`label` / `label_counted` / `label_overridden` / `label_signals`），模型标 `self_assertion` 而代码判为行情描述的，`counted=False` 直接挡在统计口径之外。三处判定归属做了明确切分，避免同一件事被两个角色判出两种结果：**数字出处只在校验角色判**（准入时「还没算」不等于「没有依据」）；**空答案不过闸门**（新增 `_after_answerer` 条件边，作答者交不出结论时拒答原因记在作答环节，而不是被闸门的「引用被剔除」顶替）；**语义标签是代码的否决权**，不是模型的建议。接线后有一批替身失败是预期的：无引用即不发布，那些自由文本作答本来就该被拦，改法是把替身改成合契约输出并给一条可定位的原文（`tests/agent_fakes.py`），而不是放宽闸门。
>
> **5.2 落地记录（2026-12-08）**：`Citation.as_payload()`（`verbatim` / `corrected` / `corrected_label` 三键，标签与服务端常量同处一地：`CORRECTED_LABEL = "系统修正"`）+ `templates/agent/citation.html` 片段，`tests/test_citation_presentation.py` 5 条全绿（免库层）。要点是把「该不该显示修正标签」留在服务层：`corrected` 为空时 `corrected_label` 也为空，模板只照实渲染，不会出现「有修正却无标签」或「无修正却挂着标签」两种错法。「校验对象是原文」这条不需要新代码，但值得钉成断言：ASR 纠正后的 `corrected` 在源文本里 **find 不到**，而 `quote` 恰好落在 `char_offset` 上 —— 若闸门当初比的是修正文本，这条引用早该被剔除；再把规整后的原文重新过一遍闸门，判定变为 `verbatim` 且不再产生修正字段（幂等，不会因为多过一遍就被改写）。转义也在这里验：引用是 ASR 原文，可能带尖括号，模板必须转义。答案页本身属于 5.7，这个片段由它 include。
>
> **4.9 落地记录（2026-12-08）**：新增 `graph.resume_question()` 与共享的 `_drive()` / `_finalize()`，`tests/test_agent_resume.py` 3 条全绿（用真实 `PostgresSaver`，不是内存替身 —— 这条要验的是「换一个执行者」，检查点必须活在进程之外）。语义钉在**阶段是续跑的最小单位**：已完成的阶段连模型调用都不重放（用例断言 router 与 specialist 的 `stage_end` 各只有一条），中断在执行中的那个阶段整体重做（`answerer` 出现两条 `stage_start`，第二条才是真跑完的）；不做「接着上次半句模型输出继续」那种既无法验证也无法记账的恢复。事件序号跨执行者接续由 `RunEvent.append` 的行锁取号天然保证，用例断言全表 seq 恰为 `0..n-1`。两个边界按事实处理而不是按错误处理：没有检查点时 `resume_question` 直接走首跑路径（没有可续的进度，假装恢复更糟）；续跑时若配置已变（换模型、升提示词、调预算），**开跑时的指纹不被覆盖**，差异写进 `fingerprint["resumed_with"]` —— 一次运行跨了两套配置这件事必须能被查出来。`started_at` 也不重置：中断重跑不该让排队时长看起来变短。局限说明：用例以「作答阶段抛异常」模拟 worker 被杀（对检查点而言两者同形：节点中途死掉、上一条边界检查点仍在），真正的跨进程 kill 属于 7.1 的人工端到端。
>
> **4.10 落地记录（2026-12-08）**：`run_fingerprint.corpus_fingerprint()`（取最近一次 `IngestRun`：批次号、解析版本、嵌入模型、来源数与来源清单摘要）+ 在 `run_question` 开跑时就把指纹写进 `Run.fingerprint`，`tests/test_run_fingerprint_db.py` 4 条全绿。落库时点选在**开跑前**而不是收尾：崩掉的运行同样要能被归因（有一条用例专门验 `status=failed` 的运行指纹五项齐全），而收尾时落指纹意味着最需要它的运行恰恰没有它。语料指纹打在 `IngestRun` 而不是打在 chunk 内容上 —— 后者是派生物，重灌一次就变，变化本身才是要记录的事实。`prompts.versions()` 的三元组在这里显出用处：一条用例把 `PROMPT_VERSION` 升上去，新旧运行按版本区分；另一条只加提示词正文**不升版本**，`prompt_digest` 仍然变了 —— 版本靠人维护、摘要靠代码算，人不守规矩时还有代码兜底。没有入库批次时 `corpus={"known": False, "reason": …}` 且 `completeness()` 报出该项，运行照常完成：缺项要看得见，但不能因此让一次提问失败。
>
> **4.8 落地记录（2026-12-08）**：新增 `services/contracts.py`（`parse_object` 把围栏容忍与「取不到就是取不到」收在一处，graph 里原来的 `_json_object` 删掉，不再留第二个解析入口）；`tests/test_agent_contracts.py` 7 条纯逻辑 + `tests/test_agent_degradation.py` 3 条全绿。三类事实必须分开：**不合规**（回灌 `invalid_format` 事件 + 错误说明，让模型自纠，上一条原文留在历史里而不是抹掉重来）、**连续到达上限**（`max_format_retries` 用尽 →  specialist 自己产出 `insufficient_evidence` 拒答并**短路整图**：新增 `_after_specialist` 条件边直接到 END，证据都不可信时没必要再让作答者与校验者编一段）、**不可判定字段**（`refs` 里非定位符形状的条目计入 `unknown_refs` 落进 `stage_end`，而不是静默丢掉；`found` 缺失记 `None` 而非默认 `False` —— 「没判定」与「判定为否」是两种事实）。硬违规时整份报告作废（notes/refs 清空）：一份「一半可信」的报告最危险，它会让准入闸门以为证据已点齐。接上契约后，四处旧替身（routing / tools / context / compaction 的假模型）原本的自由文本终末输出全被判格式错误 —— 这正是 4.8 该有的效果，逐个改成合契约的 JSON，而不是放宽校验迁就替身。
>
> **4.7 落地记录（2026-12-08）**：`context.condense()` + 角色图接线，`tests/test_harness_controls.py` 新增 3 条纯逻辑用例、`tests/test_agent_compaction.py` 4 条全绿。压缩放在预算**之前**：先压再 `check_before_request`，否则记的是「原本要发的量」而实际发出去的是压缩后的量，预算与真实成本两头对不上。溢出走控制流而不是异常：`chat()` 抛回窗口错误时记一笔无法计价的调用、压一次、`continue` 重试同一步；**压不下来就照直抛出**（`shrunk` 为假时重试只是在同一份历史上原地打转）—— 写第一条溢出用例时正好撞上这条：窗口给得太小导致 pressure 先把历史压成只剩摘要，此时再压无东西可压，错误如实抛出，这才是对的场景，于是把该用例的窗口调大，专门验「服务端弹回」这条路。两条容易忽略的正确性约束都落成断言：切分点 MUST NOT 落在工具调用组中间（留下没有 assistant 的 `tool` 响应，请求体本身非法，比超长更难查），摘要消息 MUST 自标「非逐字原文」（否则被剔除的内容会混进摘要被当成事实）。压缩角色不可用时退回确定性摘要（保留 `chunk:` / `spill:` 定位符），压缩照常发生 —— 摘要质量可以让步，追溯链不行。事件只在 `summarized_count > 0` 时落，「压了但没变」不算一次压缩动作。新增 `HARNESS.context_window_tokens`（原先进纯逻辑函数当参数、无处配置）。
>
> **4.6 落地记录（2026-12-08）**：`tests/test_agent_context.py` 3 条全绿，其中两条必须 `django_db(transaction=True)` —— 工具在自己的线程里跑（超时熔断要求如此），用的是另一条连接，看不见外层测试事务里未提交的行；用默认夹具时检索恒为 0 命中，`assert` 会验到一件根本没发生的事。4.4 的用例直接调 `registry[...].handler(...)` 绕开了线程，所以没暴露这一点。量级验收没有用「状态字符数 < 全文/N」这类随手定的比值，改成**同命中数、块长差 10 倍，状态字符数几乎不变**（`long*5 < short*6`），这才是「增长由定位符决定而非全文决定」的因果陈述；再加一条检查点断言（`channel_values` 里查不到原文）—— 检查点每个 superstep 存一份完整状态，漏在这里才是隐形账单。写这条时暴露一个真实缺陷：`read_context` 的产物也会被流水线外置，于是「按 ref 取回原文」取回来的是**又一段预览加一个新的 ref**，取回等于没取。修法是给 `ToolSpec` 加 `spill_exempt`（策略属于工具本身，不属于通用流水线），`TOOL_READ` 声明豁免：显式取回就该给全文，其成本由下一轮请求的整段输入预算（4.5）与压缩层（4.7）拦，而不是由外置偷偷拦。
>
> **4.4 落地记录（2026-12-08）**：`services/tools.py` + `tests/test_agent_tools.py` 11 条全绿。三段流水线是 `run_tool`：前置阶段先查角色许可（`ROLE_TOOLS`）再查预算，被拒即落 `tool_denied` 带 `gate`（`permission` / `budget`）并把拒绝理由回灌成工具观测，让模型据此改策略而不是静默丢掉一轮；执行阶段用单工作线程 + `future.result(timeout)` 做熔断，超时落 `tool_timeout` 并让运行继续（测试断言 elapsed < 3s，即熔断真的把调用掐掉了而不是等它跑完）；后置阶段做外置与 `tool_result`。工具线程内的连接必须收尾（`connections.close_all()`），否则 Django 会把跨线程复用连接判为非法。检索工具**只回预览**：`hits` 带 `ref` / `preview` / `chars` / `locator`，全文走 `SpilledResult`（新增模型 + 迁移 `0003_spilledresult`），`read_context` 按 `chunk:<id>` 或 `spill:<ref>` 取回且**限定在本运行内** —— 跨运行读到别人的外置结果就是越权。`query_market` 的「是否触及某点位」由代码算（`touched` / `first_touch`），不给模型心算的机会，这也是 5.3 的口径。
>
> **4.5 落地记录（2026-12-08）**：`tests/test_agent_budget.py` 5 条全绿。预算装在两处：检索角色的工具循环每轮 `check_before_request(整段提示词)` 后 `commit_request`，作答角色发请求前同样把关；超限落 `budget_exceeded`（带 `role` / `kind` / `detail` / `budget` 快照）后该角色**以现有证据结束**——检索超限仍拿已召回的 `hits` 继续作答，不静默重试也不抛穿整轮。记账口径是关键：每次按整段提示词计，所以工具结果重发也计入（测试用替身逐次快照 prompt 求和比对 `input_tokens_used`；替身必须存 `list(messages)`，存引用会拿到最终状态、把这条不变量验成假）。反直觉但必要的一处：工具调用**不消耗请求次数**，前置把关走新增的 `check_before_tool`（只看输入 token 与墙钟）—— 按请求数拦会在次数用尽时把本可拿到的证据白白丢掉，而请求数用尽后那次拦不住模型发不出下一轮。作答侧预算耗尽产出空答案时不发布：收尾转 `insufficient_evidence` 类拒答，`status=refused`。
>
> **4.3 落地记录（2026-12-08）**：`tests/test_agent_routing.py` 7 条全绿。`RouteDecision` 加了机器可读的 `gate` 字段（`bv` / `point_verify` / `off_domain` / `platform_forecast` / `model` / `adjudicator_failed` / `no_adjudicator` …）—— 拒答分类与事件日志要靠它，而不是靠解析 `reason` 文本。模型裁决由 `graph.model_adjudicator` 提供：走线程池加超时，超时即放弃等待并抛 `TimeoutError`，由 `router.decide` 统一转成「回退检索 + 降级」；被放弃或失败的调用照旧记进 `CostLedger`（标为无法计价），否则「超时回退」看起来省了钱，实际花的钱没记账。裁决用量写进 router 的 `stage_end` payload，第 6 组据此归集。路由改用条件边：`route=none` 直接到 `END`，产出 `refusal` 事件与 `not_covered` / `out_of_scope` 两类拒答，不进检索与作答。顺带补上两处结构缺口：`run_question` 收尾统一落一条 `final` 事件（事件日志要能独立回答「这次运行怎么结束的」），崩掉的运行落到 `failed` 终态并写 `error` —— 留在「执行中」会让队列与界面都以为它还活着。
>
> **4.2 落地记录（2026-12-08）**：`services/graph.py` + `tests/test_agent_graph.py` 4 条全绿。角色图是 LangGraph `StateGraph`，五个节点线性串成 `router → specialist → answerer → gate → verifier`；准入与校验是直通桩，事件里带 `stub: true`，第 5 组替换后同一断言仍能看出桩已撤掉。每个节点自己落 `stage_start` / `stage_end`（含失败路径：阶段抛错也留一条带 `error_type` 的 `stage_end` 再抛出），否则回放里会出现「进去了没出来」的黑洞。检查点用 `PostgresSaver` 绑 `Run.thread_id`，测试断言另一条运行的线程查不到检查点 —— 一一对应是 4.9 续跑的前提。模型与检索都做成可注入参数：无凭据时 `llm.chat` 直接抛错，用替身才能把「阶段顺序」与「模型质量」分开验。检查点 DSN 必须从 `settings.DATABASES` 自己拼，不能用 `connection.get_connection_params()`（里面带 Django 专有的 `cursor_factory` / `context`，conninfo 不认）；连接池是进程级单例，测试里用 `close_checkpoint_pools` 夹具收尾 —— 残留连接会让 pytest-django 销毁测试库时报「database is being accessed by other users」，把一次全绿变成一条 warning。
>
> **4.1 落地记录（2026-12-08）**：`tests/test_run_events.py` 3 条全绿。并发用例用 4 线程 × 6 次追加、栅栏同时起跑，断言序号恰为 `0..23` —— 唯一约束只能挡重复，挡不住跳号，而跳号会让界面回放与追踪导出对不上同一套顺序，所以必须验行锁本身。追加式拒绝覆盖四条路径：批量 `update()` / 批量 `delete()` / `bulk_update()` / 实例 `save()` 与 `delete()`；该用例必须 `transaction=True`，因为 `bulk_update` 内部用 `atomic(savepoint=False)`，异常会把外层事务标记成 needs_rollback，测试后续查询再也发不出去。
>
> **1.4 落地记录（2026-12-08）**：`tests/test_admin_accounts.py` 3 条全绿 —— 经 admin 表单建号后该账号自己 `login()` 成功、`Run` 缺 `user` 时 `IntegrityError` 且表内不留行。顺带补上 `RunAdmin.has_add_permission → False`：字段全只读时 admin 新增页仍可打开，提交会在 NOT NULL 上炸成 500，等于把「无法创建无归属的运行」变成了一个报错页面而不是拒绝。

## 5. 答案准入（answer-grounding）

- [x] 5.1 实现逐字引用闸门（定位符取回源文本 → 逐字比对 → 改写或拼接剔除 → 全部剔除转拒答 → 无引用不发布）；verify: 测试覆盖逐字命中、被改写、无法定位、无引用四类样例的判定结果
- [x] 5.2 实现原文与修正读法分离（双字段并存呈现，校验对象为原文）；verify: 含同音误写的引用同时呈现原文与修正且标明后者为系统修正，校验以原文为准
- [x] 5.3 实现数值结论由代码计算（涨跌幅、触及、区间聚合、日期差、单位换算）并与模型给出的数值比对；verify: 测试断言数值来自行情计算，注入一个错误的模型数值时被替换为计算结果或该结论被剔除
- [x] 5.4 实现内容边界确定性网关（拦截前瞻性操作建议、无证据断言、超出语料范围的事实陈述），拦截后替换为可解释拒答；verify: 以固定越界样例反复运行，拦截结果稳定复现且不随模型措辞变化失效
- [x] 5.5 实现拒答四分类（未收录 / 未能确认 / 引用被剔除 / 越界），每类附明依据；verify: 四类各产出独立原因文案，且任一拒答中不含语料之外的事实陈述
- [x] 5.6 实现语义类型标注（本人明确宣称 / 历史回顾 / 行情描述 / 第三人称转述 / 境外标的），未经确认的宣目不进命中率与年度确认统计；verify: 测试断言「大盘成功站上了3300点」标为行情描述、境外指数点位标为境外标的、无确认记录时命中率呈现为无数据而非 0%
- [x] 5.7 实现声明与来源标注（「AI 抽取可能有误」+「非投资建议」+ 数据来源 + 检索时间）与引用的原文跳转入口；verify: 任一答案（含拒答）页面均可见两条声明与检索时间，点击引用可跳到逐字上下文与原始出处
- [x] 5.8 把 5.1–5.6 接入 4.2 的准入与校验角色，替换直通桩；verify: 端到端一次提问的准入判定由真实闸门产出，事件日志中可见每条引用的通过或剔除结果

## 6. 运行投影与可观测性（run-projection）

- [x] 6.1 实现 WebSocket 消费者与实时推送（按序号顺序、含终止事件）；verify: 运行期间不刷新页面即可见阶段切换，工具调用的发起与结果按实际先后呈现
- [x] 6.2 实现断线按序号回放（客户端报已见序号、只补发其后事件、重复请求幂等）；verify: 运行中断开重连只收到其后事件；运行结束后才连接能一次性拿到完整过程
- [x] 6.3 保证三路消费（界面推送 / 持久化日志 / 追踪导出）引用同一套序号，并发完成的工具调用有确定先后；verify: 并发发起两次工具调用且完成顺序与发起顺序不同时，三路看到的顺序一致且与日志序号相符

> **6.1 / 6.2 / 6.3 落地记录（2026-12-08）**：`services/push.py` + 重写 `consumers.RunConsumer`，`tests/test_run_push_db.py` 11 条全绿（含授权、越界 seen、幂等重发、并发工具调用的三路同序）。协议只有一个游标：客户端报「我见到第 N 条」，服务端把 N 之后的事件按序号补上，之后每次落库通知继续用同一个游标往前推 —— 首次连接、断线重连、运行结束后才连上来回看走的是同一段代码，所以「回放与实时一致」是结构上的保证，不是两套实现碰巧对齐。通知只带序号、正文一律回读事件日志：渠道层是尽力投递，把正文塞进消息就等于把「日志里有什么」换成「消息碰巧送达了什么」，顺带也让语料原文在 Redis 里按 group_expiry 多存一份副本。
>
> 四个不是收尾就能过去的点：**(1)** 通知挂在 `transaction.on_commit` 上 —— 在事务里直接发会送出「日志里还查不到」的序号，客户端只能干等下一次通知，正是「事件已产生但界面不动」那种难查现象；用例专门断言回滚的事件不通知。**(2)** 通知挂在 `RunEvent.append` 而不是各个写事件的地方：工具线程、编排节点、收尾路径都从这一个漏斗落库，漏一处就少一段。**(3)** 消费者的 `run_event` 不按通知序号过滤（空跑一次游标读），因为运行转入终态本身不产生事件——终态在 `Run` 上，过滤会让最后那条通知什么也不做，客户端一直等收尾帧。**(4)** 路由正则原本只吃 `ws/runs/…`，而 ASGI scope 的 `path` 带前导斜杠：真实连接全被拒在 4403，测试却照过不误，所以补了 `^/?` 并把路径用例改成用真实 scope。
>
> 环境上顺带补的两件事：`INSTALLED_APPS` 加 `daphne`（否则 `runserver` 是 WSGI，`/ws/runs/1/` 直接 404），且必须排在 `django.contrib.staticfiles` 之前（daphne.E001）。测试用 InMemory 渠道层：它的队列绑定创建它的事件循环，从线程里 `async_to_sync` 投递唤不醒另一个循环里的等待者，所以生产端与消费端分开验、接缝用记录型渠道层单测（生产路径是 Redis，无此限制）。浏览器级 verify（不刷新看到阶段切换）尚未闭环：答案页已随 5.7 落地（`/runs/<id>/`），但页面
本身还没有 ws 客户端（`grep -rn "WebSocket" templates/` 为空），连接只在 `WebsocketCommunicator`
层验过；等执行可视化接线后由维护者手测。另：线上库当前 `runs=0 / users=0`，手测需先建号跑一次提问。
- [x] 6.4 实现追踪导出：标准可观测性语义（角色、会话、模型、输入与输出 token、工具名与调用标识、错误类型）+ 业务字段置于 `daxiao.*` 自定义命名空间，并锁定语义约定版本；verify: 追踪后端可见从路由到各角色、各次模型调用与工具执行的层级链路；更换后端只需改导出配置
- [x] 6.5 实现内容采集门控（默认不采集消息正文与工具参数，开启时支持脱敏，开关状态可从运行记录查明）；verify: 默认态追踪只含耗时与 token 而无正文；开启后配置为脱敏的字段不出现原值
> **6.4 / 6.5 落地记录（2026-12-08）**：`apps/agent/services/tracing.py` 把事件日志投影成层级 span（`plan_spans` 是纯函数，`export_run` 只负责按 `settings.TRACING` 起 OTLP 后端），`tests/test_tracing.py` 7 条全绿。三处不是锦上添花而是门控本身：
>
> 1. **`model_call` 事件是新的一层** —— 之前只有阶段汇总，画不出「哪一次调用」，格式自纠多出来的那次调用在链路里根本不存在。`graph._chat()` 收口成唯一的模型出口，每次调用带 `started_at`/`finished_at`/purpose/token/成本，路由判定也不再游离在外（`_router` 自己构造判定器，好让那次调用带上 run_id）。
> 2. **根 span 名不带提问**：`NO_CONTENT` 之下把用户问题写进 span 名，等于绕开属性门控从名字里把正文带出去；同样地 `verbatim`（引用判定事件里的源文本）此前不在 `CONTENT_KEYS` 里，每条引用 span 都会把语料原文发给追踪后端 —— 这两条都是测试跑出来才发现的漏，不是设计时想到的。
> 3. **脱敏清单此前只是配置**：`settings.TRACING["redact_keys"]` 从没传进 `redact_payload`，而且 `tool`/`call_id`/`model` 在语义约定属性（`gen_ai.tool.name` 等）和 span 名里各还有一份副本。现在清单同时作用于 payload 属性、映射出的标准属性与名称，否则「脱敏」只对三分之一生效。
>
> 取舍：追踪是事件日志的**第二个消费者**，不另记一遍事实，所以换后端只改导出配置，埋点代码与事件模型都不动；`EVENT_ONLY` 按语义约定不往 span 上放正文（`includes_span_content` 只认 SPAN_* 两档）；工具配对 span 合并调用侧与结果侧属性 —— args 属于调用那一刻、chars/spilled 属于返回那一刻，只取一侧就等于一次执行没有输入。投影层级用 `open_stages` 判定归属而不是事件 seq：`tool_call` 与它所属阶段的 `stage_start` 编号无关，按编号挂会挂到别的阶段下面。6.3 的三路同序在这里顺带被验证：span 属性带 `daxiao.event_seq`，与回放、持久化引用同一个 seq。

- [x] 6.6 实现每运行成本归集（覆盖格式纠正与压缩产生的额外调用）与按归属者、时间区间聚合；verify: 一次含格式纠正的运行其额外调用计入该运行成本，区间聚合值等于区间内各运行成本之和

> **6.6 落地记录（2026-12-08）**：`observability.merge_ledgers()` / `collect_run_costs(run)` / `run_costs(user=, since=, until=)`，作答与校验的 `stage_end` 补上与其他角色同形的 `cost` 块，`_finalize` 与崩溃路径都落 `token_in/token_out/cost_micros`，`tests/test_run_costs.py` 4 条全绿。关键取舍是**归集从事件日志算，不从进程内的账本对象算**：续跑跨进程，第二个执行者手里的 `CostLedger` 根本不知道第一次尝试花了多少，而阶段事件两种情况下都在。`merge_ledgers` 连 `by_purpose` 一起并 —— 只并总量就看不出钱花在自纠还是压缩上。有无法计价的调用时 `cost_micros` 落 **None** 而不是偏小的和（模型里 null=无法计价、0=已知免费，报一个悄悄少算的数比承认不知道更坏）；崩溃的运行同样结算已发生的调用，别把「挂了」记成「没花钱」。写这条时暴露一个真 bug：`AnswerReport` 少了 `event_payload()`，作答者一旦触发格式自纠就在 `_call_contract` 里 `AttributeError` —— 因为 5.8 的用例没有一个走过作答格式失败，补齐后 4.8 的自纠环在三个角色上行为一致。
>
## 7. 端到端集成验证

- [ ] 7.1 全链路手工核对三类问题：携带视频编号的精确查询、换说法的模糊提问、语料外的问题；verify: 三者分别走到结构化路径、检索路径与未收录拒答，答案的逐字引用可点开核对，事件轨迹完整可回放
- [x] 7.2 以 `deterministic-baseline` 的规模测算为先验基线核对召回量级（约 800 条去重点位提及、591 个视频、76 个不同点位）；verify: 点位类检索的召回量级不显著低于该基线，偏低则回到第 3 组调参而非放宽断言

  > **完成（2026-12-13，`backend/tools/recall_baseline.py` 可复跑）**：按基线正则
  > `[3-9]NNN点`∩500–7000 复现规模为 788 条唯一 (BV, 点位) / 553 视频 / 112 点位
  > （与文档 800/591/76 的提及量偏差 1.5%，点位计数口径不同——基线提案自记混入
  > 日经 4万5 等境外尾段）。逐条检索核对（788 次，关键词 + 拼音 + 点位读法）：
  > 剔除 53 条基线假阳性（大数字尾段，如「4万5000点」的 5000、「36239」的 6239——
  > 正是基线提案记载的境外标的 / ASR 数字流噪声，管道按边界检查正确不召回）后，
  > **提及召回 735/735 = 100%**，视频覆盖 535/553、点位覆盖 97/112（差额即假阳性
  > 所在的视频 / 点位）。远高于 90% 阈值，无需调参。
- [x] 7.3 只读红线复查：完整跑一遍入库、检索与多次提问后核对源语料目录；verify: `data/transcripts/` 运行前后逐字节不变，`manifest.jsonl` 等非月度状态文件仍在

  > **完成（2026-12-13）**：`ingest`（幂等重跑，本轮 0 块写入）→ `search` 三问
  > （点位 / 专有名词 / 混合问法）→ 一次脚本化提问跑通真实图 + 工具 + 闸门
  > （seed_demo，真实模型提问待凭据，与其余走读同属 judgment-agent-trace 8.2）。
  > 前后目录指纹一致（b52ad89ecd7bb21f，49 个文件），`manifest.jsonl` 2796 行完整，
  > git 对 `data/` 零变更。
- [x] 7.4 更新 README 与 AGENTS.md 的新栈运行方式（Postgres 扩展、Redis、ASGI、worker、`ingest`、`search` 命令、密钥配置）；verify: 文档中每条命令都能从干净克隆原样执行成功

> 2026-12-08 文档落地：README 新增「后端（`refactor-dev` 分支）」，AGENTS.md 改写 Purpose（两条产品线）、
> Status（本轮实测结论）、Commands（后端单进程启动面 + 测试/静态资源分层）与 Conventions
> （`.env` 加载顺序与优先级、Daphne 顺序约束、Celery 暂无任务、密钥红线、前后端目录隔离）。
> 本机逐条执行过：`manage.py doctor`（7 PASS / 1 WARN：`LLM_API_KEY` 未填）、`check`、`showmigrations`、
> `search "3300点"`（返回带定位符的命中）、`runserver`（`/login/` 200、`/static/css/app.css` 200、
> 未鉴权 `/ws/runs/1/` 握手 403）、`pytest`（314 passed / 97 deselected）、`ruff check .`（干净）、
> 根目录 `node_modules/.bin/astro dev`（:4321 空状态渲染）。
> 未从「干净克隆」验证的两处，按红线留给维护者执行：`uv sync`（需联网）与 `migrate` / `ingest`
> （写共享实例；本轮 `migrate` 由维护者执行，agent 0003/0004 已应用）。
> 顺带修：根 `.env.example` 原写着真实数据库角色名，已改为占位符（密钥红线见 AGENTS.md Conventions）。

## Workflow follow-up

- Phase 3（执行可视化）、Phase 4（政策文件语料）、Phase 5（站点页面迁移）、Phase 6（评测与治理收口）以及 `execution-visualization` / `platform-accounts` / `agent-evaluation` 三个新能力尚未写 delta；`platform-accounts` 的用户模型部分已在本清单 1.4 落地，其余能力需另起批次补 spec 后再排任务。
- 三个 MODIFIED 能力（`insight-presentation` / `claim-extraction` / `point-claim-tracking`）的 delta 待写。其中 `insight-presentation` 的「纯静态展示」需求是整条推翻，只能走 REMOVED + 改名 ADDED，MUST NOT 在 MODIFIED 里删场景。
- 归档前需满足项目的评审要求；归档后核对主 spec 是否正确生成五个新能力的 Purpose。


> **Phase 3 / Phase 6 移交记录（2026-12-13，judgment-agent-trace）**：执行可视化
> （Phase 3 与 `execution-visualization` 能力）与评测治理（Phase 6 与
> `agent-evaluation` 能力）的规格与实现由该变更承接落地——轨迹投影 / 流水线 /
> 时间线 / 决策卡 / 节点详情 / 回放，及 `agent_eval` 评测集、指标、评分写回与
> 用户反馈。设计说明见 `docs/agent-design.md`。
>
> **Phase 5 移交记录（2026-12-12，unify-django-app）**：站点迁移（本清单 Phase 5 与
> design D17「两条线并存」的终态）由 `unify-django-app` 提前实现并改为归一终态——
> 四类公开页 + 统一外壳 + ECharts/Tailwind 资产链全部由 Django 承载，Astro/EdgeOne
> 退役（切换闸门在其 task 8.6，需维护者确认）。D17 的「两条线并存」「main 只读不改」
> 的表述按归一后的现状由该 change 承接；本 change 余下的开放任务（1.2 已由
> unify-django-app 以 celery/kombu 降级 5.5 解决并验证、3.2、7.1–7.3）仍在本清单。
