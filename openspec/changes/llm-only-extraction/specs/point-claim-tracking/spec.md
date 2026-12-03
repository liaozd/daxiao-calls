# point-claim-tracking Delta Spec

## MODIFIED Requirements

### Requirement: 点位提及提取

系统 SHALL 从 LLM 结构化输出获取点位宣称（目标点位 `level`、触及方向 `side`、回顾标记 `isRecap`），MUST NOT 使用正则「NNNN点」提取或收盘比例带过滤；触及/告破验证窗口仍由确定性代码按交易日计算。

#### Scenario: 引语含点位

- **WHEN** LLM 输出一条非回顾观点且带 `level=3000`、`side=向上`
- **THEN** 该点位进入点位层与触及验证

#### Scenario: 引语无点位或数值越界

- **WHEN** 观点不含结构化点位，或 `level` 不在合理指数区间
- **THEN** 该条不进入点位层，原文引用保持不变

#### Scenario: 历史点位回顾

- **WHEN** 观点被标记 `isRecap=true`
- **THEN** 其点位不进入点位层，也不参与触及统计

### Requirement: 指数图点位层

指数图 SHALL 以独立散点层绘制 LLM 抽取的点位宣称，图例与 tooltip MUST 标注来源为「LLM 点位宣称」并显示复核状态（`confirmed`/`needs_review`）；抽取尚未运行时点位层 MUST 为空并遵循空状态展示。

#### Scenario: 查看点位层标记

- **WHEN** 用户悬停点位层标记
- **THEN** 展示原文 `quote`、纠正文本 `corrected`、宣称点位、30/90/365 交易日触及状态和原视频链接

#### Scenario: 无确认预测时

- **WHEN** 点位宣称仅处于 `needs_review` 复核状态
- **THEN** 点位层仍渲染这些标记，并逐条显示复核状态而不是伪装为已确认

#### Scenario: 抽取未运行

- **WHEN** 不存在任何 LLM 抽取结果
- **THEN** 点位层不渲染任何标记，页面显示抽取未运行提示
