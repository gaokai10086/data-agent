# Data-Agent 项目状态（L3）

> 快照时间：2026-12-24。状态以当前代码、配置、测试记录与真实评测产物为准；易变信息以本文件为入口，后续按触发条件更新。

## 1. 总体阶段

项目处于**架构较完整的 MVP / Demo 向工程化过渡阶段**。核心能力（Orchestrator、智能问数、异动归因、Meta 治理）已实现并有不同程度的测试与真实联调；MCP Connector V1.0 基础设施完成；File Agent V1.0 已完成独立实现、真实 MCP 集成测试与真实模型联调，V1.1 已完成交付契约/执行证据/错误恢复/确定性校验优化并通过离线与真实 MCP 集成测试，且已完成两轮真实模型联调（REAL-01 `completed`；首次 REAL-02/03 外部 API 异常，2026-12-25 补跑均 `budget_exhausted`）；尚未接入 Orchestrator；Coding Agent / 完整 Human-in-the-loop 尚未开始。

## 2. 模块状态矩阵

判定口径：已实现且经过测试 / 已实现但尚未充分验证 / 部分实现 / 仅完成设计 / 尚未开始。

| 模块 | 状态 | 依据与边界 |
| --- | --- | --- |
| Orchestrator 意图路由 | 已实现且经过测试 | `app/agent/orchestrator/graph.py`；`app/tests/test_orchestrator_routing.py`、`orchestrator/tests/` |
| 智能问数主链路（Text-to-SQL） | 已实现且经过测试（技术执行层面） | `app/agent/data_agent/graph.py`；旧评测 22/22（2026-09-24）；V2 基线生成 SQL 20/20、EXECUTED 18/20 |
| 四路召回 / Schema Linking | 已实现且经过定向验证（Schema Linking V2.0） | 2026-12-24 完成多源证据融合 + 动态 Schema 压缩；`app/agent/data_agent/schema_evidence.py` + 召回/融合/压缩节点重写；10 例定向 Lean Graph 真实评测 10/10 完成，必需字段保留率 100%、必需 JOIN 路径完整；新增离线测试 10/10 通过；上一轮剩余指标粒度问题已由指标语义层 V2.0 定向修复/复核 |
| SQL 校验 / 只读安全 / 纠错恢复 | 已实现且经过测试 | `sql_safety.py`、`sql_error_handling.py`、`sql_routing.py`；`docs/sql_error_recovery.md` 记录 45 项离线测试；V2 纠错 5 次成功 2/3；非完整安全隔离 |
| 多轮会话与改写 | 已实现 Query Rewrite V2.0 并经 3 个多轮用例 6 轮定向真实验证 | `rewrite_question.py` + `conversation_context.py` + `query_result_summary.py` + `chat_service.py`：默认 3 轮结构化滑动窗口（原 6 轮字符串历史）、确定性结果摘要（30 实体 / 4000 字符 / 10000 注入预算）、流式/非流式统一回流、可验证结构化实体引用与澄清降级；离线新增 37 tests，相关回归 137 passed；定向 Run `directed_query_rewrite_v2_20261224_02`（v3_017/018/029，6 轮）3/3 用例执行成功、LLM 16 次 / Token 52,990，见第 3.6 节；v3_029 全年 vs YTD 规则仍待业务确认；旧版 V2 多轮基线仅 v2_020 两轮成功、v2_019 第二轮校验失败（历史记录保留） |
| 异动归因（Main RootCause + Dimension + Metric + Change Inspection） | 已实现但尚未充分验证 | 子图与离线测试齐全；`docs/anomaly_react_live_validation.md` 仅 2026-10-26 单案例真实联调；无系统评测集；迁移文档自述当时未执行 pytest |
| 并发调度与预算控制 | 已实现且经过测试（组件级） | `DimensionAttribution_Agent/scheduler.py`、`app/core/sql_budget.py`、`Main_RootCause_Agent/budget.py`；`baseline_runner.py` AdaptiveLimiter 实测并发 5、0 次 429；无全局生产任务调度器 |
| MCP Connector V1.0 | 已实现且经过测试（基础设施）；File Agent V1.1 已通过 Tool Adapter 接入 | `app/mcp/`、`conf/mcp_*.yaml`；2026-12-24 专项复测 47 passed + 2 个 smoke 脚本 PASS（`docs/MCP_Connector_V1.0_专项测试报告.md`）；仅 `lifespan.py` 初始化 Connector，File Agent 通过 `MCPToolAdapter` 调用；本机已通过 Homebrew 升级 Node 至 v26.15.1（≥24），升级后 Filesystem 集成/冒烟测试复测通过 |
| File Agent / Coding Agent / HITL | File Agent V1.1 已实现（交付契约/执行证据/错误恢复/确定性校验）并通过离线 + 真实 MCP 集成测试；已完成两轮真实模型联调（REAL-01 completed；补跑 REAL-02/03 均 budget_exhausted，文件校验/覆盖审批真实路径未观测）；Coding Agent / 完整 HITL 未开始 | `app/mcp/tool_adapter.py`、`app/agent/file_agent/`、`prompts/file_agent/system.prompt`；2026-12-24 V1.1 组合回归 92 passed（MCP 60 + File Agent 单元 30 + 真实 MCP 集成 2，0 skipped），覆盖 CASE-01~11；真实联调两轮：首次 REAL-01 completed（契约冲突纠正、无 `OUTPUT_NOT_VERIFIED`），REAL-02/03 因外部 API 异常 failed；2026-12-25 补跑 REAL-02/03 各一次均 `budget_exhausted`——REAL-02 原始与汇总数据正确（独立回读 1500/800/1500、总计 3800，另有空 Sheet1/记录数列/总计行）但 8 次预算耗尽未最终完成；REAL-03 另存 `sales_report_v2.xlsx`，旧文件 SHA-256 不变、未触发覆盖审批，保留 `unresolved` 的 `list_directory temp` 与 `terminal` 预算错误；补跑 16 次模型/27 次工具/74,492 tokens，输入/已有文件未变、连接归零；见 `docs/File_Agent_V1.0_真实模型联调报告.md`、`docs/File_Agent_V1.1_任务交付校验优化报告.md`、`docs/File_Agent_V1.1_真实模型联调报告.md` |
| SQL Semantic Validation V2.0（用户查询语义校验） | 已实现并经离线基准与六例定向真实验证 | `app/core/query_semantics/`（`query_contract.py`、`actual_contract.py`、`semantic_comparator.py`）+ `sql_validation_service.py`/`validate_sql.py` 集成 + `generate_sql`/`correct_sql` Prompt 契约注入；不改 Query Rewrite V2 核心、不新增 Node/固定 LLM 调用；离线新增 42 tests、相关回归合计 148 tests OK；显式标注离线基准 30 例（20 错误注入 + 10 正确回归）错误检出 20/20、正确 SQL 误拦截 0/10、有效 not_verified 4；真实 Run `directed_sql_semantic_v2_20261224_01` 六例 Lean Graph 6/6 EXECUTED、query passed 6 / failed 0 / not_verified 1（v3_029，UNION 解析不支持）/ ambiguous 0、真实误拦截 0、纠错 0；LLM 15 次、总 Token 55,990（较上一轮 +28.8%）、新增节点 0；阶段验收：通过（披露 v3_029 UNION/多周期边界）；见第 3.7 节 |
| 指标语义层 V2.0 / Metric Resolver | 已实现且经过定向真实验证 | `metric_info` 多口径（sales_amount version=5：order_level/product_level，order_count legacy 兼容）+ 非破坏迁移已应用到本地 Meta/Qdrant；`app/core/meta/metric_resolver.py` 在 `merge_retrieved_info` 内确定性解析；Schema 构建合并为 `build_schema_context`（核心节点净减 1）；`table_relation.cardinality` 支持五类基数；`sql_semantic_validator.py` 接入 `validate_sql`；离线相关 6 模块 85 tests OK（新增 28）；10 例定向真实评测 10/10 执行、10/10 口径选择正确、语义校验 8 passed + 2 not_applicable、0 纠错、必需字段 100%、展示节点 0；状态：已完全修复 8 / 业务待复核 2（v3_028/029）/ 部分修复 0 / 未解决 0 / 回归 0 |
| Meta 治理（指标 / 字段语义 / 金标 SQL / 影响分析） | 已实现且经过测试 | `app/service/*`、`app/web/*`、`app/api/routers/*` 与对应 tests；支持指标多计算口径、兼容旧单口径与 schema 影响分析合并 implementations 依赖 |
| 金标评测 V1.0 | 技术验证完成，待人工审核 | 20 条全部 VALIDATED、线上 MySQL 20/20；`review_status` 全 PENDING |
| 金标评测 V2.0 | 阶段一 + Baseline 完成，正式金标未开始 | 见第 3 节与 `app/evaluation/gold_v2/SESSION_HANDOFF.md` |
| 金标评测 V3.0 | 阶段一 + Baseline + Schema Linking V2 + 指标语义层 V2 + Query Rewrite V2 + SQL Semantic Validation V2 定向验证完成，正式金标未开始 | 30 条候选（L1 9 / L2 12 / L3 8 / L4 1；V1 复用 13 / V2 复用 11 / 新增 6）+ 基线 `baseline_v3_20261224_01` + Schema Linking 定向 Run `directed_schema_v2_20261224_01` + 指标语义层定向 Run `directed_metric_semantic_v2_20261224_01` + Query Rewrite V2 定向 Run `directed_query_rewrite_v2_20261224_02` + SQL Semantic Validation V2 定向 Run `directed_sql_semantic_v2_20261224_01` 完成；见第 3.3/3.4/3.5/3.6/3.7 节与 `app/evaluation/gold_v3/SESSION_HANDOFF.md` |
| 旧评测框架 | 已实现且经过测试（历史基线） | `golden_questions.jsonl` 22 条；最近报告 2026-09-24 100% |

