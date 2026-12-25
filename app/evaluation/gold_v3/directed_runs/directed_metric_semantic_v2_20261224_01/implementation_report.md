# 指标语义层 V2.0 研发实现报告

## 1. 目标与设计原则
解决已发布 `sales_amount` 只有订单粒度定义，导致商品/类目分析出现 1:N JOIN 重复累计或非规范订单金额分摊的问题；同时保持旧指标与异动分析兼容。
- 不新增 Graph Node、不新增 LLM/Embedding 调用；确定性 Resolver 在 `merge_retrieved_info` 内部执行。
- 不硬编码评测 Case、金额或问题文本；口径来源为 Meta 已发布定义与可审计业务规则。
- 修改红线遵守：未改金标 V1/V2/V3 数据、未向生产检索库写入标准答案、未执行 git commit/push。

## 2. Meta 扩展与迁移
- `metric_info` 新增 `implementations` JSON（nullable）与 `default_implementation`（String 128）；每个 implementation 含 `implementation_key/description/grain/fact_table/measure_column/aggregation/formula/supported_dimensions/time_column/filters/required_columns/required_relations`。
- 销售额 `sales_amount`（version=5，`default_implementation=order_level`）：
  - `order_level`：`SUM(fact_order.pay_amount)`，粒度 order，支持订单/渠道/促销/用户/门店/大区等维度；
  - `product_level`：`SUM(fact_order_detail.total_sales_amount)`，粒度 order_detail，支持商品/品牌/类目及合法关联路径的订单维度；
  - 两口径固定 `fact_order.order_status = '已完成'`，时间 `fact_order.pay_time` 左闭右开；product_level required_columns/required_relations 包含跨表字段和明细-订单-商品关系。
- 旧指标无 `implementations` 时保持旧单口径字段调用（`order_count` 仍 version=1，走 legacy）。
- 表关系 `table_relation` 新增 `cardinality`（ONE_TO_ONE/ONE_TO_MANY/MANY_TO_ONE/MANY_TO_MANY/UNKNOWN，默认 UNKNOWN），依据已确认 PK/唯一键/FK 推断，禁止按字段名猜测；当前 5 条 active 关系均为 MANY_TO_ONE，反向由代码计算 ONE_TO_MANY。
- 迁移脚本 `app/scripts/sync_metric_semantic_layer.py`：默认只读预览；`--apply` 前保存 `/private/tmp/metric_semantic_before_*.json` 快照；幂等补列、更新销售额 implementations/default/version、回填关系基数，并同步 Qdrant payload（仅 `set_payload`，不重建向量、不生成 embedding）。**已应用到本地 Meta/Qdrant**：销售额 version=5、两个 implementations、默认 order_level；5 条关系 cardinality=MANY_TO_ONE；order_count 保持 legacy。

## 3. Metric Resolver 与 merge 集成
- `app/core/meta/metric_resolver.py`：
  - 输入原始/改写问题、会话上下文、召回逻辑指标、Schema Linking 证据与显式维度/字段；
  - 先识别显式业务口径（如“订单总支付/订单口径”或“商品/类目/品牌”），再识别实际分析维度（复用 schema_evidence，不把全部向量召回字段当维度），筛选兼容口径；
  - 单兼容选唯一、多兼容按已发布默认、无兼容返回 `unsupported`、缺默认/歧义返回 `ambiguous`，存在歧义通过 `metric_resolution_status=blocked` 复用安全失败机制，不静默猜测；
  - 输出契约字段：`metric_key, name, implementation_key, definition, grain, fact_table, measure_column, aggregation, formula, dimensions/requested_dimensions/supported_dimensions, time_column, filters, required_columns, required_relations, selection_rule, selection_reason, status, candidates, metadata_warnings, semantic_intent`；候选含 `compatible/excluded_reason/selected`，轨迹确定可测。
- `merge_retrieved_info` 内部顺序：召回证据聚合 → 逻辑指标识别/读取 Meta 多口径 → 初步维度与 Schema Linking 证据 → Metric Resolver → 按已选口径补齐依赖表/字段（支持补齐尚未召回的事实表，如仅召回类目字段时补齐 `fact_order_detail/fact_order/total_sales_amount`）→ value 筛选与枚举合并 → 建表 → supplement → 最终 schema_evidence。
- State 增加 `resolved_metrics/metric_resolution_status/metric_resolution_error/metric_resolution_warnings`、`sql_semantic_validation/status/errors` 等可观测字段（NotRequired，兼容旧状态）。

## 4. 合并 Schema 构建节点
- 新增 `app/agent/data_agent/nodes/build_schema_context.py`：内部依次调用 `resolve_table_relations`（合并 `table_relations`）与 `filter_table_info`（保留动态必需字段集合、非必需相关度排序、动态压缩、完整性与恢复、`SchemaCompletenessError` 等原有行为），保留阶段日志与 schema_evidence/schema_compression_info。
- `graph.py` 与 `query_graph.py` 同步改为 `merge_retrieved_info → build_schema_context → add_context`；原 `resolve_table_relations.py`/`filter_table_info.py` 独立模块与测试能力保留；完整/Lean Graph 共享查询节点，核心查询节点净减少 1。离线测试验证合并节点输出与旧两节点链等价，并验证旧节点名不再出现在 full/lean Graph。

