# Design

## Context

动机见 `proposal.md - Why`。此处只记录约束与实测事实。

**代码现状**（2026-12-06）：抽取唯一入口是 `scripts/llm-extract.ts`，`runExtract()` 在 `readLlmConfig()` 为空时直接抛错；发布判定 `isPublicSemanticCall()`（`scripts/verification.ts:18`）要求 `extraction.mode === 'llm'` 且 `claimStatus === 'confirmed'`，被 `src/lib/data.ts:100`、`src/pages/index.astro:60,68`、`src/pages/cards/[id].astro:7` 三处引用；`scripts/update.ts:45` 用 `hasAnnotatedGold()` 阻断。因此「无 key」与「无标注」任一成立都会导致全站无数据。

**可复用的确定性资产**：`scripts/parse-md.ts:parseMonthFile` → `VideoRecord[]`；`scripts/gold-sample.ts:loadAllVideos` 已能聚合 47 个月度文件；`scripts/claim-validation.ts:normalizeTranscript` 提供转录归一化；`scripts/famous-terms.ts` 的 `FAMOUS_TERMS`/`termHits`/`aggregateFamousTerms` 已完全基于 `Call.quote` 与标题工作 —— 只要确定性记录进入 `calls`，名场面区块无需改动即可产出；`scripts/point-claims.ts` 保留 `POINT_LEVEL_MIN/MAX` 与 `verifyPointLevel` 交易日验证。

**实测信号分布**（本机 `data/transcripts`，2709 个视频，2026-12-06 测量）：

| 信号 | 命中 | 说明 |
| --- | --- | --- |
| 「[3-9]NNN 点」且落在 500–7000 区间 | 1704 次 / 800 条唯一 (BV, 点位) / 591 个视频 / 76 个点位 | 确定性提及索引的规模 |
| 窗口内含历史锚点（年份、月日、"当年/回顾"） | 251 | 疑似回顾 |
| 紧邻数字/小数点/「万、亿」的数字流 | 375 | 疑似 ASR 噪声，如「7万3427点」「325.998.1664.184…点」 |
| 窗口内出现境外标的词 | 58 | 日经 4万5000、印度 8万3000 等 |
| 窗口内缺少 A 股/指数措辞 | 881 | 单靠措辞窗口判标的会大量误杀 |
| 极值词 + 宣称动词双门控 | 139 次 / 103 条唯一 | 高精度但召回崩塌，且仍混入「大盘成功站上了3300点」这类行情描述 |
| 名场面词典命中 | 156 次 / 93 个视频 | 高精度确定性资产 |
| 标题含对话/采访/直播 | 6 / 2709（0.2%） | 说话人混杂风险极低，但存在 |
| ASR 姓名变形 | 实测存在 | 如「李大桥正式宣布地球顶成立」 |

**硬约束**：纯静态无后端、站点运行时零网络请求；`data/transcripts/` 只读且其爬虫状态文件（`manifest.jsonl` 等）不可删（2026-11-29 误删事件）；平台未上线，数据/接口/产物格式一律不做向后兼容，禁止兼容层与双写。

## Goals / Non-Goals

**Goals:**

- 无 key、无标注条件下 `./update.sh` 端到端跑通并产出可核对的真实数据。
- 发布出去每一条都能逐字回定位到转录，且口径措辞不超过证据强度。
- 凭据到位后 LLM 只做增量升级，不重跑历史、不改已定位的引用。
- 质量判定依据从「是否完成人工标注」转为「自检指标是否回归」。

**Non-Goals:**

- 不在本轮获得可信的语义方向命中率或年度预测结论（这需要凭据或标注，属后续增量）。
- 不做人工标注工具、不要求标注 `data/gold/templates`。
- 不引入本地小模型、不引入后端服务、不做站点运行时网络请求。
- 不清理或改写 `data/transcripts/` 中任何文件。

## Decisions

### D1 发布单元从「点位宣称」改为「点位提及」

正则无法区分「他喊 3000 点」与「行情到过 3000 点」（见 Context 表：双门控 103 条仍含行情描述，放宽到 668 条则混入境外标的与数字流）。因此把发布单元定义为**字幕原文中出现的点位提及**，产品叙事改为「他提到过哪些点位 → 其后行情是否到达」，语义层面的「这是不是一次预测」交给 LLM 升级层。

- 备选 A「坚持宣称口径 + 本地小模型」：召回与精确率未知，需自建部署与验证成本，且与"暂无 key"这一前提同源受阻，故记为后续路线而非本轮方案。
- 备选 B「人工精选小数据集」：覆盖有限、无法随每日转录增量自动化，与 tracker 的长期形态不符。
- 备选 C「直接 `--skip-gate` 复用旧正则数据」：那 3904 条数据的口径与精度无法交代，且 schema v3 已清空，等于把无法验证的宣称重新上线，拒绝。

### D2 四类噪声作为标注字段，而非过滤条件

窗口式信号误杀率高（881 条因缺措辞被丢弃），静默删除会制造无法解释的数据缺口并让「为什么少了这条」变成不可回答的问题。故记录里持久化 `flags: { recap, foreign, digitNoise, narration }`，由展示层决定降权与筛选。判定依据随记录可回查，便于凭据到位后用真实标注校验规则本身。

- 备选「按阈值硬过滤」：更干净，但把高误杀率的正则结论变成不可审计的数据丢失，拒绝。

### D3 准入拆成两层，替换单一 LLM 硬门

`scripts/verification.ts` 增加 `isPublishableMention()`（逐字可定位 + 点位落区间 + 归属未排除）与 `isConfirmedSemanticCall()`（现 `isPublicSemanticCall` 语义），正式统计只走后者。相比把 `mode === 'llm'` 改成 OR 条件，分层命名让「哪条进了哪个数字」在代码与页面上同时可追。