## 3. 评测真实进度

### 3.1 V1.0（`app/evaluation/gold_v1/`）
- 20 条样本，`VALIDATED 20 / VALIDATION_FAILED 0`；线上 MySQL 复核 20/20（2026-12-23 11:18:08）。
- 人工审核状态：全部 `PENDING`；审核通过前不得标记 APPROVED。

### 3.2 V2.0（`app/evaluation/gold_v2/`）
- **阶段一已完成**：20 条候选问题、能力矩阵、方案文档；尚待人工确认，未生成正式金标 JSONL/CSV 与参考 SQL。
- **Baseline Run `baseline_v2_20261223_01` 已完整完成**（2026-12-23）：
  - 20/20 用例、22 次用户级调用；`EXECUTED` 18，`SQL_VALIDATION_FAILED` 2（v2_017、v2_019）
  - SQL 生成 20/20；校验通过 18/20；首次执行成功 16/20；纠错 3 例 5 次成功 2 例
  - 业务正确性：`NOT_EVALUATED` 13、`REVIEW_REQUIRED` 7（v2_004/011/013/014/017/019/020）
  - 并发 5、最大并发 5、总耗时 487.78s、LLM 132 次、总 Token 257,428、429=0
  - 环境 commit `4652ef1`、`deepseek/flash`；golden_sql=0、sql_examples=0（污染检查 clean）
- **不输出 Execution Accuracy**：V2 正式金标 SQL/标准结果尚未建立。
- 结论：不存在“17 条待测”；当前卡点为阶段一人工确认 → 阶段二正式金标 SQL/标准结果 → 人工审核 → 正式评测。

