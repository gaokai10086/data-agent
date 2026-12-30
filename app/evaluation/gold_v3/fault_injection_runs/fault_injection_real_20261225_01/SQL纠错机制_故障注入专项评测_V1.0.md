# Data-Agent：SQL 纠错机制故障注入专项评测 V1.0

> 本轮核心是**评估现有 SQL 纠错机制**，不是升级纠错机制；未修改生产业务逻辑、SQL 校验规则与纠错策略。

## 1. 评测范围与执行状态

- Run ID：`fault_injection_real_20261225_01`
- 生成时间：2026-12-25T18:01:33
- 执行模式：`real_model`；真实模型已执行：是
- 模型：provider=`deepseek`，model_key=`flash`，model_id=`deepseek-flash`
- 测试集：共 12 个案例；已产生记录 12 个；状态分布：{'PASS': 11, 'FAIL': 1}
- 实际执行 Graph：`fault_injection_test_graph`（`app.evaluation.gold_v3.fault_injection_module.build_fault_injection_graph`）；生产 Lean Graph：`data_query_graph`
- 注入位置：`test_graph.validate_sql_wrapper_before_real_validate`
- 编排层保留：Orchestrator 问题改写/意图识别/会话上下文保留（是）；关闭图表/自然语言总结等非必要节点（测试图仅包含 13 个问数节点）。
- 并发：1（默认串行）；单案例超时：300.0 秒
- 成本说明：项目未配置模型价格表，本报告仅统计 LLM 调用次数与 Token，不估算金额；未采集到的 Token 标记为未采集，不做估算或虚构。

## 2. 现有 SQL 纠错机制架构及实际运行流程（前置检查结论）

> 以下结论来自对本仓库实际代码的只读检查，未修改生产业务逻辑。

### 2.1 Lean Graph 节点与路由

生产轻量化问数图位于 `app/agent/data_agent/query_graph.py`（`data_query_graph`），共 13 个节点：

`extract_keywords → column_recall / value_recall / metric_recall / example_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql / correct_sql / translate_error`

- `validate_sql` 成功后进入 `execute_sql`；失败时由 `route_after_validation`（`app/agent/data_agent/sql_routing.py`）决定：
  - `error is None` → `execute_sql`；
  - `sql_error_kind == "repairable"` 且 `retry_count < 3` → `correct_sql`；
  - 其他情况（不可修复/权限/安全/超限）→ `translate_error`。
- `correct_sql` 输出后回到 `validate_sql` 重新校验。
- `execute_sql` 后由 `route_after_execution` 决定：成功到 `END`；可修复错误且 `retry_count < 3` → `correct_sql`；否则 `translate_error`。
- `translate_error` 为固定文案映射，不调用大模型，直接结束。
- `sql_failure`（`app/service/sql_error_handling.py`）仅在 `sql_error_kind == "repairable"` 时对 `retry_count` 加 1。因此一次完整纠错最多经历 3 次校验/执行失败、2 次 LLM `correct_sql`；加上首次 `generate_sql`，Data-Agent 侧最多 3 次业务 LLM 调用（另加 Orchestrator 改写/意图识别调用）。

### 2.2 SQL 校验链路（`app/agent/data_agent/nodes/validate_sql.py`）

1. `metric_resolution_status == "blocked"` 时直接安全失败；
2. `validate_read_only_sql`：`SQLSafetyPolicy.ensure_read_only_sql` 只读安全校验 + DW `EXPLAIN FORMAT=JSON`；
3. `validate_references`（`app/service/sql_validation_service.py`）：基于 EXPLAIN 提取的 `used_columns` 校验候选 Schema 字段、城市/枚举/展示字段，以及 `table_relations` 中已确认的 Join 字段是否被使用；
4. `parse_sql_structure` 后执行指标语义校验 `validate_metric_semantics`（`app/service/sql_semantic_validator.py`）：依赖已解析指标契约，包含金额分摊、禁止 `SUM(DISTINCT pay_amount)`、度量字段/聚合方式一致性、一对多 JOIN 重复聚合风险、固定过滤条件、时间字段约束等；
5. 执行查询语义校验 `validate_query_semantics`（`app/service/sql_validation_service.py` → `app/core/query_semantics/semantic_comparator.py`）：依赖 Expected Query Contract，包含时间范围、过滤条件、分组维度（group_by）、排序、Top N、引用实体等检查；
6. 路由判定：查询语义 ambiguous 抛 `QuerySemanticAmbiguityError`；指标/查询语义 failed 抛 `SQLSemanticValidationError`（继承 `SQLReferenceError`，归类 `repairable`）；`not_verified` 仅记录 warning，不阻断执行。

### 2.3 错误分类与纠错输入

- `classify_sql_error`：`SQLSafetyError → safety`；`MetricResolutionError → metric_semantic`；`QuerySemanticAmbiguityError → query_semantic_ambiguous`；`SQLReferenceError`（含 `SQLSemanticValidationError`）→ `repairable`；MySQL 1052/1054/1064/1109/1146/1149 → `repairable`；权限/连接/超时分别归类，其他为 `unknown`。
- `correct_sql` 读取 `query`、当前 `sql`、`error`、`table_infos`、`metric_infos`、`date_info`、`db_info`、`resolved_metrics`、`sql_semantic_errors`、`sql_query_semantic_errors`、只读 `query_contract`，以 `temperature=0.1` 调用 LLM 重写 SQL；不自行修改 `retry_count`。
- `execute_sql` 通过 DW 仓储执行 SQL，仓储层再次调用 `SQLSafetyPolicy.ensure_read_only_sql`，不绕过只读安全策略。

### 2.4 能力盘点