### D4 确定性提取实现取向

在 `scripts/point-claims.ts` 新增 `extractMentions(video)`：`normalizeTranscript` 后按 `/([3-9]\d{3})\s*点/g` 扫描 → 区间校验 → 按 `(bv, level)` 保留首次命中 → `quote` 取命中点所在的原文切片（MUST 是转录逐字子串，位置 offset 一并存储）→ 计算四类 flags 与 `direction`（极值词词典命中则给方向，否则 `未知`）→ `extraction.mode='deterministic'`、`schemaVersion=4`。信号窗口宽度以 ±45（语境）/−60（历史锚点）为初始值，与 Context 表的可调参项一致。

- 复用 `loadAllVideos` 而非新写解析器，避免与 `parse-md` 的月度格式二次分叉。
- `canonicalClaimKey` 仍由代码生成（沿用 `claim-key.ts`），模型不参与。

### D5 LLM 从「首抽」改为「升级」

`runExtract` 先无条件产出确定性记录，再在 `readLlmConfig()` 非空时按 BV 增量升级语义字段；无凭据分支从抛错改为记录 `llm: false` 并继续。`extractionFingerprint` 继续以转录哈希 + Prompt/Schema 版本 + 模型为键，确定性层与升级层分别记账，避免无凭据运行把缓存标成已完成而阻断后续升级。

### D6 schema v4 单轨，不做兼容

`CLAIM_SCHEMA_VERSION=4`；`Call` 增加 `flags`，`type` 语义收窄为提及分类；旧的空 `data/*.json` 直接重建，不写迁移器、不保留 v3 读取分支（平台未上线，无外部消费者）。

### D7 金标门槛改为非阻断

`scripts/update.ts` 删除 `hasAnnotatedGold` 阻断路径（`--skip-gate` 随之消失）；`scripts/gold-sample.ts:hasAnnotatedGold` 保留给 eval 使用；`npm run eval` 在无标注时输出「基线缺失」并以 0 退出，不再 exit 1。`data/gold/` 的 41 份模板与抽样脚本原样保留，作为将来接入凭据时的评测基线。

### D8 `llm-only-extraction` 标记为被取代，不归档

该 change 已完成但未归档，其 delta 一旦归档会把「全文直抽」「失败与未配置语义」「金标阻断门槛」写入主 spec —— 恰是本 change 要撤销的内容，归档后立即再 REMOVED 属于无意义churn。故在 `openspec/changes/llm-only-extraction/.openspec.yaml` 标注 `superseded_by: deterministic-baseline` 并将其 delta 目录移入 `archive/` 时不同步主 spec（或保留在 changes 目录仅作历史记录，二选一在实施时按 CLI 支持情况定），本 change 的 delta 全部以**当前主 spec** 为基准编写（已核对：`claim-extraction` 6 条、`point-claim-tracking` 3 条、`insight-presentation` 6 条、`site-extras` 5 条需求名逐字匹配）。

## Migration Plan

1. 先落 `types.ts`（v4 + `flags`）与 `point-claims.ts` 提取函数，跑 `npm test` 与 fixture 确认结构。
2. 改 `verification.ts` 分层准入 + `src/lib/data.ts`、页面引用；`insights.ts` 口径拆分。
3. 改 `extract.ts`（确定性先跑、LLM 可选升级）与 `update.ts`（去门槛）；`npm run extract` 本机全量重建 `data/calls.json`。
4. `npm run insights` → `pnpm build` → `pnpm preview` 用真实数据核对头条、点位层、名场面、卡片四条路径；`npx tsc --noEmit` 收口。
5. 走 `./update.sh`（含 commit + push + EdgeOne）由维护者本人执行；先 `--no-push` 验一次再放开。
6. **回滚**：本 change 不改 `data/transcripts/`，回滚即 `git revert` 管线与数据提交，站点退回空态；无数据迁移故无需额外回滚脚本。

## Risks / Trade-offs

- [「提及」口径比「宣称」弱，首页说服力下降] → 用「提及—验证」的可视化张力补足：点位层 + 触及/告破结果 + 逐字原文核对，是命中率无法提供的可审计性。
- [数字流与境外标的的 flags 规则仍会漏] → 漏判只影响降权展示，不影响数据存在；flags 持久化后可凭 `data/gold` 或将来标注回归校准，无需重跑抽取。
- [双门控召回崩塌意味着"确定性方向"不可信] → 正式命中率明确留空并标注需语义确认；启发式区块继续沿用既有 `启发式参考指标隔离` 要求。
- [`--skip-gate` 移除后，将来接入凭据时失去全量前的强制质检] → 以 D7 的非阻断 eval + D2 的自检指标替代，并在 tasks 中要求接入凭据前重跑一次 eval 记录基线。
- [不归档 `llm-only-extraction` 会让 OpenSpec 主 spec 落后于历史一步] → 该 change 的规格本就要被撤销，主 spec 由本 change 直接收敛更符合现状；顺序约束已写入 D8 并在 tasks 落实。
- [数据规模从 3904 降到约 800 条唯一提及] → 属精度换诚实的预期收缩，`meta.json` 与 changelog 记录口径变化原因，避免被误读为数据丢失。

## Open Questions

- 极值词/宣称动词窗口的宽度与词典条目仍需以抽样人工核对微调；不影响发布口径与任务拆分。
- 名场面词典是否补入 2026 年新词条（当前 `FAMOUS_TERMS` 为既有清单）；属内容策展，可在数据跑通后单独决定。
