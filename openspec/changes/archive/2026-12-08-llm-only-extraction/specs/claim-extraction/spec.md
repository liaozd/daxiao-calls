# claim-extraction Delta Spec

## ADDED Requirements

### Requirement: 全文直抽

系统 SHALL 将每个视频的完整转录连同 BV、日期、标题整篇提交 LLM 抽取观点清单；MUST NOT 以正则或关键词召回作为抽取前置过滤；超长转录 SHALL 按语义块重叠切分送抽并按原文位置合并去重。

#### Scenario: 不含关键词的观点

- **WHEN** 视频里只有"这个位置不能再跌了"这类不含既定词组的表述
- **THEN** 该观点仍应被发现并结构化输出

#### Scenario: 超长转录切块

- **WHEN** 单视频转录超过单次请求长度阈值
- **THEN** 系统按块重叠送抽，合并后同一观点 MUST NOT 重复成多条记录

### Requirement: 失败与未配置语义

LLM 凭据未配置时抽取管线 MUST 报错退出且 MUST NOT 产出或覆盖任何发布数据；单视频抽取失败时该视频 MUST NOT 写入缓存并在下次运行自动重试；MUST NOT 生成正则降级数据。

#### Scenario: 无凭据运行更新

- **WHEN** 未配置 LLM 环境变量时运行 `npm run update`
- **THEN** 管线以明确错误终止，`data/calls.json` 内容保持不变

#### Scenario: 单视频失败

- **WHEN** 某视频 LLM 调用或解析失败
- **THEN** 该 BV 不标记完成，下次管线运行自动重抽该视频

### Requirement: 回顾与改口字段

系统 SHALL 为每条观点输出 `isRecap`（回顾历史而非本视频新判断）；结构化点位 SHALL 含目标点位与触及方向 `side`；重复或改口旧观点时 SHALL 记录对应关系，`canonicalClaimKey` MUST 由代码从标的、点位、方向规范化生成，MUST NOT 由模型手写。

#### Scenario: 回顾历史行情

- **WHEN** 李大霄说"2007 年 6124 点那时候……"
- **THEN** 该条标记 `isRecap=true`，不进入当日观点统计与点位层

#### Scenario: 重提旧观点

- **WHEN** 本人在后续日期再次表达同一宣称
- **THEN** 记录归入同一 canonical key 并标记为重提，可按 key 聚合改口链

## MODIFIED Requirements

### Requirement: 原文引用完整性

系统 SHALL 仅发布能与对应视频转录原文对齐的引用：逐字子串，或编辑距离 ≤3 的模糊对齐（容忍 ASR 同音错字）；模糊对齐条目 MUST 以原文切片存 `quote` 保留逐字溯源，另存纠正文本到 `corrected` 供展示；无法定位的引用 MUST 拒绝并记录原因。

#### Scenario: 引用是原文子串

- **WHEN** LLM 返回的引用完整出现在该视频转录中
- **THEN** 系统保留该引用及其来源信息进入后续校验

#### Scenario: ASR 同音字纠正

- **WHEN** 模型输出"钻石底"而转录原文为"钻石低"
- **THEN** 系统模糊对齐定位到原文，`quote` 存"钻石低"，`corrected` 存"钻石底"

#### Scenario: 引用被模型改写

- **WHEN** 引用与原文任意片段的编辑距离均大于 3，或为跨段拼接改写
- **THEN** 系统不发布该条并记录可诊断的失败原因

## REMOVED Requirements

### Requirement: 可追溯的降级结果

**Reason**: 正则降级路径整体移除；LLM 未配置或失败时管线报错退出、不产出数据，由"失败与未配置语义"替代。
**Migration**: 既有 3904 条正则降级数据清空为 schema v3 空结构；站点在首次 LLM 实跑前显示"抽取未运行"空状态。