### 3.3 V3.0（`app/evaluation/gold_v3/`）
- **阶段一已完成并被用户确认**：30 条候选问题（L1 9 / L2 12 / L3 8 / L4 1，L1+L2=70%）；来源 V1 复用 13、V2 复用 11、新增 6；交付 `stage1_candidate_questions_v3.csv`、`stage1_question_proposal_v3.md`、`stage1_sql_capability_matrix_v3.csv`、`stage1_source_screening_v3.csv`。
- **Baseline Run `baseline_v3_20261224_01` 已完整完成**（2026-12-24 10:28–10:33，真实 Data-Agent 调用，用户授权；模型 `deepseek/flash`、并发 5、commit `83c4508`、污染检查 clean）：
  - 30/30 用例（27 单轮 + 3 双轮），33 次用户级调用；SQL 生成 30/30；校验通过 29/30（96.67%）；首次执行成功 27/30（90.0%）；最终执行成功 29/30（96.67%）；`EXECUTED` 29、`SQL_VALIDATION_FAILED` 1（v3_012）
  - 分难度执行：L1 9/9、L2 11/12、L3 8/8、L4 1/1；自动纠错 2 条共 3 次、成功 2 条
  - 业务正确性：`NOT_EVALUATED` 25、`REVIEW_REQUIRED` 5（v3_006/016/024/028/029）；正式金标未建，**不输出 Execution Accuracy**
  - RAG：Table Recall 1.0；SQL 实际使用表召回率 0.9056；缺预期表 4 条（v3_012/019/026/028）；JOIN 路径召回 1.0；Column Recall/JOIN Accuracy 未评
  - 性能资源：总耗时 277.4s，平均 30,929.0ms，P50 28,251.57ms，P95 65,869.16ms，最大 97,816.06ms；LLM 190 次；总 Token 309,305；429=0；成本 NULL
  - 基线语义观察（非正式判分）：v3_005 返回 NULL 占位；v3_007 用明细行数 328,252 代替商品总件数 436,614；v3_011/v3_020 误按 `promo_name` 分组；v3_012 缺 `category_level1` 校验失败；v3_019 会员等级 NULL 占位；v3_026 返回 error_message 占位；v3_028 返回 0 行 NULL 占位；v3_029 用 product_id 冒充类目且按订单金额分摊；v3_030 六表题返回 6,547 行且误用 promo_name/product_id/pay_amount；v3_027 返回 99 家去重门店与独立核查一致
- 本阶段未生成正式金标 JSONL/CSV、未编写正式参考 SQL、未修改 V1/V2 资产；下一步为阶段二正式金标 SQL/标准结果建设与人工审核，详见 `app/evaluation/gold_v3/SESSION_HANDOFF.md`。
- 关键审计发现：“2025-12 无经营数据”文档表述与实库不一致（实库 2025-12 已完成 21,614 单、销售额 38,842,227.12 元），待后续统一修订。

### 3.4 Schema Linking V2.0 定向验证（`directed_schema_v2_20261224_01`）
- 2026-12-24 实现多源证据融合与动态 Schema 压缩（`schema_evidence.py`、召回聚合、`merge_retrieved_info.py`、`filter_table_info.py`、State 可观测字段）；完整/Lean Graph 复用同一批节点；新增离线测试 `app/tests/test_schema_linking_v2_unit.py` 10/10 通过。
- 定向评测强制 Lean Graph `query_graph.py:data_query_graph`（保留 Orchestrator 改写/会话/多轮历史），10 个定向用例（v3_005/007/011/012/019/020/026/028/029/030）分两阶段：冒烟 3 例（v3_005/v3_012/v3_019，并发 3）+ 其余 7 例（并发 3），`deepseek/flash`，独立 Run ID，总 wall 128.6s，LLM 调用 23 次、总 Token 82,030，429=0，展示节点执行 0，污染检查 clean（golden_sql=0、Qdrant sql_examples=0）。
- 结果：10/10 完成并 10/10 EXECUTED；必需字段压缩后保留率 100%、必需 JOIN 路径完整；状态 RESOLVED 5（v3_005/007/011/019/020）、PARTIALLY_RESOLVED 3（v3_012/026/030）、REVIEW_REQUIRED 2（v3_028/029）、NOT_RESOLVED/REGRESSION 0。
- 剩余根因：v3_012 在 JOIN 明细后仍 `SUM(pay_amount)` 造成重复累计；v3_026/028/030 用订单金额按明细占比分摊（当前数据结果与 `SUM(total_sales_amount)` 参考一致，但偏离规范指标公式）；v3_029 YTD 与完整自然年增长率口径不同、v3_028 Top3 并列规则待业务确认。均属 SQL 业务语义/指标治理或业务复核，不属于 Schema Linking 范围；未执行追加 Schema Linking 修复与复测。
- 交付：`app/evaluation/gold_v3/directed_runs/directed_schema_v2_20261224_01/`（`directed_evaluation_report.md`、`implementation_report.md`、`directed_actual_results.jsonl`、`directed_review.csv`、`schema_snapshots.json`、`reference_queries.json`/`reference_results.json`/`reference_checks.json`、`directed_metrics_summary.json`、`run_meta.json`、`offline_test_results.txt` 等）。

