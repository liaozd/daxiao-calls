# Spec Delta

## Purpose

定义归一后的项目如何以单一部署单元对外提供全部功能：同一镜像承载站点与后台任务，接入既有的 PostgreSQL 与 Redis，构建与发布不依赖第二套工具链。

## ADDED Requirements

### Requirement: 单一部署单元

站点的全部功能（公开追踪页、问答与分身问答、管理后台）MUST 由同一份代码经同一次部署提供，MUST NOT 存在需要单独构建或单独发布的第二套前端产物。

#### Scenario: 一次构建覆盖全部功能

- **WHEN** 按发布步骤完成一次部署
- **THEN** 追踪首页、年度战报、观点卡与提问入口由同一次部署同时可用，不存在需要另行发布的静态站点

### Requirement: 既有依赖复用

部署定义 SHALL 通过环境变量接入 PostgreSQL（需 pgvector 与 pg_trgm）与 Redis；入库的部署文件与环境变量模板 MUST NOT 出现实例地址、角色名或口令。

#### Scenario: 接入既有实例

- **WHEN** 运维提供数据库与 Redis 的连接环境变量并启动
- **THEN** 应用与 worker 连接所指定的实例，站点可访问

#### Scenario: 入库文件无敏感信息

- **WHEN** 检查仓库内的部署文件与环境变量模板
- **THEN** 其中只有占位符，不含任何真实实例地址、角色名或口令

### Requirement: 应用与 worker 同源

应用进程（含 WebSocket）与后台 worker SHALL 使用同一镜像与同一代码版本启动；worker 暂时缺席时提交的提问 MUST 保留在排队状态，不得丢失或被标记为失败。

#### Scenario: worker 延后启动

- **WHEN** 仅应用进程在运行时用户提交一次提问，随后 worker 启动
- **THEN** 该提问在 worker 启动后被消费并跑至终态，事件日志完整

### Requirement: 纯 Python 构建链

镜像的构建与运行 MUST NOT 依赖 Python 之外的运行时或包管理器；样式与脚本产物 MUST 以可直接发布的形式存在于仓库中。

#### Scenario: 无 Node 环境构建

- **WHEN** 在一台未安装 Node.js 的主机上构建镜像
- **THEN** 构建成功，且页面样式与图表脚本均正常加载

### Requirement: 一条命令发布

发布 SHALL 由一条命令完成镜像构建、数据库迁移与进程重启；发布后站点 MUST 无需额外人工步骤即可访问，仅内容数据变化 MUST NOT 要求重新构建镜像。

#### Scenario: 从干净检出发布

- **WHEN** 在新主机上克隆仓库并执行发布命令
- **THEN** 迁移自动执行，应用与 worker 以新版本运行，首页可访问

#### Scenario: 仅数据变化

- **WHEN** 维护者更新了观点与行情数据但代码未变
- **THEN** 站点在无需重建镜像的情况下展示最新数据

### Requirement: 健康检查

系统 SHALL 提供无需登录的健康检查端点以表明进程存活；数据库不可用时该端点 MUST 在有限时间内返回非成功状态，不得无限挂起。

#### Scenario: 依赖正常

- **WHEN** 数据库可用时访问健康检查端点
- **THEN** 返回成功状态

#### Scenario: 数据库不可用

- **WHEN** 数据库连接失败时访问健康检查端点
- **THEN** 在有限时间内返回非成功状态，供部署系统重启或摘除该实例

### Requirement: 生产配置闸门

生产配置 MUST 强制提供密钥与允许的主机名；当请求经由反向代理以 HTTPS 到达时，系统 MUST 正确识别安全连接，MUST NOT 产生重定向循环。

#### Scenario: 缺少密钥

- **WHEN** 生产环境未设置密钥即启动
- **THEN** 启动失败并给出明确错误

#### Scenario: 反向代理终止 TLS

- **WHEN** 请求经反向代理以 HTTPS 到达且启用了安全跳转
- **THEN** 页面正常返回，不出现重定向循环，登录表单可正常提交
