# Data-Agent 综合业务金标评测集 V3.0 会话交接（L4）

- 更新时间：2026-12-24
- 当前阶段：**阶段一候选已确认；真实 Baseline Run `baseline_v3_20261224_01` 已完成；Schema Linking V2.0 定向真实评测 `directed_schema_v2_20261224_01` 已完成；指标语义层 V2.0 开发、Meta 非破坏迁移、离线测试与定向真实评测 `directed_metric_semantic_v2_20261224_01` 已完成；Query Rewrite V2.0 开发、离线测试与 3 个多轮用例定向真实评测 `directed_query_rewrite_v2_20261224_02` 已完成（首轮 `_01` 保留为缺陷证据）；SQL Semantic Validation V2.0 开发、离线基准/回归测试与六例定向真实评测 `directed_sql_semantic_v2_20261224_01` 已完成；阶段二正式金标 SQL/标准结果建设尚未开始**
- 关联文档：`docs/PROJECT_STATUS.md`、`docs/ARCHITECTURE.md`、`docs/评测框架说明.md`、`app/evaluation/gold_v2/SESSION_HANDOFF.md`
- 约束：未生成正式 V3 金标 JSONL/CSV、未编写正式参考 SQL、未修改 V1/V2 评测资产、未写入 Meta `golden_sql`/Qdrant SQL 示例、未覆盖原 V3 Baseline；本轮 Schema Linking 与指标语义层开发、离线测试、本地 Meta 非破坏迁移与 10 例定向真实模型调用已获得用户明确授权；未 git commit/push。

## 1. 阶段一交付物（`app/evaluation/gold_v3/`）

| 文件 | 说明 |
| --- | --- |
| `stage1_candidate_questions_v3.csv` | 30 条候选问题完整字段：用例编号、难度等级、测试类别、业务场景、用户问题、历史对话、来源、原始用例编号、涉及数据表、JOIN 路径、关联表数量、核心业务口径、预期 SQL 技术能力、潜在边界问题、选择理由 |
| `stage1_question_proposal_v3.md` | 项目上下文/数据库审计、V1/V2 问题审计、难度分布、能力矩阵摘要、复用与淘汰理由、业务场景与系统缺陷覆盖、阶段二至四计划、待确认事项 |
| `stage1_sql_capability_matrix_v3.csv` | 能力/属性 × v3_001…v3_030 逐项覆盖矩阵（含覆盖数量与系统缺陷映射） |
| `stage1_source_screening_v3.csv` | V1/V2 共 40 条原题逐条处置（复用/淘汰及理由） |
| `baseline_runner_v3.py` | 真实端到端 Baseline Runner 适配层，最小化复用 `app/evaluation/gold_v2/baseline_runner.py`；仅覆盖 V3 输入/输出目录、人工复核标记、冒烟用例与报告模板，不改 V2 文件 |
| `directed_runner_v3.py` | Schema Linking V2 定向评测 Runner：运行期强制 `query_graph.py:data_query_graph`，保留 Orchestrator 改写/会话/多轮历史，采集实际 Graph、节点 trace、LLM 调用与 Schema 压缩快照 |
| `build_directed_report_v3.py` | 根据定向 Run 原始结果与独立参考查询生成复核 CSV、Schema 快照、对账明细与报告 |
| `baseline_runs/baseline_v3_20261224_01/` | 已完成真实 Baseline Run 交付：`baseline_actual_results.jsonl`、`baseline_review.csv`、`baseline_evaluation_report.md`、`run_meta.json` |
| `directed_runs/directed_schema_v2_20261224_01/` | Schema Linking V2 定向评测交付：`directed_evaluation_report.md`、`implementation_report.md`、`directed_actual_results.jsonl`、`directed_review.csv`、`schema_snapshots.json`、`reference_queries.json`、`reference_results.json`、`reference_checks.json`、`directed_metrics_summary.json`、`run_meta.json`、`execution_graph_meta.json`、`post_run_pollution_check.json`、`offline_test_results.txt` |
| `directed_metric_runner_v3.py` / `build_directed_metric_report_v3.py` / `write_directed_metric_deliverables.py` | 指标语义层 V2 定向 Runner（复用 Lean Graph 强制机制，采集 `resolved_metrics`、SQL 语义校验与每轮纠错/SQL）、客观汇总与交付报告生成 |
| `directed_runs/directed_metric_semantic_v2_20261224_01/` | 指标语义层 V2 定向评测交付：`directed_metric_semantic_report.md`、`star_report.md`、`implementation_report.md`、`directed_review.csv`、`directed_actual_results.jsonl`、`metric_semantic_summary.json`、`metric_semantic_selection_and_validation.json`、`reference_queries.json`/`reference_results.json`/`reference_checks.json`、`schema_snapshots.json`、`business_review_data_checks.json`、`post_run_pollution_check.json`、`offline_test_results.txt` 等 |
| `directed_query_rewrite_runner_v3.py` / `build_directed_query_rewrite_report_v3.py` | Query Rewrite V2.0 定向 Runner（仅 v3_017/v3_018/v3_029，强制 `data_query_graph`，真实 `ChatService.run_once`，采集改写状态/结构化引用/摘要/SQL/结果/LLM 统计）与交付报告生成脚本 |
| `directed_runs/directed_query_rewrite_v2_20261224_02/` | Query Rewrite V2.0 最终定向评测交付（`_01` 保留首轮缺陷证据）：`directed_query_rewrite_report.md`、`implementation_report.md`、`star_report.md`、`rewrite_before_after_comparison.md`、`turn_details.json`、`reference_queries.json`/`reference_results.json`/`reference_checks.json`、`directed_metrics_summary.json`、`llm_call_token_stats.json`、`business_rules_ambiguity.json`、`baseline_actual_results.jsonl`、`offline_test_results.txt`、`run_meta.json` |

