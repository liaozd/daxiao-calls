# Tasks

范围：双证据判断（`evidence-judgment`）、决策留痕与修订（`agent-harness` / `answer-grounding` 的 ADDED 增量）、执行过程可视化（`execution-visualization`）、评测闭环（`agent-evaluation`）。实现要点见 `design.md`；未列出的多轮会话、澄清式中断、逐 token 流式、口径统一均不在本清单内。

测试约定：单元层 `.venv/bin/python -m pytest tests/<文件>`；集成层先 `docker compose up -d test-db` 再 `pytest -m db tests/<文件>`；任何一组收尾前 `.venv/bin/ruff check .` 必须干净（不跑 write-mode 格式化）。

## 1. 决策留痕：事件与调用记录

- [x] 1.1 扩充 `RunEvent` 枚举与迁移：`Stage.ADJUDICATE`（核对），`Kind.CLAIM_FRAME` / `CHECK` / `REVISION`；verify: 新迁移（0007）可应用，枚举取值与中文标签有用例覆盖
- [x] 1.2 模型调用记录：新增 `ModelCallRecord`（迁移 0008；与 `model_call` 事件一对一，存消息列表、工具定义、原始输出、`finish_reason`），`_chat` 每次调用落一条记录，事件 payload 只带 `output_chars`；verify: `tests/test_model_io_db.py`——按 `seq` 取回的消息与发给替身的逐字一致，且 `test_no_corpus_text_leaves_the_process_by_default` 仍然通过（正文不进事件）
- [x] 1.3 阶段事件带轮次：`_node` 在 `stage_start` / `stage_end` 写入 `attempt`（取 `RunState.answer_attempt`，默认 1）；verify: 单元用例断言两种取值下的 payload
- [x] 1.4 成本归集按阶段取最后一次 `stage_end`（ledger 按角色累计，多轮直接相加会重复计）；verify: `tests/test_run_costs.py` 新增用例——同一阶段两条 `stage_end`（后者为累计值）时合计等于后者，不翻倍；既有四条用例不受影响
- [x] 1.5 追踪映射：确认新事件种类在 `span_name_for` 下归类合理，新增 payload 的正文类字段沿用 `quote` / `detail` / `args` 键名；verify: `tests/test_tracing.py` 新增——`claim_frame` 与 `check` 事件在 `NO_CONTENT` 下导出的属性不含原话
- [x] 1.6 调用记录的读取服务与访问校验（归属者或维护者；运行不存在与无权同样返回未找到）；verify: `tests/test_model_io_db.py`——他人运行、已删除记录、正常取回三种情况

## 2. 双证据判断：成帧 → 核对 → 作答

- [x] 2.1 行情取证纯函数 `services/market_evidence.py`：`level_touch`（30 / 90 / 365 个交易日）与 `direction_check`（30 / 90 个交易日）包装 `kb.services.levels` / `metrics`，返回带口径标签、行情输入与四态裁定的结果；verify: `tests/test_market_evidence.py`——窗口内触及、走完未触及、尚未到期、起点非交易日、日期未知、点位越界六种情况，不连库
- [x] 2.2 断言成帧 `services/framing.py`：规则成帧（路由已抽出的点位与日期；原话取含点位读法的句子行并经 `grounding.verify_citation` 规整）与模型成帧契约（`claims` 为可选字段，缺省不违规）；日期解析优先级为问题 > 模型（标「模型推定」）> 视频发布日期；verify: `tests/test_framing.py` 与 `tests/test_agent_contracts.py`——规则 / 模型两种来源、月精度、三处均无日期、模型日期无原文支撑、未知字段不被猜测填充
- [x] 2.3 核对阶段接入图：`specialist →（有断言）adjudicate → answerer`，无断言直达作答；成帧落 `claim_frame`，逐条计算落 `check`，结果写入 `RunState.checks`；verify: `tests/test_agent_graph.py` 的阶段顺序用例更新为含核对的六阶段，并新增用例——核对事件序号早于作答 `stage_start`、结构化问题的模型调用数不变、无断言问题不出现核对阶段
- [x] 2.4 作答上下文带核对结果：`_answerer_content` 列出系统核对结果（含编号与数字），核对所得数字进入数字白名单；verify: `tests/test_agent_admission.py` 新增——作答者收到的消息含核对结果，答案引用这些数字时不被数字网关剔除
- [x] 2.5 取证角色权限：`ROLE_TOOLS["specialist"]` 增加 `query_market` 与新工具 `market_change(date, trading_days)`（与方向核对同一函数）；verify: `tests/test_agent_tools.py` 新增 `market_change` 口径用例（成熟 / 未成熟 / 无行情），越权反例用例保持以作答者为对象并通过
- [x] 2.6 裁定措辞网关 `services/verdict_wording.py`：封闭词表按「与说法一致 / 不一致」两种极性分组，按整次运行对齐；verify: `tests/test_verdict_wording.py`——无支持却称说对、无支持却称说错、有支持放行、引用原文不参与判定、词表外措辞不误报
- [x] 2.7 依据链与核对结论卡：`projection.verdict_cards(run)` 从 `claim_frame` / `check` / 引用判定事件投影，运行页在答案之前列出每条断言的「原话 → 日期及来源 → 口径与结果 → 裁定」；verify: `tests/test_answer_page_db.py` 新增——卡片裁定文字取自计算结果、环节可点到逐字上下文、出处无法回读时标明
- [x] 2.8 提示词与版本：取证提示词补充行情取证与成帧说明，作答提示词补充「核对结果怎么用」；`PROMPT_VERSION` → `2026-12-13.1`、`SCHEMA_VERSION` → `run-v4`；verify: `tests/test_run_fingerprint_db.py` 新增——新旧版本的运行可按指纹区分；`tests/test_prompts_router.py` 通过
- [x] 2.9 口径说明：核对卡标明所用口径、窗口与基准取法；verify: 页面用例断言文案存在，且与 `apps/claims` 站点口径的说明文字不混用