### 3.5 指标语义层 V2.0 定向验证（`directed_metric_semantic_v2_20261224_01`）
- 2026-12-24 实现并迁移：`sales_amount` Meta version=5 多口径（`order_level` 默认 / `product_level`，旧 `order_count` legacy）；`metric_resolver.py` 确定性解析；`merge_retrieved_info` 补齐必需表/字段；`build_schema_context` 合并原两节点（核心查询节点净减 1）；`table_relation.cardinality`（当前 5 条 MANY_TO_ONE）；`generate_sql`/`correct_sql` 共用 `resolved_metrics` 契约；`sql_semantic_validator.py` 结构化业务语义校验并接入 `validate_sql`。迁移脚本预览/快照/`--apply` 已非破坏应用；Qdrant 仅同步 payload。
- 离线测试：新增 `app/tests/test_metric_semantic_v2_unit.py` 28 tests；相关 6 模块合计 `Ran 85 tests OK`（`offline_test_results.txt`）；未执行 git commit/push。
- 定向真实评测：强制 Lean Graph `data_query_graph`（保留 Orchestrator 改写/会话/多轮历史），`deepseek/flash`，并发 3，10 个定向用例（重点 v3_012/026/028/029/030，回归 v3_005/007/011/019/020），与 `directed_schema_v2_20261224_01` 对比；运行前后污染检查 clean（golden_sql=0、Qdrant sql_examples=0）；无展示节点执行。
- 真实结果：10/10 技术执行；10/10 口径选择正确；SQL 语义校验 8 passed + 2 not_applicable（v3_005/007 无指标）、0 failed、0 not_verified；纠错 0；必需字段保留率 100%、必需 JOIN 路径完整；LLM 调用 23，输入 53,646 / 输出 11,493 / 总 Token 65,139；平均延迟 16,725.15ms、P95 39,017.65ms（均为真实观测，非受控性能对比）。
- 缺陷状态：**已完全修复 8**（v3_005/007/011/012/019/020/026/030）、**部分修复 0**、**未解决 0**、**业务待复核 2**（v3_028/029）、**回归 0**。重点：v3_012/026/030 改为 `SUM(fact_order_detail.total_sales_amount)` 并消除重复累计/非规范分摊；v3_029 两轮继承 Top3 与商品明细口径，15 行与完整自然年参考一致。
- 业务待复核：v3_028 占比以小数列返回（0.48 vs 参考百分比 48.0；归一化后 180 行一致）、Top3 并列规则未发布（当前数据边界并列 0 组）；v3_029 本轮采用完整自然年（匹配 full_year 参考），上一轮为系统日期 YTD，时间窗口规则待业务确认。均非技术回归。
- 交付：`app/evaluation/gold_v3/directed_runs/directed_metric_semantic_v2_20261224_01/`（`directed_metric_semantic_report.md`、`star_report.md`、`implementation_report.md`、`directed_review.csv`、`directed_actual_results.jsonl`、`reference_checks.json`、`metric_semantic_summary.json`、`schema_snapshots.json`、`post_run_pollution_check.json`、`offline_test_results.txt` 等）。

### 3.6 Query Rewrite V2.0 定向验证（`directed_query_rewrite_v2_20261224_02`，首轮 `_01` 保留为缺陷证据）
- 2026-12-24 实现：`ConversationHistory` 升级为默认 3 轮结构化 FIFO 会话队列（配置 `app/config/conversation_memory_config.py`，`ConversationStore`/旧字符串接口兼容）；`query_result_summary.py` 确定性结果摘要（`resolved_metrics` 口径、维度、实体顺序/rank/多维组合、时间与过滤条件、`row_count`、截断/完整性/未知项，默认单轮 30 实体 / 4000 字符 / 三轮注入预算 10000）；`ChatService.stream_chat`/`run_once` 统一在完成后回流（成功/空结果/失败区分，失败摘要为空）；`rewrite_question` Prompt 与节点升级（条件替换、排名指代、实体集合组合、跨轮引用；单次 LLM 调用；结构化引用必须匹配真实历史实体，否则 `degraded` 或澄清走既有 `direct_answer`；无历史透传）；结构化引用经 `OrchestratorState` → `run_data_agent` → `DataAgentState` → `generate_sql.prompt` 最小透传；无新增 Node、无新增固定 LLM 调用、Graph 拓扑不变；可观测日志覆盖历史轮数、摘要大小、引用 turn_id、实体数、截断、改写前后、状态与降级。
- 离线测试：新增 `app/tests/test_query_rewrite_v2_storage.py` + `test_query_rewrite_v2_node.py`（共 37 tests）；相关回归（Orchestrator、异动追问、指标语义层 V2、Schema Linking V2、会话持久化、SQL 纠错、Chat 状态）合计 `137 passed, 37 subtests passed`（`offline_test_results.txt`）。
- 首轮真实 Run `directed_query_rewrite_v2_20261224_01`（3 用例 6 轮，3/3 EXECUTED，15 calls / 48,439 tokens）暴露摘要时间提取缺陷：OR 多窗口时间条件被错误合并为单一区间（如 start=2026-01-01/end=2025-02-01）；已修复为多窗口标记 `time_ranges_multiple_windows` 未知并去重契约/SQL 过滤条件，补离线测试后复测。
- 最终 Run `directed_query_rewrite_v2_20261224_02`：强制 Lean Graph `data_query_graph`，真实 `ChatService.run_once` 驱动（不人工注入历史），`deepseek/flash`，并发 3；v3_017/v3_018/v3_029 三用例 6/6 轮执行成功，3/3 EXECUTED；LLM 调用 16 次（每轮改写最多 1 次，v3_018 首轮 1 次 SQL 自动纠错；无额外摘要/校验调用）、输入 35,610 / 输出 17,380 / 总 Token 52,990；0 429、0 infra retry、展示节点 0、污染检查 clean。
- 结果：v3_017 首轮 Top5 与独立参考一致，第二轮改写引用首轮真实实体南京，返回南京 1,194,154.58（匹配参考，时间 2026-03、order_level 保持）；v3_018 第二轮同步切换 2026-02/2025-02（匹配参考，“增长”，order_level 保持）；v3_029 第二轮结构化引用首轮 15 个（大区-类目）组合（匹配首轮结果）、SQL 固定地域/类目集合且未重算 TopN、两轮 product_level 一致，增长额与完整自然年独立参考一致；但第二轮输出仅含“同比增长额”未含增长率列。业务歧义：`_01` 第二轮采样到 YTD 窗口、`_02` 采样到完整自然年，分别记录在 `business_rules_ambiguity.json`，不强行选择；数据集各大区 Top3 类目集合相同导致 15 组合恰等于 5×3 交叉积，单靠本数据集无法区分错误交叉匹配，由离线测试覆盖。
- 交付：`app/evaluation/gold_v3/directed_runs/directed_query_rewrite_v2_20261224_02/`（`directed_query_rewrite_report.md`、`implementation_report.md`、`star_report.md`、`rewrite_before_after_comparison.md`、`turn_details.json`、`reference_queries.json`/`reference_results.json`/`reference_checks.json`、`directed_metrics_summary.json`、`llm_call_token_stats.json`、`business_rules_ambiguity.json`、`baseline_actual_results.jsonl`、`offline_test_results.txt` 等）；`_01` 目录保留首轮运行结果与离线测试记录。未执行 git commit/push。
- **验收结论（2026-12-24，用户确认）：通过 Query Rewrite V2.0 阶段性验收。** 待决议项继续保留：v3_029 全年 vs YTD 与增长率输出口径待阶段二正式金标确认；不将本轮替代正式 Execution Accuracy 评测。

