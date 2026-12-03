# gold-evaluation Delta Spec

## ADDED Requirements

### Requirement: 金标标注集

系统 SHALL 提供按高频月、低频月、长转录、访谈型分层抽样的 30–50 个视频的待标注清单与标注格式，标注内容含观点边界、引用、标的、方向、点位、回顾标记与条件；金标数据 SHALL 提交入仓库并随 Prompt 版本管理。

#### Scenario: 生成待标注清单

- **WHEN** 维护者运行抽样脚本
- **THEN** `data/gold/` 下生成清单与每视频的空白标注模板，含 BV、日期、标题

### Requirement: 评测命令与指标

`npm run eval` SHALL 将当前抽取结果与金标对齐（同 BV 内按原文位置重叠判定），输出 claim 级精确率与召回率，以及方向、标的、点位、回顾标记的字段级混淆矩阵；评测 MUST 不依赖 LLM 凭据即可运行。

#### Scenario: 评估 Prompt 变更

- **WHEN** 抽取 Prompt 版本升级后完成试点抽取
- **THEN** 维护者运行评测对比各字段指标变化

#### Scenario: 无数据运行

- **WHEN** 抽取结果为空
- **THEN** 评测输出召回率 0 与工具链正常的报告，而不是报错

### Requirement: 全量重抽门槛

金标标注未完成并通过评测链路验证前 MUST NOT 执行全量 LLM 重抽；全量前 SHALL 先以 100–200 视频试点并按金标评估。

#### Scenario: 未标注即全量

- **WHEN** 金标目录中没有已完成的标注文件
- **THEN** 评测/预检命令给出阻断提示并说明完成标注的路径
