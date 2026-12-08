# Design

## Context

动机与范围见 `proposal.md`，此处只列影响技术选型的现状与约束。

**代码与数据现状**

- `data/calls.json` 为空（schema v3，2698 视频，`calls: []`），站点停在空态；`data/index.json` 含 8773 根上证指数日线（1990-12-19 起）。
- 语料规模（Phase 1 实测）：`data/transcripts/` 共 9.9MB，其中 **46 个月度文件**（余下 3 项为爬虫状态文件）、**2709 个视频段、3,233,989 字、每视频平均 1194 字**。转录已按句换行（commit `9c64898`），单行 10–25 字，**分块单位问题已被上游解决**。
- `data/transcripts/` 同时存放爬虫状态文件（`manifest.jsonl` 等），这些文件本地私有且已 gitignore，但与月度 md 在同一目录、不可拆分。
- 现有 Astro 站点四个页面全部走 `src/layouts/BaseLayout.astro`；视觉令牌集中在 `src/styles/global.css` 的 `@theme` 块（深色金主题、红涨绿跌）；徽标用 `.pill*` 实体类名（因时间线卡片经 `innerHTML` 客户端渲染）。
- 现有 `global.css` 中 `@keyframes` 数量为 **0**，只有一处 `.reveal` 的 `prefers-reduced-motion` 降级。**本项目目前没有动画词汇**，执行可视化是从零建立。

**外部写入约束**

- `my-spider/bilibili/lidaxiao_kb.py` 的 `DEFAULT_OUT = BASE_DIR.parent.parent / "daxiao-calls" / "data" / "transcripts"` —— 爬虫直接把产物写进本仓库工作树。该路径 MUST 保持不动。
- AGENTS.md 记录 2026-11-29 曾因管线清理误删 `manifest.jsonl` + backup + 索引。ingest MUST 只读该目录。

**语料噪声实测**

同音污染是**局部的**，不是均匀的：

| 词族 | 正确 | 变体 | 污染率 |
|---|---|---|---|
| 价投 | 10 | 加投 10 / 架投 1 / 加头 1 | 55% |
| 大盘 | 1133 | 大板 11 | 1% |
| 地球顶 | 122 | 0 | 0% |
| 婴儿底 | 11 | 0 | 0% |

规律：常见抽象词被打得很惨，特色专有名词干净。这决定了检索方案（见 D9）。

**环境事实**

- 维护者 macOS 的「减弱动态效果」为开启状态（`defaults read com.apple.universalaccess reduceMotion` → 1）。本机默认看不到任何动效，验证动画路径 MUST 用 headless Chrome 走 CDP 的 `Emulation.setEmulatedMedia`；应用内浏览器无媒体模拟能力。
- Postgres 由维护者提供。Redis 需新增。LLM 凭据走 OpenAI 兼容 `.env`（`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`）。
- `prospectus-qa` 仅作技术参考，本项目不依赖它、不调用它、不共享代码。

**项目配置已同步**

`openspec/config.yaml` 的 `context` 段原含硬约束「全程无后端：LLM 语义抽取在本地构建期完成，站点运行时零 API 调用」，并指向已冻结的 `../lidaxiao-transcripts`，与本 change 直接冲突。该文件已于 2026-12-06 经维护者授权改写为新栈现状，并补入代码中看不出来的约束：转录目录路径钉死且 ingest 只读、可溯源性与内容边界由确定性代码网关保证（不得只依赖提示词）、拒答四分类、动效降级不丢状态信息、不做向后兼容、`prospectus-qa` 仅作技术参考。本设计与项目配置已无冲突。

## Goals / Non-Goals

**Goals（设计层边界，不重复 proposal 的范围）**

- **事件流是唯一事实来源**：UI、审计、可观测性是同一串事件的三个投影，不各维护一套状态。
- **`locator` 是唯一坐标抽象**：同时承担引用逐字校验、上下文溢出外置、多语料扩展、事件回放四项职责。
- **语义层与编排层解耦**：换掉 LangGraph 不应改动 UI 渲染与审计日志。
- **准入由代码保证**：可溯源性与内容边界是确定性网关的判定结果，不是提示词的恳求。
- **每阶段独立可运行**：任一 Phase 结束时系统能起来、能演示，不留半成品状态。

**Non-Goals**