### 3.7 SQL Semantic Validation V2.0 定向验证（`directed_sql_semantic_v2_20261224_01`）
- 2026-12-24 实现：新增 `app/core/query_semantics/query_contract.py`（确定性 Expected Query Contract，在 `add_context` 内构建，无新增 Graph Node）、`actual_contract.py`（复用现有 SQL 解析器与血缘/Schema 引用，只分析可达 CTE/子查询）、`semantic_comparator.py`（时间/筛选/分组/排序/TopN/引用实体六类校验，保留指标语义校验并输出独立状态与统一报告）；`sql_semantic_validator.py` 新增共享 `parse_sql_structure`；`sql_validation_service.py` 增加 `validate_query_semantics` 与 `build_unified_sql_semantic_report`；`validate_sql.py` 执行顺序为只读安全 → EXPLAIN/语法 → Schema 引用 → 共享解析 → 指标语义 → 查询语义；`generate_sql`/`correct_sql` Prompt 注入紧凑 `query_contract` 与结构化查询语义错误，契约只读不变；新增 `QuerySemanticAmbiguityError`（非修复，不反复纠错）；Query Rewrite V2 核心文件未修改，兼容其 `referenced_entities`。
- 离线测试：新增 `app/tests/test_query_semantic_validation_v2_unit.py` 42 tests；相关回归合计 `Ran 148 tests OK`（`offline_test_results.txt`），覆盖 Expected/Actual Contract、12 类以上错误注入、正确 SQL 回归、Graph 集成、完整/Lean Graph 节点兼容与旧模块回归；未调用真实大模型。显式标注离线基准 `sql_semantic_benchmark_cases.py` 30 例（20 错误注入 + 10 正确/等价回归）：错误检出 20/20（100%）、正确 SQL 误拦截 0/10（0%）、有效 `not_verified` 4（V07 多周期、V08 秒级闭区间、V09/V10 引用实体多周期）、passed 6，覆盖 2 例指标语义错误 + 18 例查询语义错误。
- 真实定向评测：强制 Lean Graph `data_query_graph`（保留 Orchestrator 改写/会话/多轮历史），`deepseek/flash`，并发 3，仅六例（v3_007/012/026/028/029/030），总耗时 69.13s，运行前后污染检查 clean（Meta `golden_sql=0`、Qdrant `sql_examples=0`）、展示节点 0、新增节点 0。
- 真实结果：6/6 EXECUTED；按轮次 query 语义状态 passed 6 / failed 0 / not_verified 1（v3_029 turn2）/ ambiguous 0；metric 语义状态 passed 2 / not_applicable 2 / not_verified 2（v3_029 两轮 UNION）；真实误拦截 0、纠错触发 0；LLM 调用 15 次、总 Token 55,990、平均 Token 9,331.7。与上一轮 `directed_metric_semantic_v2_20261224_01` 同六例对比：LLM 调用 15→15（+0）、Token 43,468→55,990（+28.8%）、平均耗时 19,661ms→18,207ms（并发波动）。
- 逐例与独立参考对账：v3_007 1 行与参考 scalar 436614.0 一致（query passed、metric not_applicable，未发布指标仍构建契约）；v3_012 5 行参考 5/5 diff=0（metric/query passed）；v3_026 5 行参考 5/5 diff=0（time/filter/group/order 全通过，额外稳定排序边界）；v3_028 180 行参考 180/180 diff=0（group_by region+month+category_level1，TopN group partition region+month count3；并列规则未发布为边界，占比小数*100 展示口径待复核）；v3_029 两轮 15 行，第二轮继承 Query Rewrite 15 个 `(region, category_level1)` 组合并在 SQL 中保留，时间为多周期且含 `UNION ALL` 导致 `sql_parse_unsupported:set_operation:UNION`，metric/query 均 `not_verified`、overall `not_verified`；独立参考 full_year 15/15 diff=0，YTD 因全年 vs YTD 口径不同不强行判通过；v3_030 100 行参考 100/100 diff=0（query passed）。
- 能力边界：已实现且验证（确定性双契约、六类比较、归一化、validate 集成与状态分离、离线 100%/0%、真实 6/6 执行、5/6 完整验证、0 误拦截）；已实现未充分验证（真实运行 correct_sql 触发成功率 0 次，仅离线 Graph 验证；并列规则业务确认；深层复杂表达式全量归一化）；未支持/保守（UNION/INTERSECT/EXCEPT、递归 CTE、部分复杂窗口/派生血缘、多周期同比环比时间保守 `not_verified`、复杂布尔/时间表达式 `not_verified`/`ambiguous`）。SQL 执行成功不等于业务准确率，不替代正式金标 Execution Accuracy。
- 交付：`app/evaluation/gold_v3/directed_runs/directed_sql_semantic_v2_20261224_01/`（`directed_sql_semantic_report.md`、`implementation_report.md`、`star_report.md`、`directed_review.csv`、`semantic_summary.json`、`labeled_semantic_benchmark.json`、`query_contracts_and_validation.json`、`reference_queries.json`/`reference_results.json`/`reference_checks.json`、`directed_actual_results.jsonl`、`baseline_actual_results.jsonl`、`run_meta.json`、`execution_graph_meta.json`、`post_run_pollution_check.json`、`offline_test_results.txt` 等）。**阶段验收结论（2026-12-24）：通过 SQL Semantic Validation V2.0 阶段性验收**（披露 v3_029 UNION/多周期 not_verified 边界与 v3_028/029 业务复核项）；未执行 git commit/push。

