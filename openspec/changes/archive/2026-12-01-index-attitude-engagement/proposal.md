# Proposal: index-attitude-engagement

## Why

首页指数图当前只有裸线：散点层仅画「已确认语义预测」，而正则降级模式下确认数为 0。但原始引语中 1190/3904 条直接含「NNNN点」式点位宣称（2132点、4572点……），恰是最可验证的一类喊话；方向字段在正则模式下全为「中性」，真实态度需等 LLM 重抽。站点同时缺少更新节奏、名场面、分享与更新记录等传播性内容。本次在不引入运行时 API 的前提下，把「态度 + 点位」挂上指数图，并补齐参与度功能，统一深色金主题视觉。

## What Changes

- 点位宣称层：从逐字引语正则提取提及点位，在指数图上以独立金色菱形层画在 (日期, 提及点位)，tooltip 展示原文、点位与触及状态。
- 点位触及/告破验证：计算宣称后 30/90/365 个交易日内收盘是否首次触及该点位，窗口不足标「尚未到期」；结果只作点位层参考，不计入正式方向命中率。
- 启发式态度：关键词词典对引语打 看多/看空/中性 启发式标签，独立字段存储、UI 显式标注「启发式」，不进入正式统计；LLM 确认方向存在时一律优先。
- 月度情绪条：按启发式态度堆叠的月度柱状图，附样本数与口径说明。
- 态度与后续走势散点：x=预测日收盘、y=其后 90 个交易日收益，按态度着色，未成熟窗口不画。
- 名场面回顾：钻石底/婴儿底/地球顶等名底名顶词典给原文打标签，展示词条、次数、首末提及与示例引语 + BV 链接。
- 更新节奏：按月去重视频数柱状图。
- 年度战报启发式参考：每年卡片内嵌月度启发式命中率 sparkline（内联 SVG），标注启发式、与确认统计分离。
- 分享图导出：时间线卡片按钮，客户端 canvas 生成 PNG（原文、日期、标题、态度/点位、站名、像素头像与免责声明），零运行时外部请求。
- 数据更新 changelog：管线每次更新追加一条（日期、视频数、条目数、确认数、指数更新时间），首页关于区展示最近记录。
- 视觉统一：新增区块复用站点深色金主题卡片样式，窄屏无横向溢出。

## Capabilities

### New Capabilities

- `point-claim-tracking`: 从逐字引语提取点位宣称并在指数图叠加独立点位层，按交易日口径验证触及/告破。
- `heuristic-attitude`: 关键词启发式态度标签及其情绪条、态度-收益散点展示，与正式统计隔离且 LLM 优先。
- `site-extras`: 名场面回顾、更新节奏、分享图导出、数据更新 changelog 与视觉统一要求。

### Modified Capabilities

- `insight-presentation`: 年度战报允许展示启发式参考 sparkline，但必须标注启发式并与确认统计分离。

## Impact

- 受影响代码：新增 `scripts/point-claims.ts`、`scripts/heuristic.ts`、`scripts/famous-terms.ts` 及对应测试；`src/lib/data.ts`、`src/components/IndexChart.astro`、`src/components/ExtraCharts.astro`（新）、`src/pages/index.astro`、`src/pages/report/index.astro`、`scripts/extract.ts`（changelog 追加）。
- 数据契约：`data/calls.json` 不新增字段（点位/启发式态度在站点构建期纯函数计算）；新增 `data/changelog.json`。
- 依赖：不新增 npm 依赖；分享图为手写 canvas，sparkline 为内联 SVG。
- 不在本次范围：运行时行情/API、LLM 重抽本身、板块雷达、评论/登录、卡片页路由扩展。