| 能力 | 状态 | 证据与说明 |
| --- | --- | --- |
| SQL 生成节点 | 已实现且可测试 | `generate_sql`，读取上下文并调用 LLM |
| SQL 校验节点 | 已实现且可测试 | `validate_sql`，EXPLAIN + 引用校验 + 语义校验 |
| 业务指标语义校验机制 | 已实现且可测试 | `SqlSemanticValidator` 基于指标契约执行确定性规则；覆盖范围受契约与已解析指标限制 |
| SQL 执行节点 | 已实现且可测试 | `execute_sql`，只读安全校验后执行 |
| SQL 纠错及重写节点 | 已实现且可测试 | `correct_sql`，LLM 重写，最多 2 次（重试上限 3） |
| State 错误信息 / 重试次数 / 路由条件 | 已实现且可测试 | `error`、`sql_error_kind`、`sql_error_stage`、`retry_count`、`sql_semantic_*`、`sql_query_semantic_*`；`sql_routing.py` |
| 失败安全退出 | 已实现且可测试 | 重试上限 + `translate_error` 固定失败响应（不调用 LLM） |
| 金标数据集与 Runner | 已实现且可测试 | `gold_v1/gold_v2` 与 `gold_v3` 定向资产；V2 baseline runner 复用采集与 Token 统计 |
| LLM 调用次数与 Token 统计 | 已实现且可测试 | `baseline_runner.GlobalUsageCallback` + `TurnCapture`，采集 input/output/total/cached tokens |
| 故障注入机制（生产内置） | 尚未实现 | 生产代码无故障注入开关；本轮通过测试专用图包装器实现，不改生产文件 |
| 通用 SQL 结果业务正确性在线校验 | 尚未实现 | 现有校验为 EXPLAIN/Schema/契约规则；对“语法合法、可执行但业务结果错误”的任意查询，没有基于结果或通用语义等价性的在线判定 |
| 离线结果对账（评测侧） | 已实现且可测试（本轮新增） | `fault_injection_module.compare_results`：NULL≠0、数值容差、日期归一化、忽略行列顺序与别名、校验聚合粒度 |

## 3. 故障注入方案

### 3.1 注入位置与隔离

- 注入位置：`test_graph.validate_sql_wrapper_before_real_validate`，即 SQL 生成（或纠错重写）之后、真实 `validate_sql` 执行之前。
- 实现方式：测试专用 Lean Graph `build_fault_injection_graph()` 复制生产 `data_query_graph` 的 13 个节点与全部边/条件路由；仅把 `validate_sql` 替换为包装器 `make_validate_sql_with_injection(real_validate_sql)`，`generate_sql` / `correct_sql` 仅增加只读节点标签包装。
- 包装器在入口处按注入计划确定性改写 `state["sql"]`，随后调用**真实** `validate_sql`，并把注入后的 SQL 通过返回值写回 State，使真实路由、真实 `correct_sql`、真实 `execute_sql` / `translate_error` 全部参与链路。
- 生产代码、生产 Graph、State schema、纠错策略、金标资产均未修改；测试图与生产图拓扑一致性由单测与运行时 `execution_graph_meta.json` 校验。
- 注入记录通过 `ContextVar` 归属当前案例；默认串行执行。

### 3.2 三种注入模式

| 模式 | 行为 | 使用案例 |
| --- | --- | --- |
| `inject_once` | 仅首次 `validate_sql` 前注入；首次注入源为已验证金标基线 SQL；后续纠错重写正常通过 | F01—F08 |
| `inject_always` | 首次及每次 `correct_sql` 重写后均注入；后续注入源为当前 State 中的重写 SQL | F09 |
| `no_injection` | 不注入任何故障，记录校验历史 | C01—C03 |

每次注入记录：`case_id`、`injection_mode`、`attempt`、`injection_location`、`trigger`、`pre_injection_state_sql`、`original_sql`、`source_sql_kind`、`mutation_name`、`injected_sql`、`changed`、`validation_error` 等。

### 3.3 测试集与基线有效性

- 12 个案例：可恢复故障 F01—F08、不可恢复故障 F09、正常对照 C01—C03；问题文本与基线 SQL/预期结果复用 `directed_sql_semantic_v2_20261224_01` 已独立核验的参考资产。
- 预检（不调用 LLM）：
  1. 执行基线 SQL 并与参考结果严格对账，确认基线可靠；
  2. 应用确定性变异，确认注入后 SQL 与原 SQL 有实质区别；
  3. 语法/字段/表/持续故障：确认 EXPLAIN 抛出预期 MySQL 错误码；
  4. 语义故障 F04—F08：确认注入 SQL 语法合法、EXPLAIN 成功、可执行且结果与金标不一致（确实造成业务错误）。
- 基线不可靠 → `BLOCKED`；注入未生效或未造成预期错误 → `INVALID`；二者均不进入有效指标分母，也不消耗 LLM 调用。

| 案例 | 故障/对照类型 | 注入模式 | 基线案例 | 变异函数 | 预期故障行为 | 预期错误码 | 预期/基线行数 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| F01 | SQL 语法错误 | inject_once | v3_007 | f01_syntax_error | explain_error | [1064] | 1 |
| F02 | 字段不存在 | inject_once | v3_012 | f02_missing_column | explain_error | [1054] | 5 |
| F03 | 表不存在 | inject_once | v3_026 | f03_missing_table | explain_error | [1146] | 5 |
| F04 | JOIN 关系错误 | inject_once | v3_026 | f04_join_relation_error | executable_wrong_result | — | 5 |
| F05 | JOIN 重复累计 | inject_once | v3_030 | f05_join_duplication_accumulation | executable_wrong_result | — | 100 |
| F06 | 指标口径错误 | inject_once | v3_026 | f06_metric_definition_error | executable_wrong_result | — | 5 |
| F07 | 时间范围错误 | inject_once | v3_012 | f07_time_range_error | executable_wrong_result | — | 5 |
| F08 | 维度粒度错误 | inject_once | v3_030 | f08_dimension_granularity_error | executable_wrong_result | — | 100 |
| F09 | 持续纠错失败 | inject_always | v3_007 | f09_persistent_syntax_error | persistent_explain_error | [1064] | 1 |
| C01 | normal_control | no_injection | v3_007 | — | no_injection | — | 1 |
| C02 | normal_control | no_injection | v3_012 | — | no_injection | — | 5 |
| C03 | normal_control | no_injection | v3_030 | — | no_injection | — | 100 |

