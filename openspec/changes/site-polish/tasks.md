# tasks: site-polish

## 1. 设计 token 与布局外壳

- [x] 1.1 `global.css`：扩充字阶、间距刻度、`--color-line`；新增 `.pill*`、`.reveal`、
      `.js-only`、`prefers-reduced-motion` 规则
- [x] 1.2 新建 `src/layouts/BaseLayout.astro`：head、header、移动端菜单按钮、
      当前 section 高亮、页脚与 `footnote` slot、`html.js` 内联脚本
- [x] 1.3 全局动效脚本（放在布局里）：`IntersectionObserver` 驱动的 `.reveal` 淡入
      与 `[data-count]` 数字滚动

## 2. 图表

- [x] 2.1 `IndexChart.astro`：折线换 `--color-line`、加渐变 `areaStyle`、
      dataZoom 暗色配色、轴线标签统一
- [x] 2.2 `IndexChart.astro`：入场描线动画（ECharts 自带裁剪动画，标注点延后出现），
      尊重 reduced-motion；容器高度改为跟随父元素
- [x] 2.3 `ExtraCharts.astro`：轴线、标签、tooltip 配色与 hero 图统一；
      计数柱状图纵轴取整

## 3. 首页

- [x] 3.1 迁到 `BaseLayout`，首屏改为「标题 + 统计条 + 图表」占满一个视口高度
- [x] 3.2 空状态收缩：`hasCalls` / `hasTerms` 控制板块与导航项的输出；
      统计条按数据拼数组；正文空状态改为一句访客向说明
- [x] 3.3 开发者指引移到页脚 footnote；首屏横幅删除
- [x] 3.4 时间线卡片模板（`cardHTML` / `groupHTML`）换用 pill 类；
      筛选器与表格样式对齐 token；修复时间线「最新在前」取到了最旧记录的排序问题
- [x] 3.5 关于数据区块、更新记录、名场面卡片套用新的字阶与间距；
      禁用 JS 时图表区与时间线显示提示

## 4. 其他页面

- [x] 4.1 `report/index.astro` 迁到 `BaseLayout`，空状态文案改为访客向
- [x] 4.2 `report/[year].astro` 迁到 `BaseLayout`，方向/类型徽标换 pill，
      统计卡与案例卡套用 token
- [x] 4.3 `cards/[id].astro` 迁到 `BaseLayout`（透传 og 标签），徽标换 pill

## 5. 验证

- [x] 5.1 `npx tsc --noEmit`、`pnpm build`、`npm test` 通过
- [x] 5.2 空数据状态：桌面 1440 与移动 390 截图，确认无筛选器、无空表头、
      首屏无开发者文案、导航不断字、日期不折行
- [x] 5.3 小样数据（37 条）下截图：时间线、点位表、图表区、年报列表、观点卡
      渲染正常且样式一致。样例经 `SITE_DATA_DIR` + `--outDir` 放在临时目录，
      不碰仓库的 `data/`
- [x] 5.4 用 Chrome DevTools 协议模拟 `prefers-reduced-motion` 与禁用 JS，
      采样确认内容直接可见、三种模式行为符合预期
- [x] 5.5 375px 宽度下四类页面（含空数据变体）无横向滚动条