- 不做通用 agent 平台、不做多租户、不做插件市场。
- 不做前端框架化（无 React/Vue/构建期组件树），不做 REST/DRF 层。
- **不追求组件数量**。明确写死：上下文压缩策略只实现一种（LLM 摘要），不做策略矩阵。理由见 D5。
- 不做招股书语料，不做 MCP 跨服务联邦（本轮无第二个服务可联邦）。
- 不做自助注册、邮箱验证码、IP 限流。
- 不重写 `my-spider`，不改爬虫产物格式。

## Decisions

### D1. 分层：LangGraph 做编排，自有代码做语义

```
+----------------------------------------------------------------------+
| 语义层 (自有)                                                         |
|   角色 / 上下文三件套 / 工具三段流水线 / 预算 / 准入闸门 / 事件溯源     |
+----------------------------------------------------------------------+
| 编排层 (LangGraph)                                                    |
|   图执行 / superstep / 条件路由 / PostgresSaver / interrupt+resume     |
+----------------------------------------------------------------------+
| 基础设施层                                                            |
|   Celery / Channels+Redis / LiteLLM / Postgres / OTel                 |
+----------------------------------------------------------------------+
```

**理由**：四个独立实现收敛到同一形状 —— OpenHands 把 `Agent`（据事件历史生成决策）与 `AgentController`（控制节奏、拦截异常、处理循环）分离，源码注释写着 *"always keep the event stream as the single source of truth"*；dsh 的 `agent-loop` 驱动器「自身不含任何模型或工具逻辑，全部经由上下文服务注入」；Codex 的原则是「Harness 做基础设施，Model 做推理」。行业选型结论亦为「薄的编排层 + 自己的工程件」。LangGraph 1.0（2025-10）承诺到 2.0 不做破坏性变更，消除了「升级即重写」这一主要反对理由。

**备选**：全自研 loop —— 可控度最高，但要自己实现检查点、断点续跑、时间旅行，这些恰是 LangGraph 已稳定的部分。纯 LangGraph（把角色也交给框架抽象）—— 语义被框架吞掉，答辩时一句「你用了 LangGraph」就见底。pydantic-ai —— 已排除。

### D2. `locator` 作为统一坐标抽象

```
locator (jsonb, 每语料一套坐标系)
  口播:  {corpus:"bilibili_daxiao", bv, date, line_start, line_end, char_offset}
  政策:  {corpus:"policy", doc_no, article, clause, page}
  (预留) 招股书: {corpus:"prospectus", doc_id, page_no, block_no, bbox}

           +--------------+--------------+--------------+
           v              v              v              v
      引用闸门        上下文瘦身       多语料扩展       事件回放
   locator->源字节   state 只存      闸门逻辑与语料   事件里存 locator
   ->逐字比对        locator+预览    无关             不存原文快照
```

**理由**：一个抽象干四份活。dsh 的 `spill` 策略给了它完整语义 —— 工具结果超过 `maxInlineBytes` 时全文落库、上下文只留 head/tail 预览 + locator。这与引用闸门需要的坐标是同一个东西，因此「检索到的原文不进状态」既是性能优化也是准入前提。

**备选**：原文直接进 Graph State（见 D4，会膨胀）；每种语料各写一套闸门（不可扩展，加语料要改准入层）。

### D3. `RunEvent` 事件溯源，`seq` 收敛三套异步流

```
Run        id | user_id | question | status | route | created_at | finished_at
              | token_in | token_out | cost | thread_id

RunEvent   id | run_id | seq | ts | stage | kind | payload(jsonb)
              stage: router | specialist | answerer | gate | verifier | condenser
              kind:  stage_start | tool_call | tool_result | thought | spill
                     | condensation | stage_end | citation | refusal
                     | invalid_format | done
```

**理由**：OpenHands 的事件溯源带来「可回放、可调试、可审计」，且「后悔重来」= 把事件流截断到某时间点再重放；dsh 的「日志全量保留，压缩只影响投影」同理。三个消费者共用一份事件：WebSocket 投影给 UI、OTel exporter 导出 span、历史页回放。

**`seq` 必须全局单调且是收敛点**：Codex 的实现教训是 —— 模型流里会连续出现 Reasoning / Message / ToolCall，而工具不会同时完成；它一边按流事件维护 Active Item，一边把工具 Future 放进 `FuturesOrdered` **按加入顺序取回**，同时监听取消与异常，「才没有让模型流、工具结果和客户端事件变成三套各走各的状态」。本项目同样有这三套流，WS 推送的、落库的、OTel 导出的 MUST 是同一串 `seq`，否则回放与实时对不上。

