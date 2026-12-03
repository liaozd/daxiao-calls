# insight-presentation Delta Specification

## Purpose

在年度战报中引入启发式参考指标的展示边界：允许展示但必须标注启发式、与确认统计分离。

## ADDED Requirements

### Requirement: 启发式参考指标隔离

年度战报 MAY 为每年展示启发式口径的月度命中率 sparkline 与样本数；该展示 MUST 标注「启发式」，MUST NOT 与确认统计混排或合计，某年无成熟启发式样本时 MUST 显示无数据而不是 0%。

#### Scenario: 某年有成熟启发式样本

- **WHEN** 某年存在启发式方向非中性且 90 日窗口成熟的观点
- **THEN** 该年卡片展示月度启发式命中率 sparkline、样本数与「启发式」标注

#### Scenario: 某年无成熟样本

- **WHEN** 某年没有 90 日窗口成熟的启发式样本
- **THEN** 该年卡片显示无数据说明，不展示 sparkline 或 0%