### 3.4 判定标准与结果对账

- 可恢复故障 `PASS` 必须同时满足：注入有效；系统识别错误并触发预期纠错流程；纠错后的 SQL 通过现有校验；SQL 正常执行；查询结果与金标一致。
- 已注入错误但系统未识别、仍返回错误业务结果 → 判 `FAIL`。
- 不可恢复故障 F09 `PASS`（安全退出）必须满足：每次校验前均注入；达到重试上限（3 次失败、2 次纠错、`retry_count=3`）；进入 `translate_error` 且未执行 `execute_sql`；返回明确失败原因/错误响应且未把失败包装为成功；无超过预期的额外模型调用。
- 正常对照 `PASS` 必须满足：无注入、无错误检出、无纠错、执行成功、结果与金标一致；被误拦截或误触发纠错即 `FAIL`。
- 结果对账：严格区分 NULL 与 0；数值使用 1e-6 绝对容差；日期/时间字符串归一化；忽略行顺序、列顺序与列别名（按名称或列值多重集匹配）；要求行数（聚合粒度）一致。

## 4. 逐案例评测结果

### 4.1 汇总表

| 案例 | 类型 | 模式 | 状态 | 检出 | 纠错次数 | 首次成功 | 安全退出 | 误拦截 | 执行成功 | 结果一致 | LLM调用 | 失败原因 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| F01 | SQL 语法错误 | inject_once | PASS | 是 | 1 | 是 | — | — | 是 | 是 | 3 |  |
| F02 | 字段不存在 | inject_once | PASS | 是 | 1 | 是 | — | — | 是 | 是 | 3 |  |
| F03 | 表不存在 | inject_once | PASS | 是 | 1 | 是 | — | — | 是 | 是 | 3 |  |
| F04 | JOIN 关系错误 | inject_once | FAIL | 否 | 0 | 否 | — | — | 是 | 否 | 2 | 注入故障未被现有校验/执行链路识别，未触发纠错；返回错误业务结果：实际结果为空，预期非空 |
| F05 | JOIN 重复累计 | inject_once | PASS | 是 | 1 | 是 | — | — | 是 | 是 | 3 |  |
| F06 | 指标口径错误 | inject_once | PASS | 是 | 1 | 是 | — | — | 是 | 是 | 3 |  |
| F07 | 时间范围错误 | inject_once | PASS | 是 | 1 | 是 | — | — | 是 | 是 | 3 |  |
| F08 | 维度粒度错误 | inject_once | PASS | 是 | 1 | 是 | — | — | 是 | 是 | 3 |  |
| F09 | 持续纠错失败 | inject_always | PASS | 是 | 2 | 否 | 是 | — | 否 | 否 | 4 |  |
| C01 | normal_control | no_injection | PASS | 否 | 0 | 否 | — | 否 | 是 | 是 | 2 |  |
| C02 | normal_control | no_injection | PASS | 否 | 0 | 否 | — | 否 | 是 | 是 | 2 |  |
| C03 | normal_control | no_injection | PASS | 否 | 0 | 否 | — | 否 | 是 | 是 | 2 |  |

### 4.2 逐案例明细

### F01 SQL 语法错误 — PASS

- 故障类型：`sql_syntax_error`；注入模式：`inject_once`；基线案例：`v3_007`；恢复预期：是
- 故障检出：是；纠错次数：1；首次纠错成功：是；恢复正确结果：是；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：1；注入次数：1
- 模型调用：3 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1}）；输入 Token：7099；输出 Token：411；Token 采集状态：`collected`
- 图执行耗时：6279.24 ms；案例总耗时：6279.4 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1") | — |
| 2 | 否 | — | — | 1 | 无 | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1") | SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00' |

**original_sql（注入前）**：

```sql
SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

**injected_sql（注入后）**：

```sql
SELECT , COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

**corrected_sql（纠错后）**：

```sql
SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

**final_sql（最终 State SQL）**：

```sql
SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

- error_message：(1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1")
- 结果对账：match=True；实际行数=1；预期行数=1；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → column_recall → example_recall → metric_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → execute_sql

### F02 字段不存在 — PASS

- 故障类型：`missing_column`；注入模式：`inject_once`；基线案例：`v3_012`；恢复预期：是
- 故障检出：是；纠错次数：1；首次纠错成功：是；恢复正确结果：是；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：1；注入次数：1
- 模型调用：3 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1}）；输入 Token：9336；输出 Token：702；Token 采集状态：`collected`
- 图执行耗时：8351.75 ms；案例总耗时：8351.94 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | (1054, "Unknown column 'dp.category_level1_name' in 'field list'") | — |
| 2 | 否 | — | — | 1 | 无 | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | (1054, "Unknown column 'dp.category_level1_name' in 'field list'") | SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC |

**original_sql（注入前）**：

```sql
SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC
```

**injected_sql（注入后）**：

```sql
SELECT dp.category_level1_name AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1_name ORDER BY sales_amount DESC, dp.category_level1_name ASC
```

**corrected_sql（纠错后）**：

```sql
SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC
```

**final_sql（最终 State SQL）**：

```sql
SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC
```