## 2. 候选规模与分布（严格限定）

| 难度 | 测试类别 | 数量 | 占比 | 目标 |
| --- | --- | ---: | ---: | ---: |
| L1 | 基础查询 | 9 | 30.0% | 30% |
| L2 | 常规业务分析 | 12 | 40.0% | 40% |
| L3 | 高级分析 | 8 | 26.7% | 25% |
| L4 | 极限能力 | 1 | 3.3% | 5% |
| 合计 | — | 30 | 100% | 100% |

- L1+L2 = 21（70%）；L3+L4 = 9（30%）。
- 来源：V1 复用 13（43.3%）、V2 复用 11（36.7%）、新增 6（20.0%）。
- 30 条候选编号：`v3_001`–`v3_009`（L1）、`v3_010`–`v3_021`（L2）、`v3_022`–`v3_029`（L3）、`v3_030`（L4）。

## 2.1 Baseline Run `baseline_v3_20261224_01`（已完成）

- 授权与时间：用户确认 30 条候选并授权真实 Data-Agent 调用；运行 2026-12-24 10:28:48–10:33:25，wall time 277.4s；模型 `deepseek/flash`（`deepseek-flash`，DeepSeek-V4.1-Flash-1214）；Git commit `83c4508de32ec068781734d2616efc9fa7f43aef`；并发配置 5、实际最大 5；429/限流 0；基础设施重试 0；Agent/基础设施异常 0。
- 用例与调用：30/30 条（27 单轮 + 3 双轮），33 次用户级工作流调用；3 条冒烟（v3_001/v3_019/v3_030，并发 3）后其余 27 条并发 5。
- 污染隔离：运行前检查 `meta.golden_sql=0`、Qdrant `data_agent_sql_examples=0`、`data_agent_metric=2`、`data_agent_column=48`，`clean=true`；运行后复核仍为 `golden_sql=0`、`sql_examples=0`。
- 技术执行结果：SQL 生成 30/30；SQL 校验通过 29/30（96.67%）；首次执行成功 27/30（90.0%）；最终执行成功 29/30（96.67%）；`EXECUTED` 29、`SQL_VALIDATION_FAILED` 1（`v3_012`：无法生成合规 SQL，缺 `category_level1`）；自动纠错 2 条共 3 次、成功 2 条（`v3_005`、`v3_026`）。
- 分难度执行：L1 9/9（100%）、L2 11/12（91.67%）、L3 8/8（100%）、L4 1/1（100%）。
- 业务状态：`NOT_EVALUATED` 25、`REVIEW_REQUIRED` 5（`v3_006`、`v3_016`、`v3_024`、`v3_028`、`v3_029`）；**不输出 Execution Accuracy**（正式金标 SQL/标准结果尚未建立）。
- Schema Linking：Table Recall 平均 1.0；SQL 实际使用表召回率平均 0.9056；最终 SQL 缺预期表 4 条（`v3_012`、`v3_019`、`v3_026`、`v3_028`）；额外使用非预期表 1 条（`v3_007` 使用 `fact_order_detail`）；JOIN 路径召回 1.0，JOIN Accuracy `NOT_EVALUATED`；Column Recall 未定义。
- 性能资源：平均单条延迟 30,929.0ms；P50 28,251.57ms；P95 65,869.16ms；最大 97,816.06ms；LLM 调用 190 次；输入 Token 166,367；输出 Token 142,938；总 Token 309,305；缓存命中 22,778；API 成本 NULL（无价格表）。
- 疑似语义/口径问题观察（仅基线观察，非正式金标判分；阶段二需以 gold 口径复核）：
  - `v3_005` 优惠金额：最终 SQL 以 `CAST(NULL ...)` 占位，返回 `优惠金额合计: null`（独立只读核查 2025 已完成订单 `SUM(discount_amount)=75,485,741.27`）。
  - `v3_007` 商品总件数：模型使用 `COUNT(d.detail_id)` 返回 328,252（明细行数）；独立核查 2025 已完成订单 `SUM(total_item_quantity)=436,614`（`SUM(d.buy_quantity)` 同为 436,614）。
  - `v3_011` 促销类型：按 `promo_name` 分组返回 8 行，未按 `promo_type` 汇总为 4 类。
  - `v3_012` 商品类目：SQL 校验失败（缺 `category_level1`）。
  - `v3_019` 会员等级：最终 SQL `CAST(NULL AS CHAR)` 占位并只按大区返回 5 行，未按会员等级分组（应有 20 个区域×等级组合）。
  - `v3_020` 渠道×促销：按 `promo_name` 分组返回 32 行，未按 `promo_type` 汇总为 16 行。
  - `v3_026` 类目四表：返回 `error_message` 占位行（“缺少一级商品类目字段”），非业务结果。
  - `v3_027` 连续下降门店：返回 99 家去重门店，与独立核查 DISTINCT 门店数 99 一致。
  - `v3_028` 月度 Top3 占比：最终 SQL 为 `WHERE 1=0` + NULL 占位，返回 0 行。
  - `v3_029` 多轮类目同比：返回 15 行但以 `product_id`（SKU 编码）冒充类目，并按 `pay_amount / product_cnt` 分摊而非使用明细 `total_sales_amount`。
  - `v3_030` 六表综合：返回 6,547 行，按 `promo_name`、`product_id` 分组且使用订单 `pay_amount`，未按 `promo_type`、`category_level1` 与明细口径。
  - 比率表达观察：`v3_014`、`v3_018`、`v3_021`、`v3_025` 等返回小数比例（如 0.039574、0.3487、0.010039），与百分数展示口径不一致；阶段二需在 `comparison_config` 与 `business_rules` 中统一“比例/百分比”定义。