**被拒尝试也须落事件**：dsh 在「首次领取被拒绝时仍会关闭一个不含步骤的持久轮次，因此日志记录了这次尝试」。审计与 eval 不能有静默空洞。

**备选**：从 LangGraph checkpoint 直接渲染 UI —— 把展示层绑死在框架内部结构上，违背 D1 的解耦目标。用 Langfuse 当 UI 数据源 —— 引入外部服务往返延迟，且实时性不可控。

### D4. Graph State 瘦身：只存 ID 与 locator

```
Graph State (进快照, 必须瘦)              RunEvent (不进快照, 可以胖)
  route                                     工具返回的原文预览
  budget {req, tok, ms}                     召回片段全文
  chunk_ids: [...]        <-- 只存 ID       模型原始输出
  draft: str                                拼接后的完整 prompt
  citations: [{locator, verbatim}]          耗时与 token
  verdict
```

**理由**：LangGraph 每个 superstep 存**完整状态快照**。检索专员一次召回 5 个约 400 字的块，10 次调用即 2 万字进状态，跑 50 步就是 50 份拷贝 —— 检查点会变成隐形存储账单。需要原文时按 ID 从 Postgres 现查（本地库，微秒级）。

**配套**：临时字段标记为不进快照；消息列表定期裁剪至近 N 条。UI 只读 `RunEvent`，因此框架内部状态结构变化不影响前端。

### D5. 上下文三件套：`context` / `spill` / `compaction`

采用 dsh 的职责划分：

- `context` —— 注入什么：语料说明、时间上下文、带字节预算截断的引用材料。
- `spill` —— 超大结果挪出去：见 D2。
- `compaction` —— 历史收缩：**只实现 LLM 摘要一种策略**，双触发条件 `pressure`（token 超阈值）与 `context-overflow`（服务端返回溢出错误）。

**为什么只做一种策略**：OpenHands V0 做了十种 Condenser 实现，V1 SDK 砍到三种（`NoOpCondenser` / `LLMSummarizingCondenser` / `PipelineCondenser`）建在 `RollingCondenser` 基类上，评价是「这是一次很能说明问题的简化，因为大多数专门变体都被证明并不必要」。**删掉七个之后它反而更强了**。深度体现在抽象正确性，不在组件数量。

**压缩本身事件溯源**：写 `condensation` 事件（对应 OpenHands 的 `CondensationRequest` / `Condensation`），因此压缩历史可回放，且 UI 能解释「为什么后面的上下文变短了」。

**压缩兼作错误恢复**：上下文窗口溢出与畸形历史错误**触发一次压缩而非崩溃**（OpenHands V1 的设计）。Claude Code 的做法可作阈值参考：`AUTOCOMPACT_BUFFER_TOKENS = 13000`，流程为剥离图像 → 按 API 轮次分组 → LLM 摘要 → 建立分隔消息。

### D6. 工具三段流水线 + 两个确定性闸门

```
tools/pre-execute    预算控制器在此拒绝(请求数/输入token/墙钟)
      |              将来的高风险工具审批也在此
tools/execute        真正执行, 带 fuse 信号(超时即杀)
      |
tools/post-execute   spill 在此把超大结果换成 locator
                     引用闸门在此逐字校验
                     内容治理闸门在此判定边界
```

**内容治理 MUST 放 `post-execute`，不放提示词**。Anthropic 的 Loop Engineering 指南写得直白：*安全和策略红线交给 hooks，而不是指望模型「自觉」*。上一轮设计把「拒绝前瞻性判断」放在系统提示词 + verifier 复核，那是弱保证；改为确定性输出网关后，模型说什么都行，出网关时由代码判定是否越界，越界即替换为可解释的拒答。引用闸门同属这一层，二者合并为「输出准入层」。

**理由**：这使内容治理成为架构属性而非文案属性，可在测试里断言，也可在 eval 里度量误杀率。

### D7. 降级铁律

> **解析永不崩溃，只降级；执行永不挂死，超时就杀。**

- 模型输出格式不合契约 → 不抛异常，回灌一条 `InvalidFormatObservation` 事件，让模型看错误自己改（OpenHands 模式）。
- 工具执行超时 → fuse 杀进程/取消 future，留一条超时观测事件，继续下一步而非整轮失败。

**对本项目尤其重要**：语料本身是噪声 ASR（`字幕: ai-zh`），模型对噪声输入的容错必须是结构性的，不能靠提示词提醒。