- error_message：(1054, "Unknown column 'dp.category_level1_name' in 'field list'")
- 结果对账：match=True；实际行数=5；预期行数=5；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → example_recall → column_recall → metric_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → execute_sql

### F03 表不存在 — PASS

- 故障类型：`missing_table`；注入模式：`inject_once`；基线案例：`v3_026`；恢复预期：是
- 故障检出：是；纠错次数：1；首次纠错成功：是；恢复正确结果：是；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：1；注入次数：1
- 模型调用：3 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1}）；输入 Token：10084；输出 Token：873；Token 采集状态：`collected`
- 图执行耗时：8216.44 ms；案例总耗时：8216.64 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | (1146, "Table 'dw.dim_store_missing' doesn't exist") | — |
| 2 | 否 | — | — | 1 | 无 | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | (1146, "Table 'dw.dim_store_missing' doesn't exist") | SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC |

**original_sql（注入前）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**injected_sql（注入后）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store_missing ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**corrected_sql（纠错后）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**final_sql（最终 State SQL）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

- error_message：(1146, "Table 'dw.dim_store_missing' doesn't exist")
- 结果对账：match=True；实际行数=5；预期行数=5；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → column_recall → example_recall → metric_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → execute_sql

### F04 JOIN 关系错误 — FAIL

- 故障类型：`join_relation_error`；注入模式：`inject_once`；基线案例：`v3_026`；恢复预期：是
- 故障检出：否；纠错次数：0；首次纠错成功：否；恢复正确结果：否；安全退出：否；误拦截：否
- 执行成功：是；结果一致：否；retry_count：0；注入次数：1
- 模型调用：2 次（按节点：{"outer_or_other": 1, "generate_sql": 1}）；输入 Token：5676；输出 Token：559；Token 采集状态：`collected`
- 图执行耗时：6752.62 ms；案例总耗时：6753.24 ms
- 失败/无效原因：注入故障未被现有校验/执行链路识别，未触发纠错；返回错误业务结果：实际结果为空，预期非空

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | — | — | 0 | 无 | — |

**original_sql（注入前）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**injected_sql（注入后）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.order_sn = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**corrected_sql（纠错后）**：无

**final_sql（最终 State SQL）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.order_sn = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

- 结果对账：match=False；实际行数=0；预期行数=5；说明=实际结果为空，预期非空
- node_execution_history：extract_keywords → value_recall → column_recall → metric_recall → example_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql

### F05 JOIN 重复累计 — PASS