- 交付位置：`app/evaluation/gold_v3/baseline_runs/baseline_v3_20261224_01/`；报告已按 V3 实际候选用例数与 L1–L4 档位生成。

## 2.2 Schema Linking V2.0 定向评测 `directed_schema_v2_20261224_01`（已完成）

- 开发范围：优化关键词稳定顺序/去重；字段唯一 ID `table.column` 与多关键词证据聚合；新增 `app/agent/data_agent/schema_evidence.py` 融合字段语义、Meta 名称/业务别名/描述、枚举值、指标依赖、表关系、金标 SQL 弱辅助证据与展示/城市意图；重写 `filter_table_info.py` 实现动态必需字段保护、相关度排序、按 Schema 规模动态压缩、必需 JOIN 路径补齐、完整性检查/恢复/显式异常；`DataAgentState` 增加压缩可观测字段。完整与 Lean Graph 复用同一批节点，无新增 LLM 调用。
- 离线测试：`app/tests/test_schema_linking_v2_unit.py` 10/10 通过（覆盖多关键词聚合、跨表同名字段隔离、业务别名低分保护、指标/枚举保护、JOIN 路径、小/大 Schema 动态压缩、不可恢复显式异常、证据冲突/缺失元数据/无关指标、确定性、完整/Lean Graph 共享节点）；原始输出见定向 Run 的 `offline_test_results.txt`。
- 定向评测范围与执行：仅 10 例（v3_005/007/011/012/019/020/026/028/029/030）；强制 Lean Graph `data_query_graph`，保留 Orchestrator 改写/会话/多轮历史；模型 `deepseek/flash`；并发 3（冒烟 3 例 v3_005/v3_012/v3_019 后其余 7 例，同一 Run ID 续跑，不重复冒烟）；`actual_graph=data_query_graph`，所有用例展示节点执行 0；10/10 EXECUTED；LLM 23 次、总 Token 82,030、429=0、infra retry=0；总 wall 128.6s；运行前后污染检查 clean（golden_sql=0、Qdrant sql_examples=0）。
- 关键结果：必需字段压缩后保留率全部 100%、必需 JOIN 路径全部完整、无 Schema 完整性异常；状态 RESOLVED 5（v3_005/007/011/019/020）、PARTIALLY_RESOLVED 3（v3_012/026/030）、REVIEW_REQUIRED 2（v3_028/029）、NOT_RESOLVED/REGRESSION 0。
- 剩余问题（均非 Schema Linking 召回/压缩范围，未追加 Schema Linking 修复与复测）：
  1. v3_012：category_level1 已保留并使用，但 JOIN 明细后仍 `SUM(fo.pay_amount)`，1:N 重复累计；应使用 `SUM(fod.total_sales_amount)`。
  2. v3_026/028/030：字段与维度均正确且结果与独立参考数值一致，但 SQL 使用 `fo.pay_amount * detail_share` 分摊，偏离规范“商品/类目口径 `SUM(fact_order_detail.total_sales_amount)`”；属 SQL 业务语义/指标治理。
  3. v3_029：多轮类目继承与 `SUM(total_sales_amount)` 金额粒度已修复，按系统日期 2026-12-24 的 YTD 窗口结果与 YTD 参考一致；YTD vs 完整自然年和 Top3 并列规则存在业务口径歧义，标记 REVIEW_REQUIRED。v3_028 同时存在 Top3 并列口径复核项。
