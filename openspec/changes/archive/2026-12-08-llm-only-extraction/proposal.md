# Proposal: llm-only-extraction

## Why

现有管线用正则召回给 LLM 输入封顶：17 个词组 + 数字点位的词表决定了 LLM 能"看到"什么，不含这些词的真实观点（如"这里不能再跌了"）永远漏抽——这是"信息不够"的根源。LLM 只拿到机械切出的 ±160 字碎片，没有日期、标题与完整上下文，无法区分历史回顾与当日新判断，也无法处理一个窗口内的多条观点——这是"混淆"的根源。逐字子串规则会把 ASR 同音错字被模型"顺手改正"的高价值条目系统性拒杀。无凭据时的正则降级又制造了 3904 条"未分类/中性"假数据长期占据站点。去正则后没有召回基线，金标评测集成为唯一兜底，必须先建。

## What Changes

- 抽取架构改为每视频整篇转写（BV+日期+标题+全文）直送 LLM 抽取观点清单；正则召回从管线中彻底移除，失败不再降级出假数据。
- quote 校验从逐字子串放宽为模糊对齐（编辑距离 ≤3 定位回原文），新增 `corrected` 展示字段；`canonicalClaimKey` 由代码从结构化字段生成。
- Schema v3：新增 `isRecap`（回顾历史 vs 新判断）、结构化点位 `level+side`、`supersedes/repetitionOf`（改口/重提链）。
- 点位宣称来源改为 LLM 结构化输出，废除「NNNN点」正则与 0.8–1.25 比例带过滤；触及/告破验证逻辑保留。
- 数据重置：正则产物（calls/insights/review/meta）清空为 schema v3 空结构，行情与转录保留；站点在首次 LLM 实跑前显示空状态。
- 新增金标评测：分层抽样 30–50 视频人工标注清单 + `npm run eval`（claim 级 P/R + 字段级混淆矩阵）；全量重抽以标注完成为门槛。
- 本轮不实跑 LLM（无凭据）；不重做视觉；不动爬虫与行情管线；`heuristic.ts` 关键词展示层保留。

## Capabilities

### New Capabilities

- `gold-evaluation`: 金标标注集与抽取质量评测，为去掉正则基线后的召回下限提供唯一可度量兜底。

### Modified Capabilities

- `claim-extraction`: 全文直抽取代正则候选窗口；quote 模糊对齐；回顾/改口结构化字段；失败与未配置语义替代正则降级。
- `point-claim-tracking`: 点位宣称来源改为 LLM 结构化字段，正则与比例带退役。
- `insight-presentation`: 新增"抽取未运行"全站空状态，正则模式措辞退役。

## Impact

- 代码：删除 `scripts/regex-recall.ts`(+test)；重写 `scripts/llm-extract.ts`、`scripts/claim-validation.ts`、`scripts/extract.ts`；改造 `scripts/types.ts`、`scripts/point-claims.ts`、`scripts/extraction-cache.ts`、`src/lib/data.ts` 与四页空状态；新增 `scripts/gold-sample.ts`、`scripts/eval-gold.ts`。
- 数据：`data/calls.json`、`data/insights.json`、`data/review.jsonl`、`data/meta.json` 清空重建；`data/extracted/` 与抽取缓存 `data/manifest.jsonl`（gitignored，非 `data/transcripts/` 下的爬虫 manifest）随 prompt 版本 bump 清掉重建。
- 成本：全量 ≈ 9.13M 字（约 6–9M tokens），国产模型数元至数十元；本轮只交付代码与评测工具链。
- 站点：发布后统计区、时间线、点位层、名场面、分享均为空状态，直到维护者配 `.env` 实跑。