四根柱子可作设计检查表：**隔离让 Agent 敢干，会话让 Agent 记得住，剪裁让 Agent 看得完，护栏让 Agent 坏不了。**

### D8. 传输用 Channels WebSocket，不用 SSE

**理由**：WebSocket 双向，为将来的 human-in-the-loop 留路 —— LangGraph 的 `interrupt()` + `Command(resume=)` 正是为此设计，用户可在中途批准某次工具调用或纠正 agent。SSE 单向，加这个能力要另开通道。

**断线重连免费**：WS 一连上先回放 `RunEvent` 中 `seq > last_seen` 的全部事件，再订阅增量。这是 D3 事件溯源的直接回报。

**部署面**：ASGI 进程（daphne/uvicorn）+ Celery worker + Redis + Postgres 四类运行单元。Redis 一份两用（Celery broker + Channels layer）。长连接占 worker，并发上限需明确设定。

### D9. 混合检索：`pg_trgm` + 拼音规范化 + `pgvector`，RRF 融合

**理由**：三条独立证据指向混合而非纯向量。

1. **点位、BV、日期必须关键词精确** —— 「3300点」无法可靠嵌入。
2. **同音污染是局部的**（见 Context 实测表）—— 对策是**查询侧同音/同义扩展 + 拼音兜底索引**：中文 ASR 错误绝大多数是同音字，`pypinyin` 转一遍即可命中「架投/加投/加头」。这是针对性小改，不是地基工程。
3. prospectus-qa 在中文语料上用**三字切分 trigram** 索引，`pg_trgm` 是同一思路的数据库原生实现。

**备选**：纯向量 —— 数字与专名不可靠。全语料 LLM 清洗 —— 一次性成本可承受（约 2–3M token），但不必要，且引入二次噪声与新的溯源问题（清洗后的文本不再是逐字原文，会破坏 D2 的引用闸门前提）。**明确否决**。

**分块**：转录已按句换行，按行聚合到约 400 字（空行作为段落边界切断），保留 `(bv, line_start, line_end, char_offset)`。

实测全量语料（46 个月度文件）：**2709 个视频、3,233,989 字、19,250 个块、解析剔除 0 条**；每视频平均 1194 字、7.11 块。向量索引 19,250 × 1024 维 ≈ 79MB，全量嵌入约 2–3M token，成本可忽略。

### D10. 多语料口子：`corpus` 表 + parser 插件 + 每语料 locator

```
corpus    id | key | kind | parser | embedding_model | status
document  id | corpus_id | external_id | title | published_at
             | source_path | content_hash | ingested_at | meta(jsonb)
chunk     id | document_id | ordinal | text | text_normalized
             | locator(jsonb) | embedding vector(...)
```

入库沿用 contract 模式：每种来源实现 `parse(path) -> ParsedDocument`，共用一个 writer 落 `document` / `chunk` + embedding。**加一种语料 = 写一个 parser + 定一套 locator + 注册工具，harness 与准入层不动。**

本轮只实现 `md_transcript` parser。政策文件只保留抽象口子，不实现具体 parser。工具边界按可联邦的形状设计（工具签名带 `corpus_keys[]`），但本轮不引入 MCP —— 没有第二个服务可联邦。

**增量指纹**沿用现有约定：`content_hash` + parser 版本 + 嵌入模型版本，任一变化即使对应缓存失效。

### D11. 可视化：Aggregated/Expanded 双模式 + 三区详情

```
+------------------------------------------------------------------+
| 流水线图 (Aggregated <-> Expanded 切换)                           |
|   [路由器]==>[检索专员 x4]===>[作答员]===>[准入]===>[校验员]      |
|      0.4s        *运行中*        排队       排队       排队       |
+------------------------------------------------------------------+
| 执行时间线 (实时跟随, 可按阶段/级别/工具过滤)                     |
|   14:02:12  specialist  > search_corpus("3300点")         ⟳      |
|   14:02:14  specialist  < 5 命中 · 2 项溢出至存储         2.1s   |
|   14:02:15  condenser   ~ pressure 触发, 12.4k -> 4.1k           |
|   14:02:18  gate        x 引用未逐字命中, 已剔除 1 条            |
+------------------------------------------------------------------+
| 节点详情 (点击任一条展开三层)                                     |
|   [输入] 实际发送给模型的完整消息 + 工具 schema                   |
|   [处理] 模型原始输出 / 解析结果 / 重试与降级记录                 |
|   [输出] 结构化结果 + locator 列表 + token 与耗时                 |
+------------------------------------------------------------------+
```