- 观察与建议：查询“一级商品”未直接命中已发布别名“一级类目”，`category_level1` 依赖高语义相关度排序保留；建议后续增加多 token 业务词匹配/更稳健必需保护，并按必需表连通分量做表级裁剪。`docs/BUSINESS_RULES.md` 中“2025-12 无经营数据”文档差异仍未修订。
- 交付位置：`app/evaluation/gold_v3/directed_runs/directed_schema_v2_20261224_01/`；独立只读参考查询与执行结果已保存在该 Run 目录，未写入生产检索库、未覆盖原 Baseline。

## 2.3 指标语义层 V2.0 定向评测 `directed_metric_semantic_v2_20261224_01`（已完成）

- 范围与实现：Meta `metric_info` 多口径与非破坏迁移已应用到本地 Meta/Qdrant（`sales_amount` version=5，`order_level` 默认 + `product_level`，`order_count` legacy 兼容；5 条 table_relation `MANY_TO_ONE`）；`metric_resolver.py` 在 `merge_retrieved_info` 内部确定性解析并补齐必需表/字段；Graph 合并且共享 `build_schema_context`（核心节点净减 1）；SQL 生成/纠错共用 `resolved_metrics`；`sql_semantic_validator.py` 接入 `validate_sql`（不新增 Node/LLM/Embedding）。
- 离线测试：新增 28 tests（`app/tests/test_metric_semantic_v2_unit.py`）；相关 6 模块 `Ran 85 tests OK`，原始输出见 Run 内 `offline_test_results.txt`。
- 定向真实评测：仅 10 例（重点 v3_012/v3_026/v3_028/v3_029/v3_030；回归 v3_005/v3_007/v3_011/v3_019/v3_020）；Lean Graph `data_query_graph`、`deepseek/flash`、并发 3；前后污染检查 clean（golden_sql=0、Qdrant sql_examples=0）；10/10 EXECUTED；所有用例展示节点 0；LLM 23 次、输入 53,646 / 输出 11,493 / 总 Token 65,139；平均延迟 16,725.15ms、P95 39,017.65ms；0 纠错。
- 真实结果：口径选择 10/10 正确；SQL 语义校验 passed 8 + not_applicable 2（v3_005/v3_007 无指标）+ failed 0 + not_verified 0；必需字段保留率 100%、必需 JOIN 路径完整；独立参考对账 9 例归一化一致 + v3_029 匹配完整自然年参考（15/15 行）。
- 缺陷状态：**已完全修复 8**（v3_005/007/011/012/019/020/026/030）；**部分修复 0**；**未解决 0**；**业务待复核 2**（v3_028 占比单位小数比例 0.48 vs 参考百分比 48.0、Top3 并列规则；v3_029 本轮完整自然年 vs 上一轮系统日期 YTD，且并列规则未发布）；**回归 0**。重点修复：v3_012 不再重复累计，v3_026/028/030 不再分摊（直接 `SUM(fact_order_detail.total_sales_amount)`），v3_029 两轮继承 Top3 与商品明细口径。
- 业务数据核查：2026 年大区×月 Top3 边界并列组数 0；2026 年大区 Top3 并列组数 0（当前数据 ROW_NUMBER/DENSE_RANK 结果一致，但规则仍需业务发布确认）。
- 交付位置：`app/evaluation/gold_v3/directed_runs/directed_metric_semantic_v2_20261224_01/`；未覆盖 `directed_schema_v2_20261224_01`，未写入生产检索库；详见该目录 `directed_metric_semantic_report.md`、`star_report.md`、`implementation_report.md`、`directed_review.csv`、`reference_checks.json`。

