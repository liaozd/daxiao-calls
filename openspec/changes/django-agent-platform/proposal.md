# Proposal

## Why

项目自 2026-12-01 起 `data/calls.json` 为空，站点永久停在「观点数据生成中」空态。在飞的 `deterministic-baseline` 已经用数据证明：窗口正则无法区分「他喊的点位」与「行情到过的点位」—— 在 2709 个视频里，「NNNN点」提及有 1704 条、去重后 800 条，但加上宣称语义门控后要么崩塌到 139 条且仍混入行情描述，要么放宽到 668 条却混入境外标的与 ASR 数字流，同时误杀 881 条。**这是语义判断问题，不是模式匹配问题**，而语义判断正是 agent 的能力所在。

因此本次不是给现有静态站点加一个功能，而是把系统能力从「构建期批量抽取」升级为「运行时可溯源问答」，并顺带补上一直缺失的地基：多语料入库与混合检索。维护者后续还要接入政策文件等语料，这层地基必须先于 agent 存在。

## What Changes

- **BREAKING** 引入 Django 后端与**运行时** LLM 调用，终结「纯静态、站点浏览过程零 API 请求」的架构约束。`insight-presentation` 的「纯静态展示」需求被直接推翻。
- **BREAKING** 站点整体迁移到 Django 模板。EdgeOne 继续从 `main` 分支部署现有 Astro 版本，两条线并存互不影响；迁移完成前 `main` 是对外门面。
- **BREAKING** 产物格式不做向后兼容（平台未上线）：`data/*.json` 的构建期产物路径由数据库取代，不留兼容层或双写。
- 新增**多语料入库地基**：`corpus` / `document` / `chunk` 三级模型，每种语料有自己的 `locator` 坐标系（jsonb），parser 为插件边界。`data/transcripts/` 保持原位且**只读**（爬虫直接写入该路径，且其中 `manifest.jsonl` 等状态文件不可触碰）。
- 新增**混合检索**：`pg_trgm` 关键词 + 拼音规范化 + `pgvector` 向量，RRF 融合。语料实测显示 ASR 同音污染是局部的（「价投」家族 55% 被写错，「地球顶」122 次零变体，「大盘」1% 被写错），故用查询侧同音扩展 + 拼音兜底，不做全语料 LLM 清洗。
- 新增**事件溯源的 agent harness**：LangGraph 负责图执行与 Postgres 检查点，自有语义层负责角色、上下文管理、工具流水线、预算与降级。`RunEvent` 是单一事实来源，UI、审计与可观测性共用同一串 `seq`。
- 新增**答案准入层**：逐字引用闸门（`locator` → 源字节 → 逐字比对）、内容治理闸门（确定性输出网关，不依赖提示词自觉）、拒答语义三分类（未收录 / 未能确认 / 引用被剔除）。
- 新增**执行过程可视化**：流水线图（Aggregated 折叠循环 / Expanded 展开时序双模式）、执行时间线、节点三层详情（输入含完整拼接 prompt / 处理 / 输出）。动效仅用 CSS 与原生 API，且 MUST 遵循 `prefers-reduced-motion`；降级时 MUST NOT 丢失状态信息。
- 新增**可观测性与评测**：OTel GenAI 语义约定（锁版本）+ `daxiao.*` 自定义命名空间导出至 Langfuse；每 Run 成本归集；gold set 回归评分，评分结果写回 `gen_ai.evaluation.*`。
- 新增**用户系统**，但**自助注册后置**：账号由 Django admin 创建，`Run.user` 自始为 NOT NULL 外键。因入口可信，本轮不做 IP 限流。
- 承接 `deterministic-baseline` 的分析成果：其四类噪声标记（历史回顾 / 境外标的 / ASR 数字流 / 第三人称转述）**转为 agent 的语义分类标签**，由模型判定而非窗口正则判定。
- **作废 `deterministic-baseline`**：在其 `.openspec.yaml` 标注 `superseded_by: django-agent-platform`，不删目录（保留其点位提及规模测算与正则失效论证，作为本 change 的先验依据）。其前提「无 LLM 凭据」已不成立 —— agent 上线本身要求凭据到位，而全量抽取一次约 2–3M token 输入，成本并非当初的阻断因素。

## Capabilities

### New Capabilities

- `corpus-ingest`: 多语料入库契约 —— corpus/document/chunk 模型、各语料独立的 `locator` 坐标系、parser 插件边界、按内容哈希与解析器/嵌入模型版本的增量指纹、只读源与爬虫状态文件保护。
- `hybrid-retrieval`: 混合检索与行情查询 —— 关键词（trigram + 拼音规范化）与向量的 RRF 融合、语料作用域与过滤、点位与日期类查询的精确匹配要求、指数日线入库与交易日口径的触及/告破计算。
- `agent-harness`: 事件溯源执行内核 —— `RunEvent` 追加式单一事实来源与全局单调 `seq`、角色编排（路由 / 检索专员 / 作答 / 准入 / 校验）、上下文三件套（注入 / 溢出转 locator / 历史压缩且压缩本身事件溯源）、工具三段流水线（执行前把关 / 执行带超时熔断 / 执行后处理）、预算强制、降级铁律、检查点断点续跑。
- `answer-grounding`: 答案准入与可溯源性 —— 逐字引用闸门、内容治理确定性输出网关、拒答作为一等输出、溯源字段（来源、日期、原始链接、locator）为必填而非可选、ASR 可能有误与非投资建议声明的强制呈现。
- `run-projection`: 运行投影与可观测性 —— WebSocket 实时推送、断线按 `seq` 回放、三套异步流（模型流 / 工具结果 / 客户端事件）收敛到同一序号、OTel GenAI 语义约定导出与自定义命名空间、每 Run 的 token 与成本归集、被拒尝试亦须留痕。
- `execution-visualization`: 执行过程可视化界面 —— Aggregated/Expanded 双模式流水线图（由执行事件自动推导而非手绘）、可过滤的执行时间线、节点三层详情、动效清单与其 `prefers-reduced-motion` 降级、复用现有深色金主题视觉令牌。
- `platform-accounts`: 平台账号与会话归属 —— admin 建号、Run 与用户的归属关系、会话历史与回放入口；自助注册与邮箱验证明确后置，不在本能力当前范围内。
- `agent-evaluation`: 质量评测与回归 —— gold set 管理、引用正确率 / 路由准确率 / 拒答合理性 / 数值误差指标、评分写回 trace、作为非阻断诊断而非发布门槛。

