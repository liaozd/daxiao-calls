# Proposal: site-polish

## Why

对首页、年度战报、年报详情、观点卡四个页面做了截图走查（桌面 1440 / 移动 390），
发现三类问题：

1. **空状态是访客看到的全部**。LLM 抽取尚未运行，`calls.json` 为 0 条。页面却照常
   输出筛选器、空表头和连续四个 dashed 空框，统计卡显示 0 / 0 / 0，首屏还有一条
   金色横幅写着「配置 .env（LLM_BASE_URL / LLM_API_KEY / LLM_MODEL）后运行
   npm run update」。这是维护者内部信息，不该出现在访客首屏。
2. **移动端导航损坏**。390px 下五个导航链接被挤成竖排断字（时间/线、年/度、关/于），
   统计卡里的日期折成两行。
3. **视觉层次平**。所有板块共用同一种卡片和标题字号；折线偏暗发灰；dataZoom 滑块
   是 ECharts 默认的浅灰色，在暗色主题里很突兀。四个页面各自复制一份 header，
   容器宽度还不一致（首页 6xl，其余 5xl / 3xl）。

## What Changes

- 新增共享布局 `BaseLayout.astro`：统一的 head、header、移动端汉堡菜单、页脚。
- 空状态重构：没有数据的板块不渲染，页面收缩为「指数大图 + 数据规模 + 关于」；
  开发者提示降到页脚小字。
- 首屏改为深色专业行情风：标题 + 一行式统计条 + 图表占满首屏高度。
- 设计 token 扩充：字阶、间距变量、统一的 pill 徽标。
- 图表美化：折线提亮并加渐变面积填充，dataZoom 换暗色主题。
- 轻量动效：折线描线、统计数字滚动、板块进入视口淡入。只用 CSS 和原生 JS，不引库。
- 年度战报、年报详情、观点卡三页迁到 `BaseLayout`，复用同一套 token。

## Impact

- **Affected specs**：新增 `site-shell`；修改 `site-extras` 的「视觉统一」
- **Affected code**：`src/pages/index.astro`、`src/pages/report/*.astro`、
  `src/pages/cards/[id].astro`、`src/styles/global.css`、`src/components/*.astro`，
  新增 `src/layouts/BaseLayout.astro`
- 不改动数据管线、`data/*.json` 的 schema 和抽取逻辑

## Out of Scope

- 名场面词典改为直接扫描转录（那是数据管线改动；目前它依赖 `CALLS`，
  空状态下随其他板块一起隐藏）
- 换图表库或引入前端框架
- 字体文件自托管（继续用系统字体栈）
- Lighthouse 基线采集与性能预算调整

## 验证方式

数据为空时无法看到「有数据」状态的视觉。实现后临时灌一份小样数据做本地预览验收，
验收完清除，不提交。