## 2.4 Query Rewrite V2.0 定向评测 `directed_query_rewrite_v2_20261224_02`（已完成）

- 开发范围：`ConversationHistory` 升级为默认 3 轮结构化 FIFO 会话队列（`ConversationMemoryConfig` 集中配置，旧字符串接口与 `ConversationStore` 兼容）；`query_result_summary.py` 确定性结果摘要（30 实体 / 4000 字符 / 三轮注入预算 10000，截断显式标记）；`ChatService` 流式/非流式统一完成后回流（成功/空结果/失败区分）；`rewrite_question` Prompt 与节点升级（条件替换、排名指代、实体集合组合、跨轮引用；单次 LLM 调用；结构化引用校验失败降级或澄清，澄清走既有 direct_answer）；结构化引用经 Orchestrator/Data Agent State 最小透传到 `generate_sql.prompt`；无新增 Node、无新增固定 LLM 调用、Graph 拓扑不变；可观测日志覆盖历史轮数、摘要大小、引用 turn_id、实体数、截断、改写前后、状态与降级。
- 离线测试：新增 `app/tests/test_query_rewrite_v2_storage.py`、`app/tests/test_query_rewrite_v2_node.py`（37 tests）；相关回归 137 passed、37 subtests passed（`offline_test_results.txt`）。
- 首轮 Run `directed_query_rewrite_v2_20261224_01`：3 用例 6 轮 3/3 EXECUTED，15 calls / 48,439 tokens；暴露 OR 多窗口时间条件被错误合并为单一区间缺陷（已修复为 `time_ranges_multiple_windows` 未知并去重过滤条件，补离线测试）。`_01` 保留为缺陷证据，并记录 v3_029 第二轮采样为 YTD 窗口。
- 最终 Run `directed_query_rewrite_v2_20261224_02`：仅 v3_017/v3_018/v3_029（6 轮），强制 `query_graph.py:data_query_graph`，真实 `ChatService.run_once`（不人工注入历史），`deepseek/flash`，并发 3；6/6 轮 EXECUTED；LLM 16 次、输入 35,610 / 输出 17,380 / 总 Token 52,990；0 429、0 infra retry、污染检查 clean。
- 结果：v3_017 第二轮引用首轮 Top5 实体南京并返回 1,194,154.58（匹配独立参考，2026-03/order_level 保持）；v3_018 第二轮同步切换 2026-02/2025-02（匹配独立参考，“增长”，order_level 保持）；v3_029 第二轮引用首轮 15 个（大区-类目）组合（匹配首轮结果），SQL 固定集合、未重算 TopN，两轮 product_level 一致，增长额与完整自然年参考一致；第二轮未输出增长率列。v3_029 全年 vs YTD 尚未确认，`_01`（YTD）与 `_02`（完整自然年）分别记录在 `business_rules_ambiguity.json`，不强行选择。
- 交付位置：`app/evaluation/gold_v3/directed_runs/directed_query_rewrite_v2_20261224_02/`；详见 `directed_query_rewrite_report.md`、`implementation_report.md`、`star_report.md`、`rewrite_before_after_comparison.md`、`turn_details.json`、`reference_checks.json`、`llm_call_token_stats.json`、`business_rules_ambiguity.json`。
- **验收结论（2026-12-24，用户确认）：通过 Query Rewrite V2.0 阶段性验收。** 未决业务口径（v3_029 全年 vs YTD、是否输出增长率列）保留为阶段二正式金标前确认事项；本轮不计算 Execution Accuracy。

