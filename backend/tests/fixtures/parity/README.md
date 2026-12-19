# 对齐夹具（parity fixtures）

unify-django-app 变更的等价证据。Python 移植（`apps/claims`）必须与本目录的
TS 参考输出**逐项相等**；Astro 参考渲染在 `render/`，截图在仓库根
`docs/migration-reference/`。

## 布局

- `dataset/` —— 合成输入：`index.json`（行情）、`calls.json`（观点）、
  `meta.json`、`transcripts/*.md`（月度转录，含超长转录与周六发布视频）、
  `gold/`（金标抽样与两份已完成标注）。由 `scripts/migration/make-dataset.ts`
  生成（种子 20261211，两次运行逐字节相同）。
- `expected/` —— TS 纯函数的参考输出（切块、指纹、对齐、校验、关系回填、
  行情验证、点位触及、点位层、启发式、名场面、年度统计、页面载荷、金标抽样、
  评测报告）。由 `scripts/migration/make-golden.ts` 生成。
- `render/` —— Astro 四类页面的参考渲染（任务 1.3），含空态与有数据两套。

## 关键锚点

- 舍入平局：2024-06-03 收盘钉在 4000，+30 交易日 4010、+90 交易日 4050，
  涨幅恰为 0.25% / 1.25%。TS `toFixed` 平局取较大值 → 0.3 / 1.3；
  Python 的 `round` 是银行家舍入 → 0.2 / 1.2。`verification.json` 里
  BV1par000004 的 d30/d90 就是这两个值，是移植成败的第一道红线。
- 非交易日宣称：BV1par000005 发布于周六 2024-06-15，`closeAtCall` 取其后
  第一个交易日（周一）收盘 3473.17。
- 点位层排除项：6124（isRecap）与 45000（越界）不在 `point_layer.json`。
- 超长转录 8837 字 > 8000，`chunking.json` 必须有 ≥2 块。

## 再生成

TS 删除后本目录**不可再生成**——它是旧实现留在仓库里的最后证词。
生成命令（删除前有效）：

```bash
node_modules/.bin/tsx scripts/migration/make-dataset.ts   # dataset/
node_modules/.bin/tsx scripts/migration/make-golden.ts    # expected/ + dataset/gold 标注
node_modules/.bin/tsx scripts/migration/make-reference.ts # render/（task 1.3）
```

夹具一经提交即冻结；Python 侧测试失败时先怀疑移植，再怀疑夹具。

2026-12-19 文案勘误：`render/empty.json` 与 `render/with-data.json` 的“关于数据”
快照移除了已从 Django 页面文案中删除的“（正则召回已退役）”。这是纯文案同步，
不是重新生成；其余 Astro 历史渲染与内嵌 payload 保持不变。