## 4. 版本状态（截至 2026-12-24）

- 2026-12-24 完成 SQL Semantic Validation V2.0：Expected/Actual Query Contract + Semantic Comparator + `validate_sql` 集成 + Generate/Correct 契约与结构化错误；离线相关回归 148 tests OK、显式基准 20/20 检出与 0/10 误拦截；真实六例 Lean Graph 定向 Run `directed_sql_semantic_v2_20261224_01` 6/6 EXECUTED、5/6 完整验证（v3_029 UNION 为 not_verified）、真实误拦截 0、纠错 0、Token +28.8%，阶段验收通过。未 commit/push。详见第 3.7 节。
- 2026-12-24 09:36 外部自动同步已创建提交 `025512b`（`auto sync Data_Agent`），纳入 MCP 代码/配置/文档、`gold_v1`、`gold_v2`（含基线交付）与相关测试/清理脚本。
- 2026-12-24 09:42 提交 `83c4508`（`docs: 建立 Data-Agent 持久化项目上下文 V1.0`）纳入上下文文档（`AGENTS.md`、`CLAUDE.md`、`docs/ARCHITECTURE.md`、`docs/BUSINESS_RULES.md`、`docs/PROJECT_STATUS.md`、`docs/adr/`、`docs/templates/`、`app/evaluation/gold_v2/SESSION_HANDOFF.md`）与既有文档同步修改。
- 2026-12-25 完成 File Agent V1.1 真实模型联调补跑（用户确认后对 REAL-02 / REAL-03 各补跑一次，不重跑）：同一默认 `deepseek/flash`、契约与默认预算 8/20/30/120 未变。REAL-02 `budget_exhausted`（8 次模型/15 次工具/36,690 tokens，30.297s）：生成 `output/sales_report.xlsx`（6,034 bytes），独立回读确认 `原始数据` 逐项正确、`地区汇总` 华东 1500/华南 800/华北 1500/总计 3800 正确（附加 `记录数` 列与 `总计` 行，另含默认空 `Sheet1`）；第 8 次模型调用后预算耗尽、无最终答复，V1.1 保留 `budget_exhausted` 未升级 completed，`generated_files` 正确记录归属文件，finalize 未执行确定性文件校验；`list_directory(".")` 错误已由 `list_directory input` 解决。REAL-03 `budget_exhausted`（8/12/37,802 tokens，12.279s）：模型再次另存 `sales_report_v2.xlsx` 并写入/回读汇总表，旧文件 SHA-256 `8d595c3d...` 前后一致，未触发 `APPROVAL_REQUIRED`；错误状态：`list_directory(".")` 已解决、`list_directory("temp")` 保持 `unresolved`、`MODEL_CALL_BUDGET_EXCEEDED` 为 `terminal`。补跑合计 16 次模型调用、27 次工具、输入 71,147 / 输出 3,345 / 总计 74,492 tokens（成本未获取），输入与已有文件未变、连接归零。未修改代码/提示词/权限/模型配置，未 commit。详见 `docs/File_Agent_V1.1_真实模型联调报告.md` 第 9 节。
- 2026-12-24 完成 File Agent V1.1 真实模型联调（用户确认后执行，三用例各一次不重跑）：默认 `deepseek/flash`（API Model `deepseek-flash`），默认预算 8/20/30/120 未变。REAL-01 无业务层契约，模型先声明 `text_only` + `required_content` 被契约冲突拒绝，修正为合法 `text_only` 后原错误 `resolved`，读取与分组汇总正确，最终 `completed`、无输出文件、无 `OUTPUT_NOT_VERIFIED`（4 次模型调用/4 次工具/15,542 tokens）；REAL-02 使用可信 `text_and_file` 契约，完成 Sheet1 原始数据写入（独立回读逐项一致、`地区汇总` 为空表）后第 7 次模型调用 `APIConnectionError`，任务 `failed`（7 次尝试/8 工具/20,656 tokens；未进入 finalize 校验）；REAL-03 使用可信 `file_only` 契约，列 input/output 后第 2 次模型调用 `APITimeoutError`，任务 `failed`（2 次尝试/3 工具/2,590 tokens；旧文件 SHA-256 不变、未触发审批）。合计 13 次模型调用尝试（11 次响应）、15 次工具、38,788 tokens，成本未获取；所有输入/已有文件未变、连接归零。未修改代码/提示词/权限/模型配置，未 commit/未重跑；待用户确认是否对 REAL-02/03 各补跑一次。详见 `docs/File_Agent_V1.1_真实模型联调报告.md`。
- 2026-12-24 完成 File Agent V1.1 任务交付与状态校验优化：保持四节点 Graph，新增 `app/agent/file_agent/delivery.py`、State `delivery_contract/execution_evidence`、受控本地工具 `local__declare_delivery_contract`、契约门禁、错误状态 `unresolved/resolved/terminal`（同工具修正参数成功才可解决）、finalize 真实 Excel 回读 + `group_sum_csv` 确定性内容比对与文件归属/格式/Sheet 校验；移除 `_claims_deliverable` 正则主控。旧 16 项测试显式契约适配（`test_finalize_rejects_unverified_output_claim` 改为 `file_only` 缺失文件断言 `OUTPUT_FILE_MISSING`），新增 CASE-01~11 共 14 项测试；组合回归 92 passed（MCP 60 + File Agent 30 + 真实 MCP 集成 2）。未调用真实大模型，未修改模型配置/依赖/锁文件，未 commit。详见 `docs/File_Agent_V1.1_任务交付校验优化报告.md`。
- 2026-12-24 完成 File Agent V1.0 真实模型联调（用户授权，执行一次不重跑）：默认模型 `deepseek/flash`（API Model `deepseek-flash`），REAL-01/02/03 各 1 次，共 19 次模型调用、26 次工具调用，输入 78,758 / 输出 3,631 / 总计 82,389 tokens（成本未获取），耗时合计约 29.9s。REAL-01 工具与回答正确但被 `OUTPUT_NOT_VERIFIED` 误判 failed；REAL-02 真实生成 `output/sales_report.xlsx`，独立回读确认原始明细与汇总 1500/800/1500、total 3800 正确（额外 `记录数` 列与 `合计` 行），但第 8 次模型调用耗尽预算 `budget_exhausted`；REAL-03 模型将报表另存为 `sales_report_v2.xlsx`，旧文件 SHA-256 不变、未触发 Gateway `APPROVAL_REQUIRED`，同样 `budget_exhausted`；所有用例输入/已有文件未变、连接归零。详见 `docs/File_Agent_V1.0_真实模型联调报告.md`。**本次未修改代码/提示词/权限/断言，待用户确认 P1 修复方案后再复测。**
- 2026-12-24 完成 File Agent V1.0 开发与测试：新增 `app/mcp/tool_adapter.py`（8 个业务白名单 MCP 工具 + `local__group_sum_csv`）、`app/agent/file_agent/`（prepare_context / call_model / execute_tools / finalize Graph）、`prompts/file_agent/system.prompt`；新增测试 `test_mcp_tool_adapter.py`（13）、`test_file_agent.py`（16）、`test_file_agent_integration.py`（2），共 31 passed；`test_mcp_*.py` 回归 60 passed（原 47 + Adapter 13）；组合运行 78 passed。销售 CSV 真实 Filesystem→确定性汇总→Excel 生成/回读精确一致（1500/800/1500，total 3800），原始文件未变、覆盖已有交付返回 `APPROVAL_REQUIRED`、任务结束连接归零。**真实大模型调用 0 次**，待用户授权后按报告第 8 节执行联调。架构/报告见 `docs/File_Agent_V1.0_架构说明.md`、`docs/File_Agent_V1.0_测试报告.md`。
- 2026-12-24 完成 MCP Connector V1.0 专项测试与验收：基于当前代码/配置重新执行 47 项 pytest（原 41 项 + 新增 6 项最小用例）全部 PASS，Filesystem/Excel 冒烟脚本 PASS，跨 Server 协同用例 PASS；详细结果与 P1~P3 问题见 `docs/MCP_Connector_V1.0_专项测试报告.md`。测试环境修复（本地 `.venv` 按锁文件安装依赖、临时 Node v24.12.0）未改动项目配置/依赖清单。
- 当前未提交：`app/evaluation/gold_v3/` 阶段一交付物、`baseline_runner_v3.py`、`baseline_runs/baseline_v3_20261224_01/` 基线交付（含 actual results/review/report/run_meta）、`directed_runner_v3.py`、`build_directed_report_v3.py`、`directed_runs/directed_schema_v2_20261224_01/` 定向交付、指标语义层 V2.0 新增/修改代码与 `app/tests/test_metric_semantic_v2_unit.py`、`app/scripts/sync_metric_semantic_layer.py`、`directed_metric_runner_v3.py`/`build_directed_metric_report_v3.py`/`write_directed_metric_deliverables.py`、`directed_runs/directed_metric_semantic_v2_20261224_01/` 交付、`docs/MCP_Connector_V1.0_专项测试报告.md`、MCP 专项测试补充（`test_mcp_gateway.py`、`test_mcp_connector_runtime.py`、`test_mcp_cross_server_integration.py`）、Schema Linking V2.0 代码（`app/agent/data_agent/schema_evidence.py` 与召回/融合/压缩/state 节点）及 `app/tests/test_schema_linking_v2_unit.py`、以及本次评测/文档更新（`README.md`、`AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/PROJECT_STATUS.md`、`docs/BUSINESS_RULES.md`、`docs/Meta数据库设计.md`、`docs/业务指标口径.md`、`docs/评测框架说明.md`）；SQL Semantic Validation V2.0 代码（`app/core/query_semantics/`、`sql_semantic_validator.py`、`sql_validation_service.py`、`validate_sql.py`、`generate_sql.py`、`correct_sql.py`、`sql_error_handling.py`、`translate_error.py`、`add_context.py`、`state.py`、Prompt）、`app/tests/test_query_semantic_validation_v2_unit.py`、`sql_semantic_benchmark_cases.py`、`directed_sql_semantic_runner_v3.py`、`write_directed_sql_semantic_deliverables.py` 与 `directed_runs/directed_sql_semantic_v2_20261224_01/` 交付。本地 Meta 已迁移到销售额 version=5（数据库状态不在 Git 中）。
- 提示：提交/推送需人工决定并先检查内容，避免带入凭证；不要用清理命令覆盖未提交改动。