### Modified Capabilities

- `insight-presentation`: 「纯静态展示」需求（年度战报与观点卡由构建期数据生成、浏览过程 MUST NOT 请求 LLM/行情/后端接口）被移除，改为「服务端渲染 + 运行时检索」口径；其余需求（确定性验证口径、年度统计透明度、案例可溯源、观点卡字段、启发式隔离）保留，仅数据来源由 `data/*.json` 改为数据库。
- `claim-extraction`: 「可追溯的降级结果」中「LLM 未配置时保留正则召回结果」已与现实矛盾（正则召回于 2026-12-01 移除），本次改为由 agent harness 承担语义分类，分类结果 MUST 经答案准入层校验后方可发布；「置信度与复核队列」的复核语义并入拒答与准入分层。
- `point-claim-tracking`: 「点位提及提取」中「SHALL 使用正则」的实现约束放开为「确定性提及定位 + 语义分类标注」，四类噪声标记由窗口正则判定改为 agent 判定；触及与告破的交易日口径验证规则不变，但由 harness 工具（行情查询）承担，并可被 agent 直接调用。

## Impact

- **新增技术栈**：Django 5 + 模板 + HTMX、Django Channels + Redis（WebSocket）、Celery（Redis broker）、LangGraph 1.x + `langgraph-checkpoint-postgres`、LiteLLM（模型网关与成本归集）、Postgres + `pgvector` + `pg_trgm`、OpenTelemetry + Langfuse、`pypinyin`、Tailwind CLI（构建期产出 `static/css`）、ECharts 静态包。
- **部署面变化**：由 EdgeOne Pages 单静态产物，变为 ASGI 进程 + Celery worker + Redis + Postgres 四类运行单元。`main` 分支继续走 EdgeOne，`refactor-dev` 走新栈。
- **受影响的现有代码**：`src/`（Astro 页面与组件，Phase 5 迁移后停用）、`scripts/`（构建期管线，其抽取与校验逻辑迁入 harness 的准入层与评测）、`src/styles/global.css`（`@theme` 令牌与 `.pill*` 类迁入 Tailwind CLI 构建）。
- **数据与只读边界**：`data/transcripts/` 必须保持原路径（`my-spider/bilibili/lidaxiao_kb.py` 的 `DEFAULT_OUT` 直接写入此处）；其 `manifest.jsonl` 等非月度状态文件 MUST NOT 被任何清理或同步逻辑删除（2026-11-29 有误删事故）。`data/index.json`（8773 根日线）一次性导入行情表。
- **规模基线**（Phase 1 实测，非估算）：语料 9.9MB；**46 个月度文件**（`data/transcripts/` 共 49 项，其余为爬虫状态文件）；**2709 视频 / 3,233,989 字 / 19,250 块 / 解析剔除 0**；每视频平均 1194 字、7.11 块。转录已按句换行，分块按行聚合到约 400 字并保留 `(bv, line_start, line_end, char_offset)`，逐字回取不变量已在全量真实语料上验证。
- **配置一致性（已处理）**：`openspec/config.yaml` 的 `context` 段原含硬约束「全程无后端：LLM 语义抽取在本地构建期完成，站点运行时零 API 调用」，并指向已冻结的 `../lidaxiao-transcripts` 数据源仓库。该文件已于 2026-12-06 经维护者授权改写为新栈现状，并补入代码中看不出来的约束（转录目录路径钉死与只读、准入由确定性代码网关保证、拒答四分类、动效降级不丢状态信息、不做向后兼容）。本 change 与项目配置已无冲突。
- **OpenSpec 一致性**：`llm-only-extraction` 已完成但未归档，其主 spec 仍要求保留正则降级数据；`deterministic-baseline` 由本 change 取代。三者的规格收敛顺序需在写 `specs/` delta 前确定。
- **规模提示**：本 change 声明 8 个新能力与 3 个修改能力，跨度覆盖六个阶段。建议 `specs/` delta 与 `tasks.md` 按阶段分批产出，先做 Phase 1–2 的五个能力（`corpus-ingest`、`hybrid-retrieval`、`agent-harness`、`answer-grounding`、`run-projection`）。
- **不做**：不接入 prospectus-qa（本项目独立，仅作技术参考）；不做招股书语料；不做自助注册与邮箱验证码；不做 IP 限流；不做前后端分离与 REST/DRF 层；政策文件语料仅保留接入用的抽象口子，本轮不实现具体 parser。
