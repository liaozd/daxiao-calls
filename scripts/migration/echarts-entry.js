// ECharts 按需包入口（unify-django-app task 5.4）。
// 产物 backend/static/js/echarts.min.js 入库；重建方式见 backend/static/js/README.md。
// 迁移期用仓库内现成的 esbuild 一次性构建；升级 ECharts 时需要临时的 Node 环境。
import * as echarts from "echarts/core";
import { LineChart, ScatterChart, BarChart } from "echarts/charts";
import {
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  LegendComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

echarts.use([
  LineChart,
  ScatterChart,
  BarChart,
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  LegendComponent,
  CanvasRenderer,
]);
window.echarts = echarts;