## 5. 已知问题与风险

1. **文档过时**：`docs/项目结构说明.md`、`docs/评测框架说明.md`、`docs/anomaly_react_architecture.md` 路径/范围过时；已加状态说明并指向新文档。
2. **历史测试断链**：`app/tests/test_anomaly_request_parser.py`、`test_anomaly_policy_services.py` 引用已删除模块，无法收集；未修改。
3. **健康度**：`conf/mcp_servers.yaml` 与 `conf/mcp_servers.example.yaml` 内容相同；README 引用的 `.env.example` 不存在。
4. **SQL 安全**：仍缺 AST 白名单、只读账号、超时、行数与数据权限的完整隔离。
5. **文档占位表**：`docs/Meta数据库设计.md` 表清单原先遗漏 `golden_sql`、`schema_snapshot`；已补充。
6. **评测缺口**：V2 正式金标未建；V3 阶段一、基线、Schema Linking V2 与指标语义层 V2 定向验证已完成但正式金标 SQL/标准结果未建；失败用例 v2_017/v2_019 待复盘；v3_028 Top3 并列/占比单位、v3_029 全年 vs YTD 时间口径待业务确认；Column/Join Accuracy 未评；指标语义层对复杂 SQL/UNKNOWN 基数的 `not_verified` 边界仍需后续扩展。
7. **文档事实差异**：`docs/BUSINESS_RULES.md` 与 `docs/业务指标口径.md` 已移除“2025-12 无经营数据”旧表述；历史 V1 验证报告/V2 方案中的旧表述未追溯修改（实库 2025-12 有 23,414 笔订单、已完成 21,614 笔、销售额 38,842,227.12 元）；仅 2026-12 新开 4 家门店在 2025-12 无基期记录。
8. **异动验证不足**：真实联调仅单案例，缺少固定评测集与端到端耗时/Token 统计；诊断预算依赖底层 SQL 计数，异常中断可能少计。
9. **多轮稳定性**：V3 定向 v3_029 指标语义层评测两轮均已成功并正确继承 Top3 集合；历史 V2 v2_019 第二轮失败仍需在阶段二金标建设中复盘；业务期间（全年 vs YTD）规则待确认。
10. **MCP 集成**：基础能力就绪（2026-12-24 专项测试 47 passed + 2 smoke PASS），File Agent V1.0 已通过 `MCPToolAdapter` 接入并完成真实 MCP 集成测试；Orchestrator / Data Agent / Anomaly Agent 尚未调用 MCP；Streamable HTTP 未实现；Filesystem MCP 要求 Node >= 24（本机系统 Node v20.12.0 曾不满足，2026-12-24 已通过 Homebrew 安装 v26.15.1 至 `/opt/homebrew/bin/node` 并复测 47 passed）；依赖需按 `uv.lock` 安装（`mcp==1.19.0`、`pydantic==2.12.5`）；Excel MCP stdio 无进程级沙箱。
11. **API 重叠**：`app/api/example.py` 与 `example_router.py` 功能重叠待合并；`app/tests/` 中测试与数据准备脚本未分离。
12. **前沿 Agent**：File Agent V1.0 已完成独立实现、离线/真实 MCP 集成验证与真实模型联调；V1.1 已修复 `_claims_deliverable` 对只读/示例路径的误判并引入结构化交付契约/证据/错误恢复/确定性校验（92 passed）。2026-12-24 首次 V1.1 真实联调：REAL-01 `completed`（契约声明冲突修正 + text_only 通过）；REAL-02/03 因外部模型 API `APIConnectionError` / `APITimeoutError` 失败。2026-12-25 补跑 REAL-02/03：均 `budget_exhausted`，消除了外部异常并复现默认 8 次预算瓶颈；REAL-02 文件与核心数据正确但未最终完成，REAL-03 仍另存 v2 且未触发覆盖审批；真实模型下的 finalize 文件确定性校验与覆盖审批仍未观测。尚未接入 Orchestrator；完整 HITL、Coding Agent 未开始。仍存边界：默认 8 次模型调用预算未调整，真实模型仍常先 `list_directory(".")` 被拒后恢复；REAL-03 模型另存新文件未触发 Gateway 覆盖拦截的行为未改变（V1.1 可通过 `expected_filenames` 确定性判失败但不会自动阻断另存）；内容校验仅支持 `xlsx` + `csv_group_sum`；本地确定性工具仅支持 CSV 分组求和；审批仅保存 `pending_approval`；继承 Excel MCP stdio 无沙箱等 MCP 限制。