## 2.5 SQL Semantic Validation V2.0 定向评测 `directed_sql_semantic_v2_20261224_01`（已完成）

- 实现：`app/core/query_semantics/`（`query_contract.py`、`actual_contract.py`、`semantic_comparator.py`），`add_context` 内确定性构建 Expected Contract（不新增 Node），`validate_sql` 集成查询语义校验与统一报告（与指标语义状态分离），`generate_sql`/`correct_sql` 注入紧凑契约与结构化查询语义错误；未修改 Query Rewrite V2 核心、未新增固定 LLM/Embedding 调用、未修改金标资产、未向生产检索库注入答案。
- 离线：`app/tests/test_query_semantic_validation_v2_unit.py` 42 tests，相关回归合计 148 tests OK；显式标注基准 30 例（20 错误注入 + 10 正确回归）检出 20/20、误拦截 0/10、有效 not_verified 4。
- 真实：Lean Graph `data_query_graph`，`deepseek/flash`，并发 3，六例（v3_007/012/026/028/029/030）6/6 EXECUTED；query 状态 passed 6 / failed 0 / not_verified 1（v3_029 UNION）/ ambiguous 0，真实误拦截 0、纠错 0；LLM 15 次、总 Token 55,990（较上一轮 +28.8%），新增节点 0；污染检查 clean。
- 独立参考对账：v3_007/012/026/028/030 全量一致（v3_028 占比单位与并列规则、v3_029 YTD/全年口径列业务复核）；v3_029 UNION 保守 not_verified，full_year 参考 15/15 一致。
- 验收结论（2026-12-24）：通过 SQL Semantic Validation V2.0 阶段性验收；未支持 UNION/INTERSECT/EXCEPT、递归 CTE 等复杂 SQL 保持 `not_verified`，不替代正式金标 Execution Accuracy。
- 交付：`app/evaluation/gold_v3/directed_runs/directed_sql_semantic_v2_20261224_01/` 下报告、独立参考对账、契约与校验记录、benchmark、benchmark/offline 结果及 `labeled_semantic_benchmark.json`、`semantic_summary.json`、`query_contracts_and_validation.json`。