**双模式**取自 Langfuse Agent Graph（2026-07 起 beta）：Aggregated 把重复调用折叠成带计数器的单节点、循环画成环，适合一眼看清结构；Expanded 按实际调用展开成 DAG，适合追踪某次具体执行。检索专员本身是循环（调工具 → 看结果 → 再调），两种视图回答不同问题。

**图由执行事件自动推导，不手绘** —— Langfuse 从 observation 的时序与嵌套自动推导图，AgentField 的 DAG 也是「控制平面根据执行事件自动追踪出来的」，节点颜色直接反映状态。这意味着 D3 的事件模型设计对了，图就是免费的。

**三区详情**取自 Dify 调试面板（输入/结果/详情/追踪）与 AgentField（Timeline / Execution Logs / Advanced Debug）。其中「完整拼接后的 prompt」是 Dify 详情面板的核心价值，也是展示 harness 专业度最有说服力的一项。

### D12. 动效：CSS + 原生 API，降级不丢信息

沿用项目既有约定：动画仅用 CSS 与原生 API，不引库；每个动画 MUST 遵循 `prefers-reduced-motion`；初始隐藏 MUST 由 `html.js` 门控以免无 JS 时内容不可见。

| 动效 | 触发 | reduced-motion 降级 |
|---|---|---|
| 活跃节点脉冲 | `stage_start` | **改为静态高亮边框 + 底色** |
| 连线流光 | 阶段间传递 | 静态实线 |
| 事件条目滑入 | 每条新事件 | 直接出现 |
| 工具调用 spinner | `tool_call` 未回 | 静态「运行中」文字 |
| 预算条填充 | `tool_result` 累加 | 直接跳到目标值 |
| 引用卡翻入 | `citation` | 淡入或直出 |
| 逐字校验打勾/划掉 | `gate` 结论 | 直接显示结果图标 |
| 答案打字机 | `answer_delta` | **一次性全文** |

**核心原则：减弱动效不等于丢失信息。** 活跃阶段、校验通过/失败、运行中/已完成，在无动画时 MUST 仍有颜色或图标区分。这是本表把「静态高亮」而非「无」作为降级值的原因。

配色复用现有 `@theme` 令牌（`--color-bg #0b0f14`、`--color-accent #d4a017`、`--color-line #f2c14e`、`--color-up #f5222d` / `--color-down #16a34a`），暗底金色适合做流水线点亮。

**验证方式**：维护者机器 Reduce Motion 开启，默认看不到动效。MUST 用 headless Chrome 走 CDP `Emulation.setEmulatedMedia` 设 `prefers-reduced-motion: no-preference` 截图核对，并同时截 `reduce` 态确认信息未丢失。

### D13. 可观测性：OTel GenAI 语义约定 + `daxiao.*` 命名空间

```
        RunEvent 表 (单一事实来源, append-only)
                    |
        +-----------+-----------+
        |                       |
        v                       v
  WebSocket -> UI          OTel exporter
  (流水线/时间线/详情)      gen_ai.* + daxiao.*
                                |
                                v
                          Langfuse (自托管)
```

- 三类 span：`invoke_agent`（INTERNAL）、`chat`（CLIENT）、`execute_tool`（INTERNAL）。
- 标准属性：`gen_ai.provider.name`、`gen_ai.agent.name`、`gen_ai.conversation.id`、`gen_ai.request.model`、`gen_ai.response.model`、`gen_ai.usage.input_tokens` / `output_tokens`、`gen_ai.tool.name`、`gen_ai.tool.call.id`、`error.type`。
- **MUST 锁定 semconv 版本**：截至 2026-11 该约定处于 Development 状态，已迁至独立仓库 `open-telemetry/semantic-conventions-genai`（v0.1.0），且 `gen_ai.system` 已被 `gen_ai.provider.name` 取代 —— 名字仍在变。
- 业务字段用自定义命名空间 `daxiao.*`（Dify 用 `dify.*`，CrewAI 插件用 `gen_ai.crewai.*`，均为同一模式）。
- eval 结果写回 `gen_ai.evaluation.name` / `score.value` / `score.label` / `explanation` 与 `gen_ai.evaluation.result` 事件。
- 内容采集受门控：`OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT` 默认 `NO_CONTENT`，需显式设为 `SPAN_ONLY` / `EVENT_ONLY` / `SPAN_AND_EVENT`。Dify 的推送字典对输入输出字段标注「受内容门控控制」，本项目照此处理。

