# Spec Delta

## MODIFIED Requirements

### Requirement: 评测命令与指标

评测命令 SHALL 将当前抽取结果与金标对齐（同 BV 内按原文位置重叠判定），输出 claim 级精确率与召回率，以及方向、标的、点位、回顾标记的字段级混淆矩阵；评测 MUST 不依赖 LLM 凭据即可运行。

#### Scenario: 评估 Prompt 变更

- **WHEN** 抽取 Prompt 版本升级后完成试点抽取
- **THEN** 维护者运行评测对比各字段指标变化

#### Scenario: 无数据运行

- **WHEN** 抽取结果为空
- **THEN** 评测输出召回率 0 与工具链正常的报告，而不是报错