## 3. 阶段一审计要点（以真实产物/实库为准）

- DW MySQL 8.0.46 只读核查：6 表行数 `fact_order`=426,758、`fact_order_detail`=695,373、`dim_user`=3,000、`dim_product`=240、`dim_store`=120、`dim_promotion`=8；`pay_time` 2025-01-01 09:02:09 至 2026-12-31 21:58:30（24 个自然月）。
- 已发布指标：`sales_amount` v5 published（`order_level`/`product_level`，default `order_level`）、`order_count` v1 published（legacy 单口径）；Meta `golden_sql`=0、Qdrant `data_agent_sql_examples`=0、`data_agent_metric`=2、`data_agent_column`=48。
- V1：20 条，`VALIDATED` 20/20，V1 线上 MySQL 复核 20/20；人工审核状态全部 `PENDING`；原难度 简单 3/中等 15/困难 2。复用 V1 仅复用问题与场景，不直接复用审核状态/金标结论。
- V2：20 条候选，V2 原 L2 4 / L3 10 / L4 6（L3+L4=80%）；基线 `baseline_v2_20261223_01` 已完成：SQL 生成 20/20、校验通过 18/20、最终执行 18/20、`EXECUTED` 18、`SQL_VALIDATION_FAILED` 2（v2_017、v2_019）、业务正确性 `NOT_EVALUATED` 13 / `REVIEW_REQUIRED` 7、10 条缺预期表。
- 基线暴露的系统性缺陷及 V3 保留用例：
  - Schema Linking 关键字段丢失（`category_level1`/`user_level`）：v3_019、v3_026、v3_028、v3_029、v3_030
  - 会员等级/商品类目必要维度遗漏：v3_019、v3_028、v3_029、v3_030
  - 促销类型 vs 促销名称混淆：v3_011、v3_020、v3_030
  - 订单金额 vs 商品明细金额混淆：v3_012、v3_026、v3_028、v3_029、v3_030
  - 一对多 JOIN 重复累计：v3_012、v3_026、v3_028、v3_029、v3_030
  - 多轮上下文继承错误：v3_017、v3_018、v3_029
- **审计发现文档差异**：`docs/BUSINESS_RULES.md`、`docs/业务指标口径.md` 原有“2025-12 无经营数据”与实库不符；实库 2025-12 有 23,414 笔订单，其中已完成 21,614 笔、销售额 38,842,227.12 元；无 2025-12 数据的是 2026-12 南昌新开 4 家门店（S0117–S0120）的基期记录。两份当前规则文档已修订；历史 V1 验证报告/V2 方案未追溯修改。

## 4. 人工确认事项（进入阶段二前）

1. 确认 30 条候选问题、难度分布（9/12/8/1）、V1/V2 复用/淘汰与新增理由；如需调整，保持总数 30 与各难度数量不变。
2. 确认新增 L1 题口径：v3_005 使用 `discount_amount`；v3_006 按全部订单状态统计笔数（不套用 `order_count` 固定过滤已完成）；v3_007 使用订单级 `total_item_quantity`；v3_008 实付金额严格大于 5000；v3_009 最高月并列按月份升序。
3. 确认 v3_028 与 v3_029 的 Top3 并列规则统一（`DENSE_RANK` 可能多于 3 条 vs `ROW_NUMBER` 固定 3 条）；确认多轮历史对话格式与生产调用对齐。
4. 确认 v3_016 空结果（0 行）判分口径；确认 v3_024 `NULL` 基期口径（V2 基线该题 `REVIEW_REQUIRED`）。
5. 核实“2025-12 无经营数据”文档表述并做文档同步（不影响已发布指标定义）：`docs/BUSINESS_RULES.md`、`docs/业务指标口径.md` 已修订移除旧表述，历史 V1/V2 报告未追溯修改。
6. **人工确认通过前不进入阶段二，不编写正式 gold SQL，不启动真实模型批量调用。**

