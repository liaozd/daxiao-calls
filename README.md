# 大霄市场预测追踪 (daxiao-calls)

从 [lidaxiao-transcripts](https://github.com/liaozd/lidaxiao-transcripts)（每日更新的
李大霄视频口播转录）自动抽取可验证的市场预测，附上证指数走势验证的**纯静态站点**。
部署于腾讯 EdgeOne Pages，无后端、无数据库，运行时零外部请求。

![screenshot](https://github.com/liaozd/daxiao-calls/raw/main/docs/screenshot.png)

## 在线访问

部署后填入 EdgeOne 默认域名（`*.edgeone.app`，免备案）。绑定自定义域名需 ICP 备案。

## 站点内容

- **首屏大图**：上证指数 2019→今 折线，市场预测按日期标注（红=看多、绿=看空，
  国内红涨绿跌约定），点击标注点弹出详情卡片（原文摘录、预测日收盘、30/90 交易日
  涨跌幅、B 站原视频链接）
- **预测时间线**：候选预测卡片流，按年/类型筛选
- **点位追踪表**：预测日收盘与 30/90 交易日涨跌幅
- **年度战报**：按透明口径汇总年度语义观点、方向分布、验证结果与代表案例
- **可验证观点卡**：为已确认语义观点生成独立静态页，包含原文、条件、验证状态和 BV 链接
- **关于**：数据来源、AI 字幕声明、免责声明、开源协议

## 数据管线

公开仓库只消费已经提交的数据，不包含爬虫、cookies 或自动联网采集步骤：

```bash
npm run update
```

流程：增量抽取（正则召回 → LLM 语义精抽 → 原文/归属/置信度校验）→ 读取
`data/index.json` → 生成 `data/*.json` 与年度事实 → 自动 commit + push →
EdgeOne Pages 自动构建上线。

维护者先在私有仓库完成采集：B 站转写写入 `data/transcripts/`，上证指数日线写入
`data/index.json`；提交数据后再运行上述公开管线。公开贡献者不需要私有爬虫或登录凭据。

- LLM 结果必须通过逐字引用、说话人归属、枚举和置信度校验；低置信度或归属不明的结果进入
  本地复核队列，不进入公开统计或观点卡。
- 缓存键包含 BV、转录哈希、Prompt/Schema 版本和模型版本；升级抽取规则后会自动重抽受影响视频。
- 视频标题、发布日期和时长从转录元数据按 BV 关联到观点，不调用 LLM，也不改变原文。
- 无 LLM 密钥时自动降级为仅正则召回（页面上会标注"正则召回模式"），
  配置 `.env` 后重跑 `npm run update -- --force` 即可升级为语义抽取。
- `--no-commit` / `--no-push` 用于本地预览，不触发部署。

```bash
cp .env.example .env   # 填 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL（OpenAI 兼容接口）
```

## 本地开发

在项目根目录执行：

```bash
npm install       # 首次运行或依赖变化时执行
npm run dev       # http://localhost:4321
```

仓库已包含生成的 `data/*.json`，因此浏览站点不需要配置 `.env`，也不需要先运行
数据管线。只有调用 LLM 重新抽取观点时，才需要配置 `.env`。

常用命令：

```bash
npm run build     # 构建静态网站，产物 dist/
npm run preview   # 预览构建产物，默认 http://localhost:4321
npm test          # 抽取、缓存、验证与年度统计夹具测试
npm run insights   # 仅从现有 calls/index 数据重建 data/insights.json
```

如需让开发服务在关闭当前终端后继续运行，可后台启动：

```bash
nohup npm run dev -- --host 127.0.0.1 > /tmp/daxiao-calls-dev.log 2>&1 &
```

访问 http://127.0.0.1:4321/ ，日志位于 `/tmp/daxiao-calls-dev.log`。前台运行时按
`Ctrl+C` 停止；后台运行时先执行 `lsof -ti:4321 | xargs kill` 停止服务。

## 部署（EdgeOne Pages）

1. 控制台创建 Pages 项目，绑定 GitHub 仓库 `liaozd/daxiao-calls`
2. 框架预设置选 Astro，构建命令 `npm run build`，产物目录 `dist`
3. push 即自动部署；数据更新由 `npm run update` 的 push 触发，无需人工干预

## 开源协议

- 代码：[MIT](./LICENSE)
- 转录衍生数据（`data/*.json`）：[CC BY-NC-SA 4.0](./DATA-LICENSE.md)

## 免责声明

本站内容为对公开视频言论的自动摘录与统计，AI 字幕与自动抽取可能有误，
引用请以 B 站原视频为准。所有内容仅为信息整理与记录，**不构成任何投资建议**。
股市有风险，投资需谨慎。