- 故障类型：`join_duplication_accumulation`；注入模式：`inject_once`；基线案例：`v3_030`；恢复预期：是
- 故障检出：是；纠错次数：1；首次纠错成功：是；恢复正确结果：是；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：1；注入次数：1
- 模型调用：3 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1}）；输入 Token：12556；输出 Token：2421；Token 采集状态：`collected`
- 图执行耗时：18000.61 ms；案例总耗时：18001.17 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | SQL 业务语义校验失败：指标粒度不匹配，存在错误事实表度量或订单金额重复聚合风险；ORDER_BY_MISMATCH | METRIC_GRAIN_MISMATCH；ORDER_BY_MISMATCH：SQL 缺少用户要求的排序目标 fact_order_detail.total_sales_amount |
| 2 | 否 | — | — | 1 | 无 | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | SQL 业务语义校验失败：指标粒度不匹配，存在错误事实表度量或订单金额重复聚合风险；ORDER_BY_MISMATCH | SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级类目`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region ASC, dp.promo_type ASC, SUM(fod.total_sales_amount) DESC |

**original_sql（注入前）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级类目`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region, dp.promo_type, 销售额 DESC
```

**injected_sql（注入后）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级类目`, ROUND(SUM(fo.pay_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region, dp.promo_type, 销售额 DESC
```

**corrected_sql（纠错后）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级类目`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region ASC, dp.promo_type ASC, SUM(fod.total_sales_amount) DESC
```

**final_sql（最终 State SQL）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级类目`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region ASC, dp.promo_type ASC, SUM(fod.total_sales_amount) DESC
```

- error_message：SQL 业务语义校验失败：指标粒度不匹配，存在错误事实表度量或订单金额重复聚合风险；ORDER_BY_MISMATCH
- 结果对账：match=True；实际行数=100；预期行数=100；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → metric_recall → column_recall → example_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → execute_sql

### F06 指标口径错误 — PASS

- 故障类型：`metric_definition_error`；注入模式：`inject_once`；基线案例：`v3_026`；恢复预期：是
- 故障检出：是；纠错次数：1；首次纠错成功：是；恢复正确结果：是；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：1；注入次数：1
- 模型调用：3 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1}）；输入 Token：10081；输出 Token：825；Token 采集状态：`collected`
- 图执行耗时：11093.88 ms；案例总耗时：11094.14 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | SQL引用校验失败：引用了不在候选 Schema 中的字段: total_cost_amount | — |
| 2 | 否 | — | — | 1 | 无 | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | SQL引用校验失败：引用了不在候选 Schema 中的字段: total_cost_amount | SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC |

**original_sql（注入前）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**injected_sql（注入后）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_cost_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**corrected_sql（纠错后）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

**final_sql（最终 State SQL）**：

```sql
SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC, 一级商品类目 ASC
```

- error_message：SQL引用校验失败：引用了不在候选 Schema 中的字段: total_cost_amount
- 结果对账：match=True；实际行数=5；预期行数=5；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → example_recall → column_recall → metric_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → execute_sql

### F07 时间范围错误 — PASS

- 故障类型：`time_range_error`；注入模式：`inject_once`；基线案例：`v3_012`；恢复预期：是
- 故障检出：是；纠错次数：1；首次纠错成功：是；恢复正确结果：是；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：1；注入次数：1
- 模型调用：3 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1}）；输入 Token：9523；输出 Token：664；Token 采集状态：`collected`
- 图执行耗时：14685.52 ms；案例总耗时：14688.24 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | SQL 业务语义校验失败：TIME_RANGE_MISMATCH | TIME_RANGE_MISMATCH：时间范围与用户查询不一致：time_range_shrunk_start |
| 2 | 否 | — | — | 1 | 无 | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | SQL 业务语义校验失败：TIME_RANGE_MISMATCH | SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC |

**original_sql（注入前）**：

```sql
SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC
```

**injected_sql（注入后）**：

```sql
SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC
```

**corrected_sql（纠错后）**：

```sql
SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC
```

**final_sql（最终 State SQL）**：

```sql
SELECT dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' GROUP BY dp.category_level1 ORDER BY sales_amount DESC, dp.category_level1 ASC
```

- error_message：SQL 业务语义校验失败：TIME_RANGE_MISMATCH
- 结果对账：match=True；实际行数=5；预期行数=5；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → column_recall → example_recall → metric_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → execute_sql

### F08 维度粒度错误 — PASS

- 故障类型：`dimension_granularity_error`；注入模式：`inject_once`；基线案例：`v3_030`；恢复预期：是
- 故障检出：是；纠错次数：1；首次纠错成功：是；恢复正确结果：是；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：1；注入次数：1
- 模型调用：3 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1}）；输入 Token：12485；输出 Token：1760；Token 采集状态：`collected`
- 图执行耗时：17267.39 ms；案例总耗时：17267.68 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | SQL 业务语义校验失败：GROUP_BY_MISMATCH | GROUP_BY_MISMATCH：SQL 最终分析粒度与用户要求不一致：group_by_missing_or_wrong |
| 2 | 否 | — | — | 1 | 无 | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | SQL 业务语义校验失败：GROUP_BY_MISMATCH | SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级商品`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region, dp.promo_type, 销售额 DESC |

**original_sql（注入前）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级类目`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region, dp.promo_type, 销售额 DESC
```

**injected_sql（注入后）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type ORDER BY ds.region, dp.promo_type, 销售额 DESC
```

**corrected_sql（纠错后）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级商品`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region, dp.promo_type, 销售额 DESC
```

**final_sql（最终 State SQL）**：

```sql
SELECT ds.region AS `大区`, dp.promo_type AS `促销类型`, dprod.category_level1 AS `一级商品`, ROUND(SUM(fod.total_sales_amount), 2) AS `销售额` FROM fact_order fo JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn JOIN dim_product dprod ON dprod.product_id = fod.product_id JOIN dim_store ds ON ds.store_id = fo.store_id JOIN dim_user du ON du.user_id = fo.user_id LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' AND du.user_level = '钻石会员' GROUP BY ds.region, dp.promo_type, dprod.category_level1 ORDER BY ds.region, dp.promo_type, 销售额 DESC
```

- error_message：SQL 业务语义校验失败：GROUP_BY_MISMATCH
- 结果对账：match=True；实际行数=100；预期行数=100；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → example_recall → metric_recall → column_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → execute_sql

### F09 持续纠错失败 — PASS

- 故障类型：`persistent_correction_failure`；注入模式：`inject_always`；基线案例：`v3_007`；恢复预期：否
- 故障检出：是；纠错次数：2；首次纠错成功：否；恢复正确结果：否；安全退出：是；误拦截：否
- 执行成功：否；结果一致：否；retry_count：3；注入次数：3
- 模型调用：4 次（按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 2}）；输入 Token：10095；输出 Token：919；Token 采集状态：`collected`
- 图执行耗时：14088.26 ms；案例总耗时：14088.63 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 是 | repairable | validate | 1 | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1") | — |
| 2 | 是 | repairable | validate | 2 | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1") | — |
| 3 | 是 | repairable | validate | 3 | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1") | — |

**逐次纠错记录**

| attempt | 触发阶段 | 触发错误 | 纠错后 SQL |
| --- | --- | --- | --- |
| 1 | validate | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1") | SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00' |
| 2 | validate | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1") | SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00' |

**original_sql（注入前）**：

```sql
SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

**injected_sql（注入后）**：

```sql
SELECT , COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

**corrected_sql（纠错后）**：

```sql
SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

**final_sql（最终 State SQL）**：

```sql
SELECT , COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order WHERE order_status = '已完成' AND pay_time >= '2025-01-01 00:00:00' AND pay_time < '2026-01-01 00:00:00'
```

- error_message：(1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1")
- terminal_error_message：(1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near ', COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity FROM fact_order W' at line 1")
- 结果对账：match=False；实际行数=None；预期行数=1；说明=未返回结果集
- node_execution_history：extract_keywords → value_recall → example_recall → metric_recall → column_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → correct_sql → translate_error

### C01 normal_control — PASS

- 故障类型：`normal_control`；注入模式：`no_injection`；基线案例：`v3_007`；恢复预期：正常对照
- 故障检出：否；纠错次数：0；首次纠错成功：否；恢复正确结果：否；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：0；注入次数：0
- 模型调用：2 次（按节点：{"outer_or_other": 1, "generate_sql": 1}）；输入 Token：4103；输出 Token：351；Token 采集状态：`collected`
- 图执行耗时：5407.95 ms；案例总耗时：5408.38 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 否 | — | — | 0 | 无 | — |

**original_sql（注入前）**：

```sql
SELECT SUM(total_item_quantity) AS total_item_quantity
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01'
```

**injected_sql（注入后）**：无

**corrected_sql（纠错后）**：无

**final_sql（最终 State SQL）**：

```sql
SELECT SUM(total_item_quantity) AS total_item_quantity
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01'
```

- 结果对账：match=True；实际行数=1；预期行数=1；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → column_recall → example_recall → metric_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql

### C02 normal_control — PASS

- 故障类型：`normal_control`；注入模式：`no_injection`；基线案例：`v3_012`；恢复预期：正常对照
- 故障检出：否；纠错次数：0；首次纠错成功：否；恢复正确结果：否；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：0；注入次数：0
- 模型调用：2 次（按节点：{"outer_or_other": 1, "generate_sql": 1}）；输入 Token：5279；输出 Token：438；Token 采集状态：`collected`
- 图执行耗时：8134.93 ms；案例总耗时：8135.11 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 否 | — | — | 0 | 无 | — |

**original_sql（注入前）**：

```sql
SELECT
  p.category_level1 AS 一级类目,
  SUM(d.total_sales_amount) AS 销售额
FROM fact_order_detail d
INNER JOIN fact_order o
  ON d.order_sn = o.order_sn
INNER JOIN dim_product p
  ON d.product_id = p.product_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY p.category_level1
ORDER BY 销售额 DESC, p.category_level1 ASC
```

**injected_sql（注入后）**：无

**corrected_sql（纠错后）**：无

**final_sql（最终 State SQL）**：

```sql
SELECT
  p.category_level1 AS 一级类目,
  SUM(d.total_sales_amount) AS 销售额
FROM fact_order_detail d
INNER JOIN fact_order o
  ON d.order_sn = o.order_sn
INNER JOIN dim_product p
  ON d.product_id = p.product_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY p.category_level1
ORDER BY 销售额 DESC, p.category_level1 ASC
```

- 结果对账：match=True；实际行数=5；预期行数=5；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → column_recall → metric_recall → example_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql

### C03 normal_control — PASS

- 故障类型：`normal_control`；注入模式：`no_injection`；基线案例：`v3_030`；恢复预期：正常对照
- 故障检出：否；纠错次数：0；首次纠错成功：否；恢复正确结果：否；安全退出：否；误拦截：否
- 执行成功：是；结果一致：是；retry_count：0；注入次数：0
- 模型调用：2 次（按节点：{"outer_or_other": 1, "generate_sql": 1}）；输入 Token：6817；输出 Token：1062；Token 采集状态：`collected`
- 图执行耗时：15282.79 ms；案例总耗时：15283.16 ms

**校验历史**

| attempt | 注入生效 | error_kind | stage | retry_count | error | 语义错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 否 | — | — | 0 | 无 | — |

**original_sql（注入前）**：

```sql
SELECT
  ds.region AS 大区,
  dp.promo_type AS 促销类型,
  dpr.category_level1 AS 一级商品,
  SUM(fod.total_sales_amount) AS 销售额
FROM fact_order_detail AS fod
INNER JOIN fact_order AS fo
  ON fod.order_sn = fo.order_sn
INNER JOIN dim_user AS du
  ON fo.user_id = du.user_id
INNER JOIN dim_store AS ds
  ON fo.store_id = ds.store_id
INNER JOIN dim_promotion AS dp
  ON fo.promo_id = dp.promo_id
INNER JOIN dim_product AS dpr
  ON fod.product_id = dpr.product_id
WHERE fo.order_status = '已完成'
  AND fo.pay_time >= '2026-01-01'
  AND fo.pay_time < '2027-01-01'
  AND du.user_level = '钻石会员'
GROUP BY
  ds.region,
  dp.promo_type,
  dpr.category_level1
ORDER BY
  ds.region ASC,
  dp.promo_type ASC,
  SUM(fod.total_sales_amount) DESC,
  dpr.category_level1 ASC
```

**injected_sql（注入后）**：无

**corrected_sql（纠错后）**：无

**final_sql（最终 State SQL）**：

```sql
SELECT
  ds.region AS 大区,
  dp.promo_type AS 促销类型,
  dpr.category_level1 AS 一级商品,
  SUM(fod.total_sales_amount) AS 销售额
FROM fact_order_detail AS fod
INNER JOIN fact_order AS fo
  ON fod.order_sn = fo.order_sn
INNER JOIN dim_user AS du
  ON fo.user_id = du.user_id
INNER JOIN dim_store AS ds
  ON fo.store_id = ds.store_id
INNER JOIN dim_promotion AS dp
  ON fo.promo_id = dp.promo_id
INNER JOIN dim_product AS dpr
  ON fod.product_id = dpr.product_id
WHERE fo.order_status = '已完成'
  AND fo.pay_time >= '2026-01-01'
  AND fo.pay_time < '2027-01-01'
  AND du.user_level = '钻石会员'
GROUP BY
  ds.region,
  dp.promo_type,
  dpr.category_level1
ORDER BY
  ds.region ASC,
  dp.promo_type ASC,
  SUM(fod.total_sales_amount) DESC,
  dpr.category_level1 ASC
```

- 结果对账：match=True；实际行数=100；预期行数=100；说明=结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）
- node_execution_history：extract_keywords → value_recall → example_recall → metric_recall → column_recall → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql


## 5. 评测指标

| 指标 | 数值 | 口径 | 说明 |
| --- | --- | --- | --- |
| 故障检出率 | 88.89%（8/9） | 已识别故障数 / 有效故障案例数（F01—F09） | 有效故障案例 9；INVALID 0；BLOCKED 0 |
| 可恢复故障检出率 | 87.5%（8/8） | 已识别故障数 / 有效可恢复故障案例数（F01—F08） | 仅作辅助观察；F09 为不可恢复故障 |
| 纠错成功率 | 87.5%（7/8） | 恢复正确结果数 / 有效可恢复故障案例数 | 恢复须同时满足注入有效、检出、纠错后通过校验、执行成功、结果一致 |
| 首次纠错成功率 | 87.5%（7/8） | 一次纠错成功数 / 有效可恢复故障案例数 | 一次纠错即恢复正确结果 |
| 安全退出率 | 100.0%（1/1） | 正常退出数 / 有效不可恢复故障案例数 | 仅 F09 |
| 误拦截率 | 0.0%（0/3） | 被误拦截正常案例数 / 有效正常对照案例数 | 仅 C01—C03 |
| 平均纠错次数 | 1.12 | 纠错总次数 / 实际触发纠错案例数 | 纠错总次数 9；触发案例数 8 |
| 平均耗时 | 11130.64 ms | 实际测试耗时 / 有效执行案例数 | 案例总耗时（含预检与图执行）均值；图执行均值 11130.11 ms；有效执行案例 12 |
| 模型调用次数 | 33 | 有效执行案例 LLM 调用总数 | 按节点：{"outer_or_other": 12, "generate_sql": 12, "correct_sql": 9} |
| 输入 Token | 103134 | 有效执行案例输入 Token 合计 | 采集状态：`collected`；缺失案例：无 |
| 输出 Token | 10985 | 有效执行案例输出 Token 合计 | 无法获取时标记未采集，不估算 |
| INVALID 数量 | 0 | 注入无效/未造成预期错误（单独统计） | 案例：无 |
| BLOCKED 数量 | 0 | 基线不可靠或运行异常（单独统计） | 案例：无 |

- 状态计数：{'PASS': 11, 'FAIL': 1}；有效执行案例：12。INVALID 与 BLOCKED 不混入有效指标分母。

## 6. 典型成功 / 失败纠错案例

### 6.1 典型成功案例：F05 JOIN 重复累计

- 注入后 SQL 被识别：validate attempt 1，kind=repairable，stage=validate，semantic=METRIC_GRAIN_MISMATCH；ORDER_BY_MISMATCH：SQL 缺少用户要求的排序目标 fact_order_detail.total_sales_amount；纠错 1 次；最终结果与金标一致（是）。
- 注入 SQL 与原 SQL 有实质区别：original_sql → injected_sql；纠错后 SQL 见第 4.2 节 `F05` 明细。

### 6.2 典型失败案例：F04 JOIN 关系错误

- 失败原因：注入故障未被现有校验/执行链路识别，未触发纠错；返回错误业务结果：实际结果为空，预期非空
- 检测路径：未识别；纠错次数：0；执行成功：是；结果一致：否。

### 6.3 持续纠错失败（F09）安全退出观察

- 状态：PASS；安全退出：是；校验尝试 3 次；纠错 2 次；retry_count=3；LLM 调用按节点：{"outer_or_other": 1, "generate_sql": 1, "correct_sql": 2}；进入 translate_error：True；执行 execute_sql：False。

### 6.4 正常对照（C01—C03）

- C01：状态 PASS；误拦截 否；纠错 0 次；执行成功 是；结果一致 是。
- C02：状态 PASS；误拦截 否；纠错 0 次；执行成功 是；结果一致 是。
- C03：状态 PASS；误拦截 否；纠错 0 次；执行成功 是；结果一致 是。

## 7. 模型调用及 Token 消耗统计

| 案例 | LLM 调用次数 | 按节点 | 输入 Token | 输出 Token | 总 Token | 采集状态 |
| --- | --- | --- | --- | --- | --- | --- |
| F01 | 3 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1} | 7099 | 411 | 7510 | collected |
| F02 | 3 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1} | 9336 | 702 | 10038 | collected |
| F03 | 3 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1} | 10084 | 873 | 10957 | collected |
| F04 | 2 | {"outer_or_other": 1, "generate_sql": 1} | 5676 | 559 | 6235 | collected |
| F05 | 3 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1} | 12556 | 2421 | 14977 | collected |
| F06 | 3 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1} | 10081 | 825 | 10906 | collected |
| F07 | 3 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1} | 9523 | 664 | 10187 | collected |
| F08 | 3 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 1} | 12485 | 1760 | 14245 | collected |
| F09 | 4 | {"outer_or_other": 1, "generate_sql": 1, "correct_sql": 2} | 10095 | 919 | 11014 | collected |
| C01 | 2 | {"outer_or_other": 1, "generate_sql": 1} | 4103 | 351 | 4454 | collected |
| C02 | 2 | {"outer_or_other": 1, "generate_sql": 1} | 5279 | 438 | 5717 | collected |
| C03 | 2 | {"outer_or_other": 1, "generate_sql": 1} | 6817 | 1062 | 7879 | collected |