## 5. SQL 生成与纠错
- `generate_sql`：优先传入 `resolved_metrics` 裁剪契约（选定定义、事实表、度量字段、聚合、粒度、时间字段、固定过滤、必需字段/关系、选择原因）；不同时给出冲突口径；metric_infos 去除 implementations/default 冗余；`metric_resolution_status=blocked` 安全短路，不调用 LLM。Prompt 明确禁止替换事实表金额、禁止 1:N JOIN 后 SUM 订单金额、禁止 `SUM(DISTINCT)` 通用去重、禁止非规范分摊、不得切口径。
- `correct_sql`：注入同一 `resolved_metrics` 与结构化 `sql_semantic_errors`；要求保持 implementation_key/fact_table/measure/aggregation/time/filters，不得通过换口径或分摊绕过；复用既有纠错次数与 Graph 闭环，不新增无限重试。`translate_error` 支持 `metric_semantic` 安全提示。

## 6. SQL 业务语义校验
- 新增 `app/service/sql_semantic_validator.py`：项目环境无 sqlglot/sqlparse/pglast/lark 且指令不要求新增依赖，因此实现确定性 SQL tokenizer + 结构化解析/别名与派生 lineage/聚合与谓词提取（不是正则字段包含判断）。
- 集成：`SQLValidationService.validate_metric_semantics` 与 `validate_sql`（在只读/引用校验后调用）；失败抛 `SQLSemanticValidationError`，返回结构化 `sql_semantic_errors` 进入既有有限纠错；不新增 Node/LLM。
- 覆盖检查：表别名与真实表识别、聚合/度量字段与合约一致性、JOIN 字段与基数检查、一对多 JOIN 后订单金额重复聚合、固定过滤/时间字段约束、非规范金额分摊、`SUM(DISTINCT pay_amount)` 通用去重；典型错误示例 `METRIC_GRAIN_MISMATCH` 结构含 metric_key/expected_measure/actual_measure/reason。
- 状态：`passed / failed / not_verified / not_applicable`；UNKNOWN 基数、UNION/递归/复杂血缘、解析不支持显式 `not_verified`+boundary_notes，绝不标语义正确；`COUNT(DISTINCT order_sn)`、EXISTS 商品过滤、安全预聚合、正确明细度量聚合均不误判；边界记录 CTE/子查询。
- 离线验证覆盖旧错误 SQL（v3_012 重复累计、v3_026/028/030 分摊、SUM DISTINCT、过滤/时间/聚合错误、UNKNOWN/UNION）与全部参考 SQL。

## 7. 关键文件
- 新增：`app/core/meta/metric_semantic_config.py`、`app/core/meta/metric_resolver.py`、`app/core/meta/table_relation_cardinality.py`、`app/agent/data_agent/nodes/build_schema_context.py`、`app/service/sql_semantic_validator.py`、`app/scripts/sync_metric_semantic_layer.py`、`app/tests/test_metric_semantic_v2_unit.py`、`app/evaluation/gold_v3/directed_metric_runner_v3.py`、`app/evaluation/gold_v3/build_directed_metric_report_v3.py`、`app/evaluation/gold_v3/write_directed_metric_deliverables.py`。
- 修改：`metric_info_mysql.py`、`table_relation_mysql.py`、`metric_management.py`、`metric_info_qdrant.py`、`metric_index_rebuild_service.py`、`metric_submission_service.py`、`metric_management_router.py`、`business_asset_seed_service.py`、`init_meta_database.py`、`base.py`/`mysql_connector.py`、`schema_sync_service.py`、`meta_mysql_repository.py`、`metadata_sync_service.py`、`schema_impact_analysis.py`、`state.py`、`merge_retrieved_info.py`、`schema_evidence.py`、`filter_table_info.py`、`graph.py`、`query_graph.py`、`run_data_agent.py`、`sql_validation_service.py`、`sql_error_handling.py`、`translate_error.py`、`validate_sql.py`、`generate_sql.py`、`correct_sql.py`、`generate_sql.prompt`、`correct_sql.prompt`、`test_schema_linking_v2_unit.py`。
- 未修改 `gold_v1` / `gold_v2` / 原 V3 Baseline / 原 `directed_schema_v2_20261224_01` 产物；未提交 Git。

## 8. 测试与真实评测
- 离线相关回归：`python -m unittest app.tests.test_metric_semantic_v2_unit app.tests.test_schema_linking_v2_unit app.tests.test_metric_decomposition_unit app.tests.test_schema_impact_analysis app.tests.test_sql_error_recovery app.tests.test_sql_read_only_safety -v` → `Ran 85 tests OK`（其中新增 28 tests）。原始输出见 `offline_test_results.txt`。
- 定向真实评测：Run `directed_metric_semantic_v2_20261224_01`，模型 `deepseek/flash`，并发 3，Lean Graph `data_query_graph`，10/10 技术执行；口径选择 10/10；语义校验 8 passed + 2 not_applicable；纠错 0；必需字段保留率 100%；JOIN 路径完整；展示节点执行 0；详见 `directed_metric_semantic_report.md` 与 JSONL/CSV。
- 原来向缺陷：v3_012/026/030 已完全修复；v3_028/029 技术与金额对账已修复，保留业务待复核（占比单位/并列规则与全年 vs YTD 时间规则）；5 个回归用例无回归。
