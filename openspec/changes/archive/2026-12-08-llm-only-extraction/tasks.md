# Tasks: llm-only-extraction

## 1. 数据契约（Schema v3）

- [x] 1.1 扩展 `scripts/types.ts`：`Call` 新增 `corrected`、`isRecap`、`side`、`repetitionOf`、`supersedes`；`CLAIM_SCHEMA_VERSION` bump 至 3、`EXTRACTION_PROMPT_VERSION` bump 至 `2026-12-01.1`；类型检查通过。
- [x] 1.2 实现 `canonicalClaimKey` 代码生成（`subject|level|direction` 规范化拼接）与 `repetitionOf` 程序回填；单测覆盖同 key 归并与无点位观点的 key。

## 2. 全文直抽管线

- [x] 2.1 重写 `scripts/llm-extract.ts`：输入 = BV+日期+标题+整篇转录；Prompt v2 含回顾判定、结构化点位 `level+side`、改口链、允许 0 条输出；>8000 字按段落重叠 200 字切块并按偏移合并去重；夹具测试覆盖切块去重与主持人转述不抽取。
- [x] 2.2 `scripts/claim-validation.ts` 实现模糊对齐（逐字 → 有界 Levenshtein ≤3）：`quote` 存原文切片、`corrected` 存纠正文本、失败入 rejected 并记录距离；测试覆盖同音字纠正命中与越界幻觉引用拒绝。
- [x] 2.3 改造 `scripts/extract.ts`：删除 `fallbackCalls` 与正则分支；无凭据抛错退出且不写任何 `data/*.json`；单视频失败不写缓存、下次重试；`--force` 仅清 `data/extracted/` 与抽取缓存 `data/manifest.jsonl`，加保护测试断言 `data/transcripts/` 只读。
- [x] 2.4 删除 `scripts/regex-recall.ts` 与 `scripts/regex-recall.test.ts`，清理 `extraction-cache.ts` 中 regex 模型语义与全部引用。

## 3. 点位层与验证接线

- [x] 3.1 `scripts/point-claims.ts`：移除 `extractMentionedLevel` 与比例带常量，`verifyPointLevel` 改消费 `call.level+call.side`；更新 `point-claims.test.ts`。
- [x] 3.2 `src/lib/data.ts` `pointLayer()` 改为过滤 `!isRecap && level!=null` 的 LLM 点位宣称；`IndexChart.astro` tooltip 增 `corrected` 与复核状态、图例改「LLM 点位宣称」。

## 4. 数据清空与站点空状态

- [x] 4.1 以 schema v3 空结构重写 `data/calls.json`、`data/insights.json`、清空 `data/review.jsonl`、重置 `data/meta.json`（`extraction:"llm-only"`）；`index.json` 与 transcripts 保持不变。
- [x] 4.2 `src/lib/data.ts` 派生函数对空清单返回无数据；四页（首页/战报/年份/卡片）区块显示「LLM 抽取尚未运行」与运行命令，移除全部正则模式措辞；指数图仅行情线。
- [x] 4.3 空数据构建 + 浏览器验证：首页统计卡、时间线、点位层、名场面、分享、战报与 sparkline 均呈空状态且无 console 错误。

## 5. 金标与评测工具链

- [x] 5.1 `scripts/gold-sample.ts`：按月份规模、转录长度、标题形态分层抽 30–50 视频，生成 `data/gold/index.json` 与逐视频标注模板；运行一次产出清单。
- [x] 5.2 `scripts/eval-gold.ts` + `npm run eval`：claim 级 P/R（偏移重叠 ≥50% 对齐）、方向/标的/点位/isRecap 混淆矩阵、漏抽与幻觉双向清单；对空数据可运行；单测覆盖对齐与指标计算。
- [x] 5.3 全量门槛预检：gold 目录无已完成标注时试点/全量命令输出阻断提示；`data/gold/README.md` 说明标注格式与完成标准（人工标注本身由维护者执行）。

## 6. 文档与验收

- [x] 6.1 更新 AGENTS.md（管线描述、失败语义、状态）、README.md 抽取章节与 `openspec/config.yaml` context 中"正则召回 + LLM 精抽"表述。
- [x] 6.2 验收全绿：`npm test`、`npx tsc --noEmit`、`pnpm build`；`data/changelog.json` 追加迁移记录。