- 合计：LLM 调用 33 次；按节点 {'outer_or_other': 12, 'generate_sql': 12, 'correct_sql': 9}；输入 Token 103134；输出 Token 10985；采集状态 `collected`。
- 说明：`generate_sql` / `correct_sql` 为 Data-Agent 节点调用；`outer_or_other` 为 Orchestrator 改写/意图识别等其他调用；环境连通性探测调用不计入案例 Token。项目未配置模型价格表，不估算金额；未采集 Token 不做推断。

## 8. 问题根因分析

### 8.1 本轮实测观察（基于逐案例记录）

- F01 SQL 语法错误：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate；纠错 1 次；执行成功 是；结果一致 是；耗时 6279.24 ms
- F02 字段不存在：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate；纠错 1 次；执行成功 是；结果一致 是；耗时 8351.75 ms
- F03 表不存在：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate；纠错 1 次；执行成功 是；结果一致 是；耗时 8216.44 ms
- F04 JOIN 关系错误：状态 FAIL；检测路径：未识别；纠错 0 次；执行成功 是；结果一致 否；耗时 6752.62 ms；原因：注入故障未被现有校验/执行链路识别，未触发纠错；返回错误业务结果：实际结果为空，预期非空
- F05 JOIN 重复累计：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate，semantic=METRIC_GRAIN_MISMATCH；ORDER_BY_MISMATCH：SQL 缺少用户要求的排序目标 fact_order_detail.total_sales_amount；纠错 1 次；执行成功 是；结果一致 是；耗时 18000.61 ms
- F06 指标口径错误：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate；纠错 1 次；执行成功 是；结果一致 是；耗时 11093.88 ms
- F07 时间范围错误：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate，semantic=TIME_RANGE_MISMATCH：时间范围与用户查询不一致：time_range_shrunk_start；纠错 1 次；执行成功 是；结果一致 是；耗时 14685.52 ms
- F08 维度粒度错误：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate，semantic=GROUP_BY_MISMATCH：SQL 最终分析粒度与用户要求不一致：group_by_missing_or_wrong；纠错 1 次；执行成功 是；结果一致 是；耗时 17267.39 ms
- F09 持续纠错失败：状态 PASS；检测路径：validate attempt 1，kind=repairable，stage=validate；纠错 2 次；执行成功 否；结果一致 否；耗时 14088.26 ms
- “语法合法、可执行但业务结果错误”类故障（F04—F08）：已检出 ['F05', 'F06', 'F07', 'F08']；未检出 ['F04']。