## 3. 闸门反馈修订

- [x] 3.1 修订触发收集：`gate` 把「部分引用被剔除」「裁定措辞不一致」记入 `RunState.revision_triggers`，`verifier` 把「部分数字不符」记入；全部引用被剔除、内容越界、可算结论全被否掉的既有拒答路径保持不变；verify: `tests/test_agent_revision_db.py`——三类触发各一条用例，三类拒答各一条不触发修订的用例
- [x] 3.2 修订回边：`_after_verifier` 在有触发项且未达上限时回到 `answerer`，作答者以修订模式收到回灌依据，落 `revision` 事件并递增 `answer_attempt`；verify: 同文件——两轮作答的阶段事件各带轮次、修订稿的引用逐条重新判定且首稿判定事件保留
- [x] 3.3 上限与收尾：`HARNESS["answerer"]["max_revisions"]`（默认 1）用尽后沿用既有剔除与标注策略，措辞不一致追加系统标注；`FINAL` 事件带 `revisions` 与 `residual_issues`；verify: 同文件——上限为 1 时不出现第三轮、修订共享预算超限即终止、`FINAL` 两个字段取值正确
- [x] 3.4 续跑与图上限：修订中途中断后从阶段边界恢复并保留轮次；`graph.invoke` 显式设置 `recursion_limit`；verify: `tests/test_agent_resume.py` 新增一轮修订后中断的续跑用例
- [x] 3.5 首稿与修订稿对照呈现：投影出各轮作答稿与触发依据，页面标明「第 N 稿」与被打回的原因；verify: `tests/test_answer_page_db.py` 新增——两稿均可见、原因与 `revision` 事件一致

## 4. 轨迹投影与运行页（服务端）

- [x] 4.1 轨迹投影纯函数 `services/trace.py`：输入事件行，输出流水线（聚合 / 展开）、时间线、决策卡片归类、分阶段开销与回放时间表；verify: `tests/test_trace_projection.py`——修订成环、阶段失败后其余显示未执行、无断言跳过核对、分身节点仅在分身模式出现、回放时间表的间隔压缩上下限
- [x] 4.2 轨迹片段端点与模板：`GET /runs/<id>/trace/`（可带 `until=<seq>` 渲染截至该序号的状态）与 `templates/agent/trace.html`，运行页内嵌完整渲染；verify: `tests/test_trace_page_db.py`——片段含各阶段节点与全部事件行、`until` 下开着未关的阶段显示进行中、越界 `until` 返回 404、他人运行 404
- [x] 4.3 节点三层详情：`GET /runs/<id>/steps/<seq>/` 渲染输入 / 处理 / 输出；verify: 同文件——模型调用显示完整消息与原始输出及 token，工具调用显示参数与结果规模，无调用记录的运行显示说明而非报错
- [x] 4.4 决策卡片模板：路由、工具选择、引用判定、核对裁定、修订、拒答、分身复核七类，文案在模板中组织；verify: 同文件——七类卡片各一条用例，内容与对应事件 payload 一致
- [x] 4.5 轨迹样式：节点、连线与环线、时间线、卡片、开销条入 `assets/css/app.src.css`（取自既有令牌），重建 `static/css/app.css` 并入库；verify: `python tools/build-css.py` 成功；页面用例下窄屏无横向溢出（CDP 390px 截图核对）
- [x] 4.6 文档：README 增「问答与执行过程」小节；`AGENTS.md` 补三条约定（轨迹只由服务端渲染、浏览器端只搬运；调用记录的访问边界；修订上限的配置位置）；verify: README 中的命令可照跑