**一份事件，两个消费者** —— UI 与可观测性不各搞一套模型。

### D14. 模型网关用 LiteLLM

多 provider failover、重试、每调用成本归集。成本归集直接喂 D3 的 per-run 记账与 `agent-evaluation` 的成本指标。

**备选**：`httpx` 裸调 + 自写约 30 行重试 —— 少一层依赖、更「own the loop」，但 failover 与成本归集都要自己维护。考虑到平台会长大且语料种类会增加，选 LiteLLM。

### D15. 账号：admin 建号，`Run.user` 自始 NOT NULL

不设 nullable FK「为了以后」—— 那是为假想需求设计，违背本项目「不做向后兼容、不留兼容层」的既定原则。自助注册落地时以一个 migration 加上即可。

不做 IP 限流（入口可信）。但**每 Run 的 token 与成本记账保留** —— 那不是风控，是 eval 与审计的输入。

### D16. 数据库：Postgres + `pgvector` + `pg_trgm`

**理由**：`pg_trgm` 解决中文 trigram，`pgvector` 解决向量，LangGraph 的 `PostgresSaver` 复用同一实例 —— 一个库承担检索、向量、检查点三职，运维面最小。维护者已有 Postgres 与 `psycopg2` / `sqlalchemy` 经验。

**备选**：SQLite + `sqlite-vec` + 手写 trigram（prospectus-qa 的做法）—— 单文件部署更省，但中文分词与向量都要自己补，且检查点需另找存储。

### D17. 站点迁移：`main` 保持 Astro，`refactor-dev` 全量 Django

EdgeOne 继续从 `main` 部署现有 Astro 站点，`refactor-dev` 不部署到 EdgeOne。两条线并存，迁移完成前 `main` 是对外门面，因此**没有「必须赶紧迁完」的压力**，站点迁移排在 Phase 5。

**保留 Tailwind CLI**：Tailwind v4 在构建期生成 CSS，Django 模板需要保留一个 `@tailwindcss/cli` 的 build/watch 步骤产出 `static/css/app.css`。收益是现有 `@theme` 令牌、`.pill*` 类、三级字阶原样可用；代价是**迁到 Django 不等于甩掉 node**。

**备选**：Django + 手写 CSS —— 彻底去掉 node，但要重排四个已验证页面的全部视觉，纯损耗。否决。

### D18. 承接 `deterministic-baseline`

- 其四类噪声标记（历史回顾 / 境外标的 / ASR 数字流 / 第三人称转述）**转为 agent 的语义分类标签**，由模型判定而非窗口正则判定。这正是该 change 用数据证明正则做不到的那层。
- 其规模测算（1704 条「NNNN点」提及、去重 800 条、覆盖 591 视频、76 个点位、47 个月）作为 `agent-evaluation` 的**先验基线**：agent 的点位召回若显著低于该量级，说明检索或分类有问题，而非语料本来就没有。
- 处置方式：在其 `.openspec.yaml` 标注 `superseded_by: django-agent-platform`，不删目录。与该 change 自己 task 1.1 打算对 `llm-only-extraction` 做的处理同一手法。

## Risks / Trade-offs

