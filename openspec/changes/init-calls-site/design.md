# design: init-calls-site

## 架构总览

```
../lidaxiao-transcripts/*.md (只读)
        │ ① parse-md.ts        解析 frontmatter + 每视频分节
        ▼
scripts/pipeline (Node, 每日本地跑)
  ② regex-recall.ts  正则召回候选句（±80字窗口）
  ③ llm-extract.ts   LLM 精抽（OpenAI 兼容, env 配置）
  ④ index.py         akshare sh000001 日线 (Python)
        ▼
data/calls.json / index.json / meta.json   ← 发布数据, 入库
data/manifest.jsonl / extracted/<bv>.json  ← 运行缓存, 不入库
        ▼
Astro 静态构建 (EdgeOne Pages, 零密钥)
  src/pages/index.astro 首屏大图 + 时间线 + 点位追踪 + 关于
        ▼
EdgeOne Pages 默认域名 edgeone.app 上线
```

## 关键取舍

- **data/ 入库**：EdgeOne 构建环境无 Python/密钥，让站点构建只依赖仓库内容。
  代价是 data JSON 进 git（每月约几百 KB，可接受）。
- **LLM 只处理正则召回的候选句**（含点位模式的句子），token 省一个量级；
  manifest 按 BV 记账实现增量，`--force` 可全量重跑。
- **降级链**：无密钥/LLM 失败 → 只出正则结果（标记 `llm_used:false`）；
  指数接口失败 → 保留上次 index.json。日更命令永不因外部服务失败而失败。

## 目录结构

```
scripts/            抽取与指数管线 (TypeScript, tsx 运行)
  parse-md.ts / regex-recall.ts / llm-extract.ts / extract.ts / update.ts
  fetch-index.py    akshare 指数 (uv run, 独立 Python)
data/
  calls.json / index.json / meta.json   入库
  manifest.jsonl / extracted/           不入库 (.gitignore)
src/
  pages/index.astro     单页: 大图/时间线/点位追踪/关于
  components/           CallCard / IndexChart / PointsTable / About
  styles/               Tailwind v4 + 主题 tokens
  lib/                  类型与数据加载
```

## 数据 schema

```jsonc
// data/calls.json
{ "generatedAt": "...", "calls": [ {
  "bv": "BV1xx", "date": "2025-10-31", "quote": "…（≤120字摘录）",
  "context": "…", "type": "点位|顶底|口号|板块观点",
  "indexLevel": 4000, "direction": "看多|看空|中性",
  "confidence": 0.9, "reason": "LLM 分类理由"
} ] }

// data/index.json  [{ date, open, high, low, close }]  升序
// data/meta.json   { generatedAt, coverage, llmUsed, indexUpdatedAt }
```

## 抽取策略细节

- **召回词库**：地球顶/婴儿底/钻石底/政策底/历史底/大顶/大底/牛市/熊市/做空/
  做好人/好股票/得好报 + 点位正则 `\d+点`。命中即候选，窗口 ±80 字。
- **LLM prompt 要点**：任务=判断候选句是否含可验证的市场观点并结构化；
  few-shot 含"不要追高到地球顶"（预警≠做多）这类边界例；
  输出 JSON 数组；temperature 0。
- **点位验证计算**：喊单日→指数数组二分查找当日收盘，取之后第 30/90 个交易日
  close 与喊单日 close 对比得出涨跌幅；不足窗口时状态为"尚未到期"。
  全过程在站点构建期用 data/index.json 计算，无需任何运行时请求。

## 站点技术要点

- Astro 静态输出，`data/*.json` 在构建期读入；ECharts 按需注册
  （LineChart, MarkPointComponent, MarkLineComponent, DataZoom, Tooltip）。
- 大图默认显示全历史，dataZoom 内置缩放；标注点 hover/点击交互。
- Tailwind v4 `@theme` 定义暗色 tokens；红涨绿跌色板
  `--color-up: #f5222d; --color-down: #16a34a;`（国内约定，写进 tokens 注释）。
- 移动端：时间线单列，图表 touch 支持原生 dataZoom。

## 风险与对策

| 风险 | 对策 |
|---|---|
| ASR 数字听错（如"4000点"实为口语含糊） | quote 逐字保留 + confidence + BV 链接验证；页面声明 |
| LLM 误分类（预警当喊单） | few-shot 边界例 + reason 字段 + confidence 阈值 0.6 |
| akshare 接口变动 | 脚本重试 3 次 + 失败保留旧数据 + 退出码提醒 |
| EdgeOne 免费额度 | 站点轻量（ECharts 按需注册），总量远低于 5GB |
| 密钥泄漏 | .env 不入库 + .gitignore 先行 + 意外泄漏即吊销 |
