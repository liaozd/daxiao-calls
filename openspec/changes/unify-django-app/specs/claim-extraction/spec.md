# Spec Delta

## MODIFIED Requirements

### Requirement: 失败与未配置语义

LLM 凭据未配置时抽取管线 MUST 报错退出且 MUST NOT 产出或覆盖任何发布数据；单视频抽取失败时该视频 MUST NOT 写入缓存并在下次运行自动重试；MUST NOT 生成正则降级数据。

#### Scenario: 无凭据运行更新

- **WHEN** 未配置 LLM 环境变量时运行更新命令
- **THEN** 管线以明确错误终止，已发布的观点数据保持不变

#### Scenario: 单视频失败

- **WHEN** 某视频 LLM 调用或解析失败
- **THEN** 该 BV 不标记完成，下次管线运行自动重抽该视频