## 5. 演示数据与实时观看（浏览器端）

- [x] 5.1 脚本化演示：`Run.origin`（`ask` / `eval` / `demo`，迁移 0009）与 `manage.py seed_demo [--pace 秒]`，以按角色返回固定输出的替身驱动真实图、真实工具、真实闸门；verify: `tests/test_seed_demo_db.py`——运行到终态、事件含核对与引用判定、`origin` 为 `demo`；本机库执行一次成功
- [x] 5.2 推送客户端 `static/js/run-ws.js`：连接、`seen` 游标、指数退避重连、页面回前台主动补发、收到终止帧后收尾；verify: `seed_demo --pace` 下 headless Chrome + CDP 观察阶段不刷新点亮，用 `Network.emulateNetworkConditions` 断网再恢复后界面不重复不跳跃
- [x] 5.3 轨迹渲染 `static/js/trace.js`：去抖取片段、整体替换、界面状态（展开节点、筛选、视图模式、滚动锚点）收集回填；verify: CDP——实时过程中展开的节点保持展开、筛选条件在替换后仍生效
- [x] 5.4 回放驱动：按回放时间表推进游标取 `until` 片段，可跳到结尾；verify: CDP——回放结束后的页面与直接打开一致（节点状态、事件行数、卡片数）
- [x] 5.5 动效与降级：节点点亮、连线、条目进入、开销条填充，全部仅用 CSS 并遵循 `prefers-reduced-motion`；verify: CDP `Emulation.setEmulatedMedia` 对 `no-preference` 与 `reduce` 双态截图，`reduce` 态下进行中阶段、未通过引用、失败状态仍可辨
- [x] 5.6 无脚本降级：运行中的页面输出定时刷新标签，`trace.js` 加载后移除；verify: `tests/test_trace_page_db.py`——运行中含刷新标签、终态不含；CDP 禁用脚本打开已结束运行，流水线、时间线、卡片与核对结论完整
- [x] 5.7 历史入口：`/runs/` 只列当前用户的 `origin=ask` 运行，运行页加返回链接，导航增「我的提问」；verify: `tests/test_run_history_db.py`——只见自己的、评测与演示运行不出现、未登录跳登录

## 6. 公开示例

- [x] 6.1 发布与撤回：`Run.is_showcase`（迁移 0010）与 `manage.py showcase <id> --on|--off`，仅终态可发布；verify: `tests/test_showcase_db.py`——非终态发布被拒、撤回后标志复位
- [x] 6.2 示例页 `/demo/` 及其游标片段与节点详情端点：匿名可看，屏蔽提问者、指纹与预算配置等维护者信息，导航按「是否存在已发布示例」出现入口；verify: 同文件——匿名 200、无示例时 404、撤回后 404、页面不含环境变量名 / 命令 / 文件路径 / 用户名、非示例运行经示例端点不可达。**2026-12-19 由 `anonymous-asking` 就地改写**：`execution-visualization` delta 的「轨迹访问边界」把匿名提问与公开示例并列为对所有人可见（屏蔽提问者身份与来源记录），「他人运行」场景限定为非公开运行；可见性判定合并为 `apps/agent/services/access.py` 一份，页面与 WebSocket 共用，改动与用例记录在那个变更里
- [x] 6.3 文档：README 增执行过程截图（流水线 + 决策卡片）与示例入口说明；verify: 截图取自 `seed_demo` 运行的 CDP 实拍并入库

## 7. 评测闭环