- **LangGraph 与 OTel GenAI semconv 都在快速演进**（semconv 仍是 Development，字段已改过名）→ 锁定两者版本；语义层不依赖框架内部结构（D1、D3、D4）；`daxiao.*` 自定义命名空间隔离业务字段。
- **检查点存储膨胀** → D4 状态瘦身（只存 ID 与 locator）+ 临时字段不进快照 + 消息列表定期裁剪。上线后监控检查点表体积增长。
- **长连接占满 worker** → ASGI/gthread 明确并发上限；WS 空闲超时断开，靠 `seq` 回放恢复（D8）。
- **五件套运维负担（Celery + Redis + Channels + Postgres + Langfuse）对单人项目偏重** → 分阶段引入：Phase 1 只需 Postgres；Redis/Celery/Channels 在 Phase 2；**Langfuse 可后置到 Phase 2 末或更晚**，OTel exporter 先落本地 Jaeger 或直接落文件即可。
- **ASR 噪声导致召回率不足** → 拼音层 + 同音扩展（D9）；`agent-evaluation` 显式度量召回率；以 D18 的 800 条点位提及作为先验基线判断是否偏低。若仍不足，再评估局部 LLM 清洗 —— 但注意清洗会破坏逐字引用前提，需同时保留原文与清洗文本双字段。
- **多角色 agent 成本是单 agent 的 20–50 倍**（prospectus-qa 预算：专员 ≤10 请求 / 5 万 token，作答员 ≤6 请求 / 4 万 token，即单问最多 16 次调用、约 9 万 token）→ 路由分层：确定性门能解决的走结构化查询，简单问题走单 agent 廉价档，只有需要多轮检索时才升级到多角色。
- **内容治理闸门误杀** → 拒答 MUST 可解释（区分未收录 / 未能确认 / 引用被剔除 / 越界）；`agent-evaluation` 跟踪拒答合理性，误杀率作为回归指标。
- **迁移期两条线并存导致口径分叉** → `main` 只读不改；`refactor-dev` 不部署到 EdgeOne；Phase 5 之前不宣称两边数据一致。
- **公开仓库的密钥泄漏面扩大**（新增 Postgres / Redis / LLM key，将来还有 SMTP）→ 扩展 `.gitignore` 的 `secrets/`、`*cookies*` 防线；`.env` 不入库；提交前检查暂存内容。
- **误删爬虫状态文件（历史事故重演）** → ingest 以只读方式访问 `data/transcripts/`；实现时加测试断言 ingest 不写入该目录；任何清理逻辑 MUST NOT 触碰非月度文件。
- **事件驱动架构的固有复杂度**（消息类型、序列化、仓储层占不少代码量）→ 这是有意识的取舍：想做能长期迭代的 agent 服务底座，这个重量是值得的；轻量嵌入场景不适用，本项目不属于后者。

## Migration Plan

**Phase 0 — 前置（维护者手工）**

准备 Postgres（含 `pgvector` / `pg_trgm` 扩展）与 Redis；配置 LLM 凭据。（`openspec/config.yaml` 已同步，无需再动。）
凭据到位后建议顺手跑一次全量 LLM 抽取（约 2–3M token 输入），让 `main` 分支的 Astro 站先脱离空态 —— 这与本 change 独立，且能立刻兑现。

**Phase 1 — 地基**：Django 骨架 + Postgres + `corpus`/`document`/`chunk`/`bars` 模型 + `md_transcript` parser + 混合检索 + 拼音规范化。
*验收*：`manage.py search "3300点"` 返回带 locator 的命中；ingest 幂等重跑不产生重复；测试断言未写入 `data/transcripts/`。

**Phase 2 — Harness**：LangGraph 图 + `PostgresSaver` + `RunEvent`（`seq` 收敛三套流）+ Celery worker + Channels WebSocket + 五角色 + 工具三段流水线 + 上下文三件套 + 预算控制器 + 两个准入闸门 + 降级铁律 + LiteLLM + 成本记账 + OTel 导出 + 用户模型（admin 建号）。
*验收*：一次提问跑完全链路；断线重连能按 `seq` 回放；人为制造窗口溢出能自动压缩恢复而非崩溃；被拒尝试在事件流中可见；格式错误的模型输出触发 `invalid_format` 事件并自我纠正而非整轮失败。

**Phase 3 — 可视化**：流水线图（双模式）+ 执行时间线 + 三层节点详情 + 八组动效与 reduced-motion 降级。
*验收*：headless Chrome 经 CDP 模拟 `no-preference` 与 `reduce` 双态截图核对；`reduce` 态下活跃阶段、校验结果、运行状态仍可辨识。

**Phase 4 — 政策文件语料**：新增 `policy` corpus + parser + locator 方案 + 专用检索工具。
*验收*：一次提问跨两个语料召回，引用各自溯源到正确坐标系；harness 与准入层代码零改动。

**Phase 5 — 站点迁移**：`index` / `report` / `cards/[id]` / 图表弹窗 → Django 模板；`BaseLayout.astro` → `base.html`；Tailwind CLI 产出 `static/css/app.css`；ECharts 静态包。
*验收*：逐页核对时间线、点位验证、图表弹窗、年报、观点卡五条路径；红涨绿跌约定保持；窄屏无横向溢出。

**Phase 6 — 评测与治理收口**：gold set + 回归评分进 CI + 会话历史页 + 评分写回 trace。
*验收*：`manage.py eval` 输出引用正确率 / 路由准确率 / 拒答合理性 / 成本，并写回 `gen_ai.evaluation.*`；作为非阻断诊断，不作为发布门槛。

**回滚策略**

