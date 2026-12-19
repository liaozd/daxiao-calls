# data-pipeline 规格

## ADDED Requirements

### Requirement: 正则召回候选句
系统应从 `../lidaxiao-transcripts` 的 `YYYY-MM.md` 中用正则粗筛候选句：标志词库
（地球顶/婴儿底/钻石底/政策底/历史底/大顶/大底/牛市/熊市/做空/做好人/好股票/得好报等）
或点位模式（`\d+点`、中文数字+千+点）。每个候选句应携带 ±80 字符的上下文窗口，
并记录来源（BV 号、发布日期、月份文件）。

#### Scenario: 无标志词的语义喊单漏召回
- **WHEN** 某视频说"3000点之下都是黄金坑"，文本中无完整标志词但有"3000点"
- **THEN** 点位正则命中，该句进入候选集，后续 LLM 精抽可正确分类为点位喊单

### Requirement: LLM 语义精抽
系统应对候选句做 LLM 结构化抽取，输出 JSON 数组，每条含：`bv`、`date`、`quote`
（逐字摘录）、`context`（前后文，可空）、`type`（`点位`|`顶底`|`口号`|`板块观点`）、
`index_level`（提到的点位数字，可空）、`direction`（`看多`|`看空`|`中性`）、
`confidence`（0-1）低置信度丢弃阈值默认 0.6，`reason`（分类理由，用于页面展示与人工复核）。
LLM 调用应使用 provider 无关的 OpenAI 兼容接口，通过 `LLM_BASE_URL` / `LLM_API_KEY` /
`LLM_MODEL` 环境变量配置，不绑定任何一家模型厂商。

#### Scenario: 上下文决定语义（关键词会误判的地方）
- **WHEN** 原文是"不要追高到地球顶"（风险提示而非喊单）
"不要追高到地球顶"是提醒风险，语义为看空预警，不是做多喊单
- **THEN** LLM 应分类为 `顶底` 类、direction=看空（这是风险提示而非做多喊单），
  而不是关键词匹配会得出的"做多"
- **AND** 输出应附 reason 说明为何是预警而非做多
- **AND** 低 confidence 条目（<0.6）被丢弃，不进入 calls.json

#### Scenario: LLM 不可用时的降级
- **WHEN** LLM API 调用失败或未配置密钥
- **THEN** 管线应降级输出正则召回结果（type 标记为 `口号` 之外的未分类占位），
  仍保留 BV+日期溯源，页面照常构建

### Requirement: 按 BV 增量缓存
系统应以 `data/manifest.jsonl` 按 BV 号记账，只处理 manifest 中没有的新视频；
支持 `--force` 全量重跑（清空 manifest 重建）。已处理视频的抽取结果落盘
`data/extracted/<bv>.json` 单文件缓存，主 JSON 由缓存聚合生成。

#### Scenario: 已处理视频不重复调用
- **WHEN** 同一视频在 manifest 中已有当前指纹的成功记录
- **THEN** 再次运行管线时跳过该视频，不发起重复抽取

### Requirement: 指数数据管线
系统应提供本地 Python 脚本用 akshare 拉取 `sh000001`（上证指数）日线
（字段 date/open/high/low/close，升序），写入 `data/index.json`。
接口失败时应重试 3 次，仍失败则保留上次 `data/index.json` 不动（站点照常构建），
退出码非 0 提醒更新失败。

#### Scenario: 指数抓取失败不破坏既有数据
- **WHEN** 指数接口重试 3 次后仍失败
- **THEN** data/index.json 保持上次内容不变，命令以非 0 退出码提醒

### Requirement: 溯源与数据 schema 稳定
每条 call 必含 `bv`、`date`、`quote`（逐字摘录）三字段，quote 不得改写原文。
输出文件固定为 `data/calls.json` / `data/index.json` / `data/meta.json`
（meta 含 `generated_at`、`transcripts_coverage`、`llm_used` 标志）。
schema 变更须同步更新页面读取逻辑与本文档。

#### Scenario: 字段语义不变
- **WHEN** 管线升级并新增可选字段
- **THEN** 既有字段名与语义保持不变，旧数据仍可读

### Requirement: 严格只读数据源仓库
管线对 `../lidaxiao-transcripts` 只做文件读取，任何情况下不得写入或修改该仓库；
路径可用 `TRANSCRIPTS_DIR` 环境变量覆盖（默认 `../lidaxiao-transcripts`）。

#### Scenario: 只读核验
- **WHEN** 管线运行前后对比数据源目录
- **THEN** 目录内容逐字节不变（含爬虫状态文件）