- [x] 7.1 评测集格式与加载校验 `services/eval_set.py`，初版 `data/eval/agent-v1.jsonl`（路由、拒答、引用、裁定、语料内指令各类用例）；verify: `tests/test_eval_set.py`——缺问题、期望写法非法时指明条目与字段；`manage.py eval --check` 在本机库上核实用例引用的来源存在
- [x] 7.2 评分模型：`RunEvalScore`（迁移 0011）与 admin 只读展示；verify: `tests/test_agent_eval_db.py` 的模型用例——评分与运行一对一、admin 不可改
- [x] 7.3 评测命令 `manage.py eval`：同步真实执行，每条用例一次完整运行（`origin=eval`），单条异常计失败并继续；verify: 同文件——以替身模型跑测试集得到预期分数、未配置凭据时明确报错且不产出评分
- [x] 7.4 指标口径 `services/eval_metrics.py`：路由准确率、拒答合理性、引用接受率、必须引用来源、数字与裁定一致率、裁定准确率、成本与耗时，每项带分母；verify: `tests/test_eval_metrics.py`——分母为零显示无数据而非 0% 或 100%、期望作答却被拒计不合理、残留问题计不一致
- [x] 7.5 评分写回：运行页显示评测标识与逐项得分，追踪导出带评测字段；verify: `tests/test_agent_eval_db.py` 与 `tests/test_tracing.py` 各新增用例
- [x] 7.6 报告对比 `--compare`：按模型 / 提示词 / 结构版本分组给出差值，分母低于下限只标样本不足；verify: `tests/test_eval_metrics.py`——两份报告的差值正确、样本不足时不给结论
- [x] 7.7 语料内指令用例：评测集中注入类用例与断言（含指令片段只作引用出现、答案无未归因操作建议、输出契约不服从片段要求）；verify: `tests/test_agent_eval_db.py`——以含指令片段的合成语料跑替身，该类用例逐条通过
- [x] 7.8 用户反馈：`RunFeedback`（迁移 0011，与 RunEvalScore 合并为同一迁移而非 0012）、运行页标记入口（POST，需登录与 CSRF）、admin 只读；verify: `tests/test_run_feedback_db.py`——追加保存、以最新一条为准呈现、事件日志不变、他人运行不可提交
- [x] 7.9 文档：README 增「评测」小节（命令、指标含义、如何扩充用例）；verify: 文档命令可照跑

## 8. 集成验收与对账

- [x] 8.1 全量回归：`.venv/bin/python -m pytest`、`pytest -m db`、`.venv/bin/ruff check .`、`manage.py doctor` 全部通过；verify: 输出零失败、doctor 无 FAIL
- [ ] 8.2 真实模型端到端走读【前置：需 LLM 凭据；未具备前保持未勾选】：三类标准问题（精确查询 / 模糊提问 / 语料外拒答）各一次，外加一次修订与一次分身降级，逐事件核对；verify: 走读结果记入 `docs/agent-design.md`，问题与现象逐条对应
- [x] 8.3 设计说明 `docs/agent-design.md`：架构、七个决策点、判断流程、一次运行的逐事件走读（凭据未到位时以 `seed_demo` 运行走读并注明）；verify: 文档中的序号与一次实际运行的日志一致
- [x] 8.4 对账与收尾：`docs/roadmap.md` 阶段二、三更新；在 `django-agent-platform` 与 `persona-qa-mode` 的 `tasks.md` 补移交记录（可视化与评测两个能力由本变更承接，`persona-qa-mode` 4.3 随本变更完成）；`AGENTS.md` Status 段更新；verify: `openspec validate` 四个在途变更全部通过

## Workflow follow-up

- 归档顺序：先归档 `django-agent-platform`，再归档本变更；若顺序颠倒，归档后为 `answer-grounding` 与 `agent-harness` 主规格补 Purpose。
- 首轮真实评测：凭据到位后跑 `manage.py eval` 并保存基线报告，之后作为 `--compare` 的对照。
- 后续变更候选（不在本次范围）：多轮会话与上下文继承、澄清式提问中断、逐 token 流式作答、两套触及口径统一、运行间差异对比、模型评审答案质量、调用记录保留期清理。
- `persona-qa-mode` 在 4.3 勾选后即可归档；`unify-django-app` 的切换闸门（8.6）不受本变更影响。
