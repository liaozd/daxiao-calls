# site-extras delta（site-polish）

## MODIFIED Requirements

### Requirement: 视觉统一

新增区块 SHALL 复用共享布局与设计 token（色板、字阶、间距刻度），MUST NOT 在
页面内另起一套卡片或标题样式；桌面与窄屏布局 MUST 无横向溢出，图表高度与卡片
对齐保持一致；窄屏下任何文字 MUST NOT 被折行拆字。

#### Scenario: 窄屏浏览

- **WHEN** 用户在 375px 宽度下浏览首页
- **THEN** 新增区块单列排布、无横向滚动条，标题与标签文字完整

#### Scenario: 新区块取色

- **WHEN** 开发者新增一个区块
- **THEN** 区块的卡片、标题字号和间距来自设计 token，与相邻板块视觉一致
