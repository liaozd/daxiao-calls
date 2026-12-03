# 金标标注集（gold set）

LLM-only 抽取管线没有正则基线，本目录的人工标注是召回下限的唯一兜底。
**全量重抽前必须完成本目录标注并通过 `npm run eval`**（`npm run update` 会强制此门槛，试点用 `npm run extract -- --limit 150` 不受限）。

## 文件

- `index.json`：分层抽样清单（高频月 / 低频月 / 长转录 / 访谈型 / 轮询补齐），由 `npm run gold` 生成。
- `transcripts/<BV>.txt`：对应视频的规范化转录纯文本，标注时以此为准。
- `templates/<BV>.json`：标注模板；重跑 `npm run gold` 不会覆盖已编辑的模板。

## 标注方法

编辑 `templates/<BV>.json`：

1. 通读 `transcripts/<BV>.txt`，列出其中**李大霄本人**表达的全部可验证市场观点、点位宣称与口号（提问、转述、回顾他人观点不算）。
2. 每条 claim 填写：
   - `quote`：**逐字复制**转录原文片段（不要改字、不要加标点，评测靠它定位）
   - `subject`：`上证指数` / `A股大盘` / `港股` / `板块` / `个股` / `其他` / `未知`
   - `direction`：`看多` / `看空` / `中性`（预警"不要追高到地球顶"= 看空）
   - `indexLevel`：针对的上证点位数字，无则 `null`
   - `isRecap`：`true` = 只是回顾历史行情/旧观点；`false` = 本视频新表达
   - `condition`：原文限制条件（如"如果跌破4000点"），无则 `null`
   - `note`：可选，边界判断说明
3. 完成后把该文件 `"annotated": false` 改为 `true`。

## 验收

- `npm run eval`：输出 claim 级 precision/recall、方向/标的/点位/回顾字段准确率，写入 `../eval-report.json`。
- 提示"金标引用无法对齐到转录"= `quote` 不是逐字原文，需修正标注。
