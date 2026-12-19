# Spec Delta

## MODIFIED Requirements

### Requirement: 数据更新 changelog

更新管线 SHALL 在每次成功聚合后写入一条更新记录（即 changelog：日期、视频数、条目数、确认数、指数更新时间）并保留最近 50 条；首页关于区 SHALL 展示最近记录，没有任何记录时显示占位说明而不是报错。

#### Scenario: 管线更新后

- **WHEN** 维护者运行更新管线且数据发生变化
- **THEN** changelog 新增一条本次统计，首页关于区可见

#### Scenario: 无 changelog 文件

- **WHEN** 部署环境没有任何 changelog 记录（例如全新部署且尚未运行过更新管线）
- **THEN** 关于区显示占位说明而不是报错或空白卡片
