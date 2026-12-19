# design: site-polish

## 架构

```
src/layouts/BaseLayout.astro      新增：head + header + 移动菜单 + footer（slot）
src/styles/global.css             token 扩充 + 动效 keyframes + pill/reveal 工具类
src/components/IndexChart.astro   折线提亮、面积填充、暗色 dataZoom、描线动画
src/components/ExtraCharts.astro  轴线/标签取主题色，与 hero 图统一
src/pages/index.astro             空状态收缩 + 首屏重排 + 迁到 BaseLayout
src/pages/report/index.astro      迁到 BaseLayout
src/pages/report/[year].astro     迁到 BaseLayout，徽标换 pill
src/pages/cards/[id].astro        迁到 BaseLayout，徽标换 pill
```

数据层（`src/lib/data.ts`、`scripts/`）不动。

## BaseLayout

Props：`title`、`description`、`ogTitle?`、`ogDescription?`、`wide?`（首页用更宽的容器）。

- 当前 section 高亮：按 `Astro.url.pathname` 推断——`/report` 前缀高亮「年度战报」，
  `/cards` 高亮「时间线」，首页按 path 判断，`#` 锚点不做高亮。
- 移动菜单：原生 `<button aria-expanded>` + 一个 `<div hidden>`，十几行内联脚本切换。
  不用 `<details>`（点击链接后不会自动收起）。
- 页脚：一句话免责声明 + 协议 + 仓库链接。数据为空时在这里附一行小字的维护者指引
  （spec 允许「MAY 放在页脚」）。页脚由 slot `name="footnote"` 接收。

## 空状态

```astro
const hasCalls = CALLS.length > 0;
const hasTerms = terms.length > 0;   // 名场面单独判断
---
{hasCalls && <section id="timeline">…</section>}
{hasCalls && <section id="points">…</section>}
{hasCalls && <ExtraCharts … />}
{hasTerms && <section id="moments">…</section>}
```

导航项也按同样条件输出——数据为空时导航里不出现指向不存在板块的链接。
统计条从「固定四格」改为「按数据拼数组」：

| 指标 | 显示条件 |
|---|---|
| 覆盖视频 | 始终 |
| 指数更新 | 始终 |
| 提取条目 / 已确认预测 | `hasCalls` |

数据为空时正文放一句「观点数据生成中，当前可浏览上证指数走势与数据规模」。

## 视觉系统（token）

在 `@theme` 里扩充，Tailwind v4 会自动生成对应工具类：

```
字阶      --text-hero   clamp(2rem, 5vw, 3.5rem)   页面标题
          --text-section 1.375rem                   板块标题
          --text-card   1rem                        卡片标题
间距      --spacing-section  5rem   板块之间（移动端 3.5rem）
          --spacing-card     1.25rem
折线金    #f2c14e（原 #d4a017 偏暗）
面积渐变  rgba(242,193,78,.28) → 透明
```

`--color-accent` 保持 `#d4a017` 给文字和边框用（深底上对比度够）；折线单独用一个
更亮的 `--color-line`，避免文字金色被提亮后发刺。

**Pill 徽标**：`.pill` 基类 + `.pill-accent` / `.pill-muted` / `.pill-up` / `.pill-down`。
时间线卡片是客户端 `innerHTML` 渲染的，所以 pill 必须是 global.css 里的真实类名，
不能是只在 Astro 模板里生效的 `@apply`。

## 图表

- 折线：`lineStyle.color = #f2c14e`，`areaStyle` 线性渐变，`smooth: 0.2`。
- dataZoom slider：` fillerColor: rgba(242,193,78,.12)`、
  `handleStyle.color: #d4a017`、`dataBackground.lineStyleAreaColor` 用暗色。
- 轴标签统一 `#8b98a5`，分割线 `#1f2833`。
- 标注点（看多红 / 看空绿 / 点位菱形）保持不变。

## 动效