- 每 Phase 结束时系统可独立运行，回滚粒度即 Phase。
- `main` 分支的 Astro 站在整个迁移期始终是可用的对外退路；`refactor-dev` 不部署到 EdgeOne。
- 数据库变更全部走 Django migrations，可逐级 `migrate` 回退；`corpus`/`chunk` 可由 `data/transcripts/` 与 `data/index.json` 完整重建（源数据只读且已提交），因此**知识库表可随时丢弃重建**，不需要备份策略。
- 需持久保护的只有 `Run`/`RunEvent`（审计与 eval 输入）与用户表。

## 参考实现对照

本项目独立实现，不依赖、不调用、不共享以下任何项目的代码。此表记录借鉴点与出处，供实现时对照与后续答辩引用。

| 来源 | 借鉴点 | 落处 |
|---|---|---|
| **OpenHands**（94k star，MIT，ICLR 2025） | 事件溯源为单一事实来源；`Agent` 与 `AgentController` 分离；双向 WebSocket 实时推送；Condenser V0 十种 → V1 三种的简化教训；压缩事件溯源；**压缩兼作溢出恢复**；`InvalidFormatObservation` 自纠 | D1 D3 D5 D7 D8 |
| **OpenAI Codex harness**（*Unrolling the Codex Agent Loop*, 2026-01） | 「Harness 做基础设施，Model 做推理」；turn 为自包含推理周期；Auto Compaction 在控制路径上；`FuturesOrdered` 按加入顺序取回工具结果以收敛三套异步流 | D1 D3 D5 |
| **Claude Code** | `AUTOCOMPACT_BUFFER_TOKENS=13000` 阈值触发；压缩后建立分隔消息；Hooks（`PreToolUse`/`PostToolUse`）承载安全与策略红线 | D5 D6 |
| **DeepSeek Harness (dsh)** | `context`/`spill`/`compaction` 三件套职责划分；`spill` 把超大结果换成 locator；工具三段流水线；压缩双触发（`pressure` + `context-overflow`）；驱动器不含模型与工具逻辑；被拒轮次仍持久化 | D2 D3 D5 D6 |
| **Anthropic Loop Engineering** | 「安全和策略红线交给 hooks，而不是指望模型自觉」；回合数/token 预算为生产默认值；子 agent 做上下文隔离 | D6 |
| **Langfuse** | Agent Graph 的 Aggregated/Expanded 双模式；图由 observation 时序与嵌套自动推导；评测属性 | D11 D13 |
| **Dify** | 调试面板四标签（输入/结果/详情/追踪）；追踪面板是唯一能同看「输入+处理+输出」三层的视图；详情面板暴露完整拼接 prompt 与实际执行语句；`dify.*` 自定义 OTel 命名空间与内容门控 | D11 D13 |
| **AgentField** | DAG 由控制平面从执行事件自动追踪；节点颜色反映状态；Timeline / Execution Logs / Advanced Debug 三区 | D11 |
| **OTel GenAI semconv** | 三类 span 与 `gen_ai.*` 属性；Development 状态需锁版本；`gen_ai.system` → `gen_ai.provider.name` 更名；`gen_ai.evaluation.*`；内容采集门控 | D13 |
| **prospectus-qa**（维护者自有项目） | 角色分工（路由/专员/作答/校验）；逐字引用闸门；拒答语义分类；三字切分 trigram 中文索引；预算双约束（请求数 + 输入 token）；确定性解码 + seed + 运行指纹；gold set 评测模式 | D1 D6 D9 D13 |

出处链接见本次讨论记录；实现时如需核对具体数值（阈值、字段名、版本），MUST 回到原始来源确认，不以本表为准。

## Open Questions

以下均为可安全后置的未知项，不改变规格、方法或任务拆分：

- **Langfuse 自托管 vs LangSmith**：两者都消费 OTLP，切换只改 exporter 配置。倾向自托管（公开仓库项目，trace 含语料内容）。
- **嵌入模型与向量维度**：只影响 `chunk.embedding` 列定义与一次全量重建（成本可忽略），不影响检索方法。
- **政策文件的具体来源与格式**（HTML / PDF / 结构化条文）：口子已在 D10 预留，parser 属 Phase 4，本轮无需确定。
- **单 agent 廉价档的具体模型**：属配置项，路由分层结构不依赖具体型号。
- **Celery 队列拓扑**（单队列 vs 按角色/优先级分队列）：Phase 2 用单队列即可，压测后再定。
- **`answer_delta` 流式作答的粒度**：逐 token 还是逐句推送。影响 WS 消息量与打字机动效观感，不影响事件模型（可先按整段落库，后续加细）。
