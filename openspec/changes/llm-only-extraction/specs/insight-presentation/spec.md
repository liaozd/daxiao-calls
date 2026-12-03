# insight-presentation Delta Spec

## ADDED Requirements

### Requirement: 抽取未运行的空状态

发布数据为空时，各页面统计与内容区块 SHALL 显示「LLM 抽取尚未运行」及运行方式说明，MUST NOT 出现正则模式相关措辞（如"正则召回模式""原始候选"）；指数图 SHALL 仍展示行情曲线，其余区块显示无数据状态。

#### Scenario: 实跑前访问首页

- **WHEN** 站点已发布但 `calls.json` 为空清单
- **THEN** 统计卡、时间线、点位层、名场面、分享入口均显示抽取未运行引导，指数曲线正常渲染

#### Scenario: 年度战报空状态

- **WHEN** 没有任何年度观点数据
- **THEN** 战报页显示数据未生成引导与运行命令，而不是 0% 或清零的命中率