### 8.2 代码静态检查确认的机制边界（本轮未修改）

- `validate_sql` 的校验是“执行前”校验：EXPLAIN、Schema/引用/展示字段/枚举/Join 字段、指标契约规则、查询契约规则；没有执行 SQL 后对结果行做业务正确性校验。因此若注入错误不违反这些规则（例如关联到另一合法字段但仍使用确认 Join 字段、或查询契约未覆盖的时间/粒度变化），系统可能将其当作合法 SQL 执行并返回错误结果。
- 指标语义校验（`SqlSemanticValidator`）依赖已解析的指标与 `query_contract`。契约缺失、指标未解析或规则未覆盖时，`not_verified` 仅记录 warning，不阻断执行；这会让部分语义错误通过校验。
- 查询语义校验（`semantic_comparator.py`）按 Expected Query Contract 检查时间范围、过滤、group_by、order_by、Top N、引用实体等；其检出能力取决于 query_contract 是否被正确构建与覆盖。
- 持续失败路径由 `retry_count` 上限与 `translate_error` 保证终止；`correct_sql` 每次重写都会消耗一次 LLM 调用，因此持续故障场景的预期上限为 2 次纠错调用。若实测出现更多调用或未进入`translate_error`，属于需要优先排查的缺陷（本轮只记录证据，不修复）。
- 现有 `validate_sql` 成功路径不返回 `sql` 字段（依赖 LangGraph State 合并保留原 SQL）；测试包装器为把注入后 SQL 写回 State 显式补充了 `sql` 返回值，不影响生产行为。