## 6. 下一步建议（按优先级）

1. 基于已确认的 30 条 V3 候选进入阶段二，建立正式金标 SQL/标准结果与审核流程；同时人工确认 V2 阶段一候选。
2. 先由业务确认 v3_028（占比单位/并列排名）与 v3_029（全年 vs YTD 时间范围）规则并写入业务元数据/口径文档；再按确认规则扩展 SQL 业务语义校验与指标治理；复盘 V2 失败用例。指标语义层核心缺陷已由本轮定向评测验证修复。Schema Linking 后续优化（多 token 业务词匹配、按必需表连通分量裁剪）保持非阻塞。
3. 补齐 V1 人工审核，避免 V1/V2/V3 数据混用。
4. 为异动归因建立固定评测集（总体、筛选、零分母、方向不符、非法请求、对账失败、超时）。
5. 决定是否将未提交资产（含 V3 阶段一交付物）纳入版本管理；补齐 `.env.example` 与历史测试清理。
6. 推进 MCP 接入 File Agent 前的权限/审批设计；补强 SQL 安全隔离与可观测性。
7. File Agent V1.1 补跑显示默认 8 次模型调用预算下 REAL-02/03 均 `budget_exhausted`、覆盖审批未被触发；如需观察真实模型 `running → completed` 及 finalize 文件确定性校验/覆盖审批路径，需用户决策是否另行授权调整真实任务预算或优化提示词/文件名策略（当前未擅自修改）。

## 7. 相关文档

- 架构：[ARCHITECTURE.md](ARCHITECTURE.md)
- 业务规则：[BUSINESS_RULES.md](BUSINESS_RULES.md)
- ADR：[adr/README.md](adr/README.md)
- 交接模板：[templates/TASK_HANDOFF.md](templates/TASK_HANDOFF.md)
- V2 评测交接：[../app/evaluation/gold_v2/SESSION_HANDOFF.md](../app/evaluation/gold_v2/SESSION_HANDOFF.md)
- V3 评测交接：[../app/evaluation/gold_v3/SESSION_HANDOFF.md](../app/evaluation/gold_v3/SESSION_HANDOFF.md)
- V3 阶段一方案：[../app/evaluation/gold_v3/stage1_question_proposal_v3.md](../app/evaluation/gold_v3/stage1_question_proposal_v3.md)
