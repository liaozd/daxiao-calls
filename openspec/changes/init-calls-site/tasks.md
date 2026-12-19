# tasks: init-calls-site

## 1. 脚手架

- [x] 1.1 初始化 Astro + TypeScript 项目（pnpm，最小模板），
      `npm run dev` / `npm run build` 可用
- [x] 1.2 接入 Tailwind CSS v4（`@tailwindcss/vite`）与 ECharts（按需注册）
- [x] 1.3 建目录：`scripts/`、`data/`（含 .gitkeep 与 .gitignore 规则）、`src/lib`
- [x] 1.4 `.gitignore`：`node_modules/`、`dist/`、`.env`、`data/manifest.jsonl`、
      `data/extracted/`、`.DS_Store`
- [x] 1.5 `.env.example`：`TRANSCRIPTS_DIR`/`LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`
- [x] 1.6 LICENSE（MIT）+ 数据协议声明文件（CC BY-NC-SA 4.0）

## 2. 数据管线

- [x] 2.1 `parse-md.ts`：解析月份文件的 frontmatter 与每视频分节
      （BV/发布日期/时长/字幕源/正文），输出统一 VideoRecord
- [x] 2.2 `regex-recall.ts`：召回词库 + `\d+点` 点位正则，候选句 ±80 字窗口
- [x] 2.3 `llm-extract.ts`：OpenAI 兼容客户端（env 配置），JSON 边界模式，
      few-shot 边界例（预警≠做多），confidence<0.6 丢弃
- [x] 2.4 `extract.ts` 编排：按 BV 增量（manifest.jsonl 记账），
      单视频结果缓存 `data/extracted/<bv>.json`，聚合产出 `data/calls.json`；
      无密钥/LLM 失败 → 降级为仅正则结果（meta 标 `llmUsed:false`）
- [x] 2.5 `fetch-index.py`：akshare `sh000001` 日线，重试 3 次，
      失败保留旧 data/index.json，退出码非 0
- [x] 2.6 `update.ts`：`npm run update` 入口，串起 2.4→2.5→meta 生成→
      git commit（`data: 更新至 YYYY-MM-DD`）+ push；幂等；
      `--no-push`/`--no-commit` 本地预览模式

## 3. 站点页面

- [x] 3.1 全局布局与主题（暗色金融终端风，红涨绿跌 tokens，
      tabular-nums，中文系统字体栈 + Noto Serif SC 金句衬线）
- [x] 3.2 首屏大图：上证全历史 + 喊单标注点（按 direction 红绿着色），
      tooltip/点击卡片（原文/当日收盘/30/90 天 Δ/BV 链接/可能有误提示），
      dataZoom 缩放；无指数数据时占位提示
- [x] 3.3 时间线板块：倒序卡片流，按年/类型筛选（纯前端），
      日期分组排版节奏，direction 徽标，reason 小字
- [x] 3.4 Islands 按需加载：图表 island 仅首屏，时间线/筛选为轻脚本
- [x] 3.5 点位追踪表：日期/摘录/当日收盘/30/90 天 Δ（红绿着色）/验证状态
      （尚未到期/已验证）
- [x] 3.6 关于板块：数据来源、AI 字幕可能有误声明、非投资建议免责声明、
      双协议说明（代码 MIT，数据 CC BY-NC-SA 4.0）、GitHub 仓库链接
- [x] 3.7 移动端适配与排版节奏打磨（单列时间线、图表 touch dataZoom）

## 4. 静态与部署

- [x] 4.1 验证零外部请求：构建产物无外链资源（字体/JS 全自托管），
      页面唯一外链是用户点击的 BV 外链，无第三方字体/CDN 请求
- [x] 4.2 README：项目说明、日更流程、部署步骤（EdgeOne Pages 绑定 GitHub）、
      数据/代码双协议、免责声明
- [x] 4.3 EdgeOne Pages 接入：绑定 GitHub repo，Astro preset，（**已作废 2026-12-12**：EdgeOne 部署随 unify-django-app 归一退役，部署改由单节点 Docker 承担，见其 specs/single-app-deployment）
      构建命令 `npm run build`，产物 `dist/`，验证默认域名可访问
- [x] 4.4 首次数据灌入：`npm run update` 全量跑通（--force 可选），
      抽查 10 条 calls.json 的 BV 链接与原文一致性

## 5. 收尾

- [x] 5.1 更新 AGENTS.md（技术栈已落地，补 build/data 命令）
- [x] 5.2 `openspec/` 与代码首次 commit
- [ ] 5.3 用真实数据验收三个板块 + Lighthouse 移动端 ≥85 分
