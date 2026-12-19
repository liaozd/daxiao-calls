# 前端脚本资产

- `echarts.min.js`：按需注册的自定义包（折线 / 散点 / 柱状 + 网格 / 提示 /
  缩放 / 图例 / Canvas 渲染），暴露 `window.echarts`。ECharts 5.6.0，
  Apache-2.0 许可证随上游分发（https://github.com/apache/echarts）。
- `home.js` / `shell.js`：原生 ES 模块，不经转译，源文件即发布文件。

## 重建 echarts.min.js（需要临时 Node 环境）

```bash
# 在仓库根（echarts 解析自根 node_modules；迁移期用现成 esbuild）
node node_modules/.pnpm/esbuild@0.25.12/node_modules/esbuild/bin/esbuild \
  --bundle scripts/migration/echarts-entry.js \
  --outfile=backend/static/js/echarts.min.js \
  --minify --format=iife \
  --banner:js="/*! ECharts 5.6.0 (Apache-2.0) — 按需打包，见 backend/static/js/README.md */"
```

产物入库；服务器与镜像构建都不需要 Node。
