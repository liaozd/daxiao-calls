# Tasks

## 1. 规格顺序收敛

- [ ] 1.1 在 `openspec/changes/llm-only-extraction/.openspec.yaml` 标注 `superseded_by: deterministic-baseline`（design D8），并确认 `openspec list` 仍能列出该 change、`openspec validate --change deterministic-baseline` 通过
- [ ] 1.2 逐条核对 `openspec/specs/claim-extraction|point-claim-tracking|insight-presentation|site-extras/spec.md` 中被本 change MODIFIED 的需求名与场景数量（确认未出现 MODIFIED 删场景的情况），差异就地修正 delta

## 2. 数据模型与确定性提及提取

- [ ] 2.1 `scripts/types.ts` 升 `CLAIM_SCHEMA_VERSION=4`，`ExtractionMeta.mode` 增加 `'deterministic'`，`Call` 增加 `flags: { recap, foreign, digitNoise, narration }`；`npx tsc --noEmit` 通过
- [ ] 2.2 `scripts/point-claims.ts` 实现 `extractMentions(video)`：`normalizeTranscript` → `/([3-9]\d{3})\s*点/g` → 区间校验 → `(bv, level)` 首次命中去重 → 逐字 `quote` + offset → flags 与极值词方向；verify: 新增 `point-claims.test.ts` 覆盖越界、去重、数字流、境外、历史锚点、第三人称六类用例并 `npm test` 通过
- [ ] 2.3 对单个已知视频跑提取并人工核对输出（含「李大桥正式宣布地球顶成立」与「大盘成功站上了3300点」两条），把实测 flags 结果写进 `point-claims.test.ts` 的 fixture 断言；verify: `npm test` 通过且 fixture 与实测一致
- [ ] 2.4 `scripts/famous-terms.ts` 适配确定性记录（`termHits` 依赖的 `quote`/标题字段无需改动即复用），verify: `famous-terms.test.ts` 对无 LLM 记录仍能聚合出词条与示例引语

## 3. 准入分层与派生统计口径

- [ ] 3.1 `scripts/verification.ts` 拆出 `isPublishableMention()` 与 `isConfirmedSemanticCall()`，保留 `isPublicSemanticCall` 仅作为后者的历史别名或直接替换全部调用点（不留双写）；verify: `verification.test.ts` 断言「确定性记录可发布但不可进入已确认统计」
- [ ] 3.2 `scripts/insights.ts` 按 design D1 重排统计：头条改为提及数/覆盖视频数/点位链/触及结果，命中率仅计入语义确认记录且无样本时输出 `null` 而非 0；verify: `insights.test.ts` 覆盖「仅确定性数据」场景，断言命中率字段为无数据状态
- [ ] 3.3 `scripts/update.ts` 的 `meta.json` 增加口径字段（提及数、各 flag 命中数、语义确认数），verify: 本地跑一次 `npm run insights` 后 `data/meta.json` 数值与自检输出一致
- [ ] 3.4 实现非阻断自检（对齐率、越界数、去重前后规模、flags 分布），超界时以结构失败退出、缺凭据或缺标注时不失败；verify: 人为构造一条无法定位的引用能让自检阻断，删掉 `.env` 后自检仍通过

## 4. 管线解阻

- [ ] 4.1 `scripts/extract.ts` 改为确定性层无条件产出 + 凭据存在时增量升级，移除无凭据抛错分支；`extractionFingerprint` 对确定性层与升级层分别记账；verify: 无 `.env` 环境跑 `npm run extract -- --limit 20` 能写出记录，`npm test` 通过
- [ ] 4.2 移除 `scripts/update.ts:45` 的 `hasAnnotatedGold` 阻断与 `--skip-gate` 旗标，`scripts/gold-sample.ts:hasAnnotatedGold` 保留供 eval 使用；verify: 在未标注（41 份 `annotated: false`）现状下 `npm run update -- --no-commit --no-push` 完整跑通
- [ ] 4.3 `npm run eval` 在无标注时输出「基线缺失」+ 当前抽取规模并以 0 退出；verify: `npm run eval; echo $?` 返回 0 且 `data/eval-report.json` 写明基线缺失原因
- [ ] 4.4 更新 `update.sh` 的提示文案与 `AGENTS.md` 的 Commands/Status/Conventions（金标门槛已移除、口径改为提及—验证、schema v4），verify: 文档中的每条命令都能原样执行

## 5. 站点口径重排

- [ ] 5.1 `src/lib/data.ts` 与首页统计改用分层准入；头条区块文案改为「点位提及追踪」口径，空态文案去掉「LLM 抽取尚未运行」与维护者命令；verify: `pnpm build` 通过且首页在真实数据下渲染非空内容
- [ ] 5.2 首页/年报命中率区块改为「需语义确认，当前无数据」的可解释留空，启发式区块继续沿用「启发式」标注；verify: `pnpm preview` 后检查无 0% 或清零数字冒充命中率
- [ ] 5.3 点位层 tooltip 与图例统一为「原文提及点位」口径并展示 flags 含义，点击可跳转逐字上下文；verify: 悬停任一点位标记可见引语、offset 定位、30/90/365 触及状态与 BV 链接
- [ ] 5.4 `src/pages/cards/[id].astro` 准入改为确定性提及可生成卡片并展示来源模式；verify: 构建后卡片路由数量等于可发布提及数，打开任一卡片可见原文引用与免责声明
- [ ] 5.5 「更新节奏」改为读取转录清单的按月去重视频数（47 月 / 2709 视频），verify: 页面月总数与 `data/transcripts` 月度文件解析结果一致，不受提及覆盖率影响

## 6. 全量重建与集成验证

- [ ] 6.1 全量重建 `data/calls.json` 并核对规模落在 design Context 表量级（约 800 条唯一提及、591 个视频、76 个点位、名场面 156 命中 / 93 视频），偏离则回到 2.2 调参而非放宽断言
- [ ] 6.2 走完整本地链路 `npm run update -- --no-commit --no-push` → `pnpm build` → `pnpm preview`，逐页核对首页、年报、卡片、图表弹窗四条路径的真实数据表现（含 `prefers-reduced-motion` 双态）
- [ ] 6.3 回归检查：`npm test`、`npx tsc --noEmit`、`pnpm build` 全绿；确认 `data/transcripts/manifest.jsonl` 与其他爬虫状态文件未被本轮任何脚本改动或删除（`git status` 与 `ls` 双验）
- [ ] 6.4 交付发布由维护者本人执行：交接 `./update.sh`（commit → push → EdgeOne 自动构建）命令与预期产物差异说明，不在本会话内执行 push

## Workflow follow-up

- 规格评审通过后按项目要求归档本 change（并注意 1.1 对 `llm-only-extraction` 的取代处理）。
- 将来接入 LLM 凭据时：先 `npm run extract -- --limit 150` 试点、`npm run eval` 记录基线，再放开全量升级；升级 MUST NOT 改变已定位的引用与点位数值。


> **退役记录（2026-12-12，unify-django-app）**：本 change 的实现载体（仓库根
> scripts/ 的 TS 管线与 Astro 构建链）已随归一退役删除，本清单任务彻底失效，
> 不再执行。其目标（确定性层零 API 费用产出观点数据）如需重启，应基于
> backend/ 的 Python 管线另立变更，并复用 `deterministic-baseline` 的规模测算
> （约 800 条去重点位提及 / 591 视频 / 76 点位）作为召回先验。