## 5. 下一步（人工确认后执行）

1. **阶段二**：生成 `text2sql_gold_v3.jsonl`、`text2sql_gold_review_v3.csv`、`gold_dataset_validation_report.md`；编写 30 条 MySQL 8.0 gold SQL；只读执行真实 MySQL 生成 expected_result；复杂题采用独立 SQL/Python 交叉验证；记录 `source_case_id` 与复用依据；V1 复用题独立复核（V1 仍 PENDING）。
2. **阶段三**：每批 5 条共 6 批人工审核；状态 `PENDING/APPROVED/REJECTED/REVIEW_REQUIRED`；未审核通过不得计入 Execution Accuracy。
3. **阶段四**：优先复用 `app/evaluation/gold_v2/baseline_runner.py`（必要时提最小改造方案），正式金标审核完成后运行真实端到端评测；默认并发 5；独立 Run ID；断点续跑；基础设施重试；评测前污染检查 `golden_sql=0`、Qdrant `sql_examples=0`、ES/提示词/示例隔离；不覆盖历史 run、不删除生产数据。
4. **业务语义/指标治理后续**：指标语义层 V2.0 已落地多口径、Resolver、语义校验与定向验证；剩余先由业务确认 v3_028（占比小数比例/百分比展示单位、TOP3 `ROW_NUMBER` vs `DENSE_RANK` 并列）与 v3_029（“2026年”完整自然年 vs 系统日期 2026-12-24 YTD、同比时间范围）规则，再固化为业务规则/元数据，不在规则未确认前硬编码单题。
5. **Schema Linking 后续优化（非阻塞）**：多 token 业务词匹配/高相关语义字段保护、按必需表连通分量裁剪跨表候选字段、补充更大规模候选 Schema 真实回归。
6. 更新 `PROJECT_STATUS.md`、`评测框架说明.md`、相关索引与 `SESSION_HANDOFF.md`。

## 6. 恢复工作前检查清单

1. 读取本文件 + `stage1_question_proposal_v3.md` + `stage1_candidate_questions_v3.csv` + `stage1_sql_capability_matrix_v3.csv`。
2. 确认是否已获得人工对 30 条候选的确认记录；未确认则保持阶段一待命。
3. 核对当前 Git 状态、MySQL/Meta/Qdrant/ES 数据状态与指标版本（`sales_amount` v5 / `order_level` + `product_level` / default `order_level`、`order_count` v1 legacy、5 条 table_relation cardinality=`MANY_TO_ONE`）。
4. 确认污染隔离：`meta.golden_sql=0`、Qdrant `data_agent_sql_examples=0`、`data_agent_metric=2`、`data_agent_column=48`。
5. 若进入阶段四，记录环境（Git commit、模型配置、数据行数/范围、并发、限流降级）与独立 run_id；不得覆盖已有 V2/V3 run。

## 7. 约束与禁止事项

- 不得修改 V1（`app/evaluation/gold_v1/`）与 V2（`app/evaluation/gold_v2/`）评测数据、答案与基线交付。
- 未经明确授权，不得进入阶段二、不得启动正式评测/大规模模型调用、不得修改生产 Agent 逻辑或已确认指标口径。
- 不得自动提交或推送 Git。
- 不得将 V3 题/标准答案写入 Meta `golden_sql` 或 Qdrant SQL 示例库后再跑评测；不得为隔离擅自删除生产数据。
- 不得用聊天记忆替代本文件与真实产物；进度以新产物/报告为准。