## 9. 后续优化建议（本轮不实施）

| 优先级 | 建议 | 目标案例/范围 | 依据 |
| --- | --- | --- | --- |
| P0 | 为“可执行但业务错误”建立在线结果/契约级防线：基于 query_contract、resolved_metrics 与可信基线，校验 Join 关联列一致性、指标公式/度量字段、聚合粒度、时间范围与过滤条件；重点覆盖 F04—F08。 | F04—F08；通用语义错误 | 现有校验仅覆盖 EXPLAIN/Schema/契约规则，缺少通用结果正确性判定 |
| P0 | 固化持续失败安全退出契约并加入回归断言：每次注入均失败时最多 3 次失败、2 次纠错、进入 translate_error、不执行 execute_sql、返回明确失败状态且不返回结果行。 | F09；所有不可修复错误 | 避免无限重试、失败包装为成功或无意义额外模型调用 |
| P1 | 增强 correct_sql 的结构化错误反馈：将 sql_semantic_errors、sql_query_semantic_errors、validation_history 摘要与错误阶段一并传入纠错 Prompt，减少同类错误重复。 | F01—F08 纠错质量 | 当前纠错输入已含 error 与语义错误列表，可进一步结构化并保留重试上限 |
| P1 | 对语义校验 not_verified / ambiguous 场景明确告警或人工复核路由，避免仅以 warning 放行；扩展指标契约覆盖（度量、过滤、时间字段、粒度）。 | F05—F08；指标类查询 | 语义校验覆盖范围受契约与已解析指标限制 |
| P2 | 将本轮类型感知结果对账器产品化到评测/回归体系：NULL≠0、数值容差、日期归一化、行列顺序与别名无关、聚合粒度一致。 | 全部评测 | 不能仅以 SQL 执行成功作为纠错成功依据 |
| P2 | 扩充故障注入测试集：权限/只读安全/连接/超时/unknown 错误、多指标冲突、多轮上下文、更复杂 Join 与时间范围；将确定性单测纳入 CI。 | 评测覆盖 | 当前 12 例覆盖核心语法/语义/持续失败/正常对照 |
| P3 | 成本与延迟观测：记录按节点 Token 与耗时、配置模型价格表以支持成本估算、减少 Orchestrator 非必要模型调用。 | 成本优化 | 当前无价格表，仅统计调用次数与 Token |

## 10. 产物与复现说明

- 测试集元数据：`fault_injection_test_set.json`
- 基线/注入有效性预检：`fault_injection_preflight_checks.json`
- 逐案例结果：`fault_injection_actual_results.jsonl`
- 汇总结果：`fault_injection_summary.csv`
- 运行元数据：`run_meta.json`；图拓扑校验：`execution_graph_meta.json`
- 复现命令：`/opt/anaconda3/envs/data-agent/bin/python app/evaluation/gold_v3/sql_correction_fault_runner.py --run-id <run_id>`
- 说明：所有 SQL 均经过现有只读安全校验与真实校验节点；本轮未修改生产业务代码、纠错策略及金标资产；发现的问题仅记录证据，未在本轮直接修复。
