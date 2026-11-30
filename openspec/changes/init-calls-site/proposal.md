# Proposal: init-calls-site

## Why

数据仓库 `lidaxiao-transcripts`（开源、每日 push）已积累 2022-05 → 2026-11 共 47 个月、
约 1600+ 条视频口播文本。素材密度已验证：`做好人`×713、`好股票`×2737、`牛市`×1150、
`4000点`×621、`地球顶`×120 —— 足够支撑一个"喊单追踪"产品：把口播里的市场观点变成
**可浏览、可溯源、可验证**的时间线。李大霄喊单是 A 股独特的文化现象，纯静态站零成本运营，
EdgeOne Pages 免费额度（≤5GB）绰绰有余。

## What Changes

- 新建 **Astro + TypeScript + Tailwind CSS v4 + ECharts** 静态站点（暗色金融终端风，
  红涨绿跌），三大板块：喊单标注大图（首屏杀手图）、金句/喊单时间线、点位追踪表。
- 新增**抽取管线** `scripts/`：正则召回候选句 → LLM 语义精抽（provider 无关，
  OpenAI 兼容接口，默认百炼 qwen-flash 级）→ 按 BV 增量缓存 → `data/*.json`。
- 新增**指数管线**：akshare 拉 `sh000001` 日线 → `data/index.json`，用于喊单验证叠加。
- 部署到 **EdgeOne Pages**：绑定 GitHub，push 自动构建；密钥只在本机 `.env`，不入库。

## Impact

- **Affected specs**: 新增 `data-pipeline`、`calls-site`、`deploy` 三个能力规格
- **Affected code**: 仓库从零搭建：`src/`（站点）、`scripts/`（管线）、`data/`（生成物，入库）
  — `data/` 入库是 EdgeOne 构建环境无需 Python/LLM 密钥就能构建的关键设计

## Out of Scope（一期不做）

- 跨仓库 CI 自动化（transcripts push 自动触发抽取）—— 每日手动跑一条命令已够用
- 评论、登录、搜索、多语言
- ICP 备案域名绑定（先用默认 `edgeone.app` 域名）
- 实时行情接入
- 全量历史数据回填式 LLM 抽取可分批执行，不阻塞上线

## 数据来源与合规

- 数据源仓库只读，不修改。页面明示"AI 字幕自动抽取，可能有误" + 非投资建议免责声明。
- 引用为短摘录 + 溯源链接（BV+日期），数据 CC BY-NC-SA 4.0，代码 MIT。