| 动效 | 实现 | reduced-motion |
|---|---|---|
| 折线描线 | ECharts 自带入场动画（折线的裁剪矩形从左向右展开），`animationDuration: 1800`；标注点用 `animationDelay` 等折线画完再出现 | `animation: false`，直接呈现 |
| 数字滚动 | `[data-count]` 元素进入视口后 900ms 内从 0 缓动到目标值 | 直接显示目标值 |
| 板块淡入 | `.reveal` 初始 `opacity:0; translateY(12px)`，进入视口加 `.is-visible` | `@media (prefers-reduced-motion: reduce)` 下取消初始隐藏 |

更新类动画保持 `animationDurationUpdate: 0`，所以缩放、平移没有延迟。

实施时改过一次方案：最初用 dataZoom 窗口 `[0%, end%]` 从 2% 长到 100%，
实际效果是「放大在最左端再缩小」，折线始终横跨整个宽度，与规格「从左到右绘出」
不符，已换成自带的裁剪动画。

**禁用 JS 的安全兜底**：`.reveal` 的初始隐藏只在 `<html class="js">` 下生效，
这个类由布局里的一行内联脚本加上。没有 JS 就没有这个类，内容照常可见。
图表画布这类只有 JS 才有意义的容器加 `.js-only`（`html:not(.js)` 下 `display: none`），
由页面里的 `<noscript>` 提示接替，避免留下一大块空白。

## 首屏

桌面端：`min-height: calc(100vh - header高度)` 的容器，flex 纵向，
标题区和统计条固定高度，图表 `flex: 1`。图表高度从固定 420px 改为跟随容器。
窄屏（`< lg`）回落为纵向堆叠，图表固定 360px。

## 迁移注意

- 三个页面各自的 `<!doctype html>` 外壳删掉，内容放进 `<BaseLayout>`。
- 观点卡页有 `og:title` / `og:description`，布局要透传。
- `cards/[id]` 当前没有任何条目可达（`CALLS` 为空），只能做代码级验证，
  用临时小样数据确认能渲染。

## 验证

1. `npx tsc --noEmit` + `pnpm build`
2. 空数据状态：桌面 1440 / 移动 390 截图，确认无筛选器、无空表头、首屏无开发者文案、
   导航不断字
3. 小样数据：用 `SITE_DATA_DIR` 指向临时目录，`astro build --outDir` 输出到临时目录
   再预览，不碰仓库的 `data/`。年报数据用真实的 `scripts/build-insights.ts` 在该目录
   下生成。确认时间线、点位表、ExtraCharts、年报列表、观点卡都能渲染且样式一致
4. `prefers-reduced-motion` 用 Chrome DevTools 协议模拟并高频采样来判定（折线横向
   跨度、标注点出现时间、统计数字的中间值数量）。应用内浏览器没有媒体模拟接口；
   无头 Chrome 的 `--screenshot` 截图时机不可控，对照两张图逐字节相同，没有区分力。
   注意维护者本机 macOS 开着「减少动态效果」，清空媒体模拟会回落到系统的 reduce，
   所以「正常模式」必须显式模拟 `no-preference`
5. 禁用 JS（DevTools 协议关闭脚本执行）确认静态内容可见且有提示文案
6. 375px 宽度下四类页面（含空数据变体）`scrollWidth === clientWidth`

## 实施中处理的其他问题

- **时间线排序 bug（既有）**：`calls.json` 按日期升序写入，首页却标注「最新在前」并
  直接取 `slice(0, N)`，数据灌入后第一页会是最旧的记录。筛选结果现在先 `.reverse()`。
- **导航高亮**：`match` 与 `href` 都归一化（去尾斜杠）后再比较，调用方写不写尾斜杠
  结果一致。观点卡页高亮所属年份的年报。
- **计数柱状图**：纵轴加 `minInterval: 1`，不再出现 0.5、1.5 这类半格刻度。
- **首屏布局**：统计条放在标题右侧做成 2×2 网格；年报入口只在已有年度数据时显示，
  避免把访客引到一个空页面。
- **首页脚本迁移**：模板重写，筛选 / 分享图 / 弹窗脚本从 git 逐字节拼接过来，
  再做定点修改，没有重新手打。
