# Design: llm-only-extraction

## Context

探索阶段结论：正则召回给 LLM 输入封顶（漏抽）、候选窗口碎片化（混淆）、逐字子串规则误杀 ASR 纠正引用（误杀）、无凭据降级制造假数据。用户决策：管线彻底去正则（LLM-only）、现有正则产物立即清空并以空状态过渡、本轮建金标评测工具链但不实跑 LLM。素材规模：2698 视频、9.13M 字（均值 ~1500 字/视频）。

## Goals / Non-Goals

**Goals:**

- 全文直抽成为唯一抽取路径；失败语义是"没有数据"而不是"假数据"。
- 引用对齐容忍 ASR 错字，同时保留逐字原文溯源。
- 点位宣称、回顾判定与改口链成为可聚合的结构化数据。
- 抽取质量经金标评测可度量，全量实跑有门槛。

**Non-Goals:**

- 不实跑 LLM（等待维护者凭据）；不重做站点视觉；不改爬虫与行情管线。
- 不删除 `heuristic.ts`：它作用于 quote 文本、属展示层兜底，LLM confirmed 方向自动压制它。
- 不做并发/限流优化：串行 2698 请求成本与时长可接受，留作后续。

## Decisions

### 1. 抽取粒度：每视频一次请求，超长切块

阈值 8000 字（约覆盖 99% 视频单请求）；超限按段落边界切块、相邻块 200 字重叠，合并时按 (BV, quote 起始偏移) 去重。Prompt v2 输入 = BV+日期+标题+全文，输出 = claim JSON 数组（允许 0 条）；provider 支持时带 `response_format=json_object`，非法输出沿用一次修复重试后失败弃该视频。
**替代方案**：多视频批量一请求——省 token 但日期/标题混排易引发跨视频归属错误，与"混淆"根因冲突，不采用。

### 2. quote 模糊对齐

规范化转录（仅去换行）上：先 `includes` 逐字定位；失败则滑窗候选 + 有界 Levenshtein（阈值 ≤3，长度差 ≤2）取最优偏移。命中后 `quote` 存原文切片（逐字溯源不变），`corrected` 存模型文本（仅展示与分享图使用，diff 在复核页可见）；未命中进 rejected 队列并记录距离与窗口。
**风险**：容忍可能让幻觉引用贴到邻近原文。缓解：偏移+长度双约束、`corrected` 与 `quote` 并存可对比、needs_review 队列兜底。

### 3. canonicalClaimKey 代码生成

`key = subject|level|direction` 规范化拼接（subject/direction 用枚举值、level 取整数或空）。`repetitionOf` 由程序回填（同 key 的历史最早日期）；`supersedes` 由模型指出被改口的原宣称（输出日期+点位线索），程序解析为最近匹配 key，解析失败置 null 不猜测。

### 4. 失败语义与缓存

`readLlmConfig()` 为空 → `runExtract` 抛错，`update.ts` 非零退出，不写任何 `data/*.json`。单视频失败 → 不写 `data/extracted/` 与 manifest 行，下次自动重试。`EXTRACTION_PROMPT_VERSION` bump 至 `2026-12-01.1`、`CLAIM_SCHEMA_VERSION` 至 3，缓存指纹（转录哈希+prompt+schema+模型）自动全量失效。`--force` 清 `data/extracted/` 与抽取缓存 `data/manifest.jsonl`；`data/transcripts/manifest.jsonl`（爬虫断点状态）MUST NOT 触碰——沿用 AGENTS.md 事故教训，管线对其只读。

### 5. 数据清空与空状态

`calls.json` = `{generatedAt, schemaVersion:3, videoCount, calls:[]}`；`insights.json` 空年份结构；`review.jsonl` 清空；`meta.json` 标记 `extraction:"llm-only"`、`llmUsed:false`、`semanticCalls:0`。`src/lib/data.ts` 各派生函数对空清单返回空/无数据；四页区块按金标 spec 显示「LLM 抽取尚未运行 + 运行方式」；指数图保留行情线；「正则召回模式/原始候选/含原始候选」等措辞从 UI 移除。changelog 追加一条说明迁移。

### 6. 金标与评测

`scripts/gold-sample.ts`：按月份视频数、转录长度、标题形态（访谈/口播）分层抽 30–50 个 BV，生成 `data/gold/index.json` + 每视频标注模板（claims 数组，字段与 schema v3 对齐 + `annotated:true` 标记）。`scripts/eval-gold.ts`：同 BV 内 quote 偏移重叠 ≥50% 判定对齐；输出 claim 级 P/R、方向/标的/点位/isRecap 混淆矩阵、未对齐双向清单（漏抽样本与幻觉样本）；`npm run eval` 无网络依赖。全量门槛：gold 目录无 `annotated:true` 文件时预检报错。

### 7. 点位层接线

`point-claims.ts` 删 `extractMentionedLevel`（正则）与 `POINT_RATIO_MIN/MAX` 比例带；`verifyPointLevel` 保留，改消费 `call.level/call.side`；`src/lib/data.ts` `pointLayer()` 过滤 `!isRecap && level!=null`，tooltip 增 `corrected` 与复核状态，图例改「LLM 点位宣称」。

## Risks / Trade-offs

- **空窗期**：发布站点统计归零直至维护者实跑——用户明确接受（立即清空、空状态过渡）。
- **无正则基线**：召回下限完全依赖金标；以"全量重抽门槛"spec 保证先建兜底再全量。
- **模糊对齐引入幻觉风险**：以偏移约束、quote/corrected 双存、复核队列三层缓解。
- **schema v3 不兼容 v2**：旧数据直接清空而非迁移，避免双版本读取分支长期存在。

## Migration Plan

1. 合入代码与空数据 → 构建发布 → 站点空状态。
2. 维护者完成金标标注（人工，30–50 视频）。
3. 配 `.env` 试点 100–200 视频 → `npm run eval` → 迭代 prompt 版本。
4. 指标达标后全量重抽 → 数据与统计自然回填，无需再改代码。

## Open Questions

- 试点范围的具体抽样清单（建议复用 gold 分层之外的随机月样本，避免与金标重叠造成过拟合）。
- `supersedes` 的解析失败率若过高（>30%），是否降级为仅存模型原文描述不解析。
