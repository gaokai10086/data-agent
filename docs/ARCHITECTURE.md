# Data-Agent 架构说明

> 最后核对：2026-12-26（基于当前代码与配置静态核对）。历史设计文档见文末索引。

## 1. 系统总览

```text
Streamlit web_ui.py / API 客户端
        ↓ HTTP / SSE
FastAPI main.py（chat / conversation / example / meta_governance / metric_management 路由）
        ↓
ChatService
        ↓
Orchestrator Graph（rewrite → intent → dispatch）
   ├─ query_database   → Data Agent Graph（智能问数）
   ├─ anomaly_analysis → Main RootCause Agent（异动归因）
   └─ direct_answer    → 直接回答节点
        ↓
MySQL(dw, meta) + Qdrant + Elasticsearch + Embedding + LLM
        ↓
MCP Connector（公共基础设施，lifespan 初始化；File Agent V1.1 已通过 MCP Tool Adapter 独立接入）
        ↑
File Agent V1.1（LangGraph 受控 ReAct + 结构化交付契约/证据/确定性校验，独立运行，尚未接入 Orchestrator）
```

## 2. 入口与分层

| 层 | 路径 | 职责 |
| --- | --- | --- |
| 应用入口 | `main.py` | 创建 FastAPI、注册路由与 RequestID 中间件、绑定 lifespan |
| 前端 | `web_ui.py`、`app/web/` | 聊天 SSE、指标管理、金标 SQL 管理、Meta 治理审批 |
| API 层 | `app/api/` | HTTP/SSE 协议、参数校验、依赖注入（`deps.py`） |
| 服务层 | `app/service/` | 会话、评测相关、元数据同步、指标/金标 SQL、SQL 校验与错误处理、异动报告 |
| Agent 层 | `app/agent/` | Orchestrator、Data Agent、Anomaly Agent、File Agent V1.1（`app/agent/file_agent/`，独立运行） |
| 数据访问 | `app/repositories/`、`app/clients/`、`app/models/` | MySQL / Qdrant / ES 访问与 ORM 模型 |
| 基础设施 | `app/core/` | lifespan、中间件、日志、上下文、SQL 安全/预算、LLM 工厂、Meta 语义辅助 |
| MCP | `app/mcp/` | MCP Connector V1.0：配置注册、连接管理、工具注册、Gateway 安全校验 |
| 离线脚本 | `app/scripts/` | Meta 初始化、Schema 同步、索引重建、语义草稿、金标示例清理等 |
| 评测 | `app/evaluation/` | 旧评测框架、gold_v1、gold_v2（阶段一 + baseline）、gold_v3（阶段一候选） |
| 测试 | `app/tests/`、`app/agent/**/tests/` | 单元/集成测试与真实联调诊断脚本 |

`app/api/example.py` 与 `app/api/routers/example_router.py` 存在历史重叠，待后续治理。

## 3. Orchestrator（应用级分流）

`app/agent/orchestrator/graph.py`

```text
START → rewrite_question → intent_detection
          ├─ query_database   → run_data_agent   → END
          ├─ anomaly_analysis → run_anomaly_agent → END
          └─ direct_answer    → run_direct_answer → END
```

- `rewrite_question`（Query Rewrite V2.0）：消费最近 3 轮结构化会话历史（原始问题、改写问题、确定性结果摘要；`app/service/conversation_context.py` + `app/service/query_result_summary.py`，配置 `app/config/conversation_memory_config.py`），输出 `rewritten_query`、`rewrite_status`、`referenced_turn_id`、`referenced_entities`。结构化引用必须能在真实历史摘要实体中验证，否则降级为原问题；无法确定引用对象时输出澄清问题，经 `intent_detection` 直接走 `direct_answer`（不增加节点与固定 LLM 调用）。`ChatService.stream_chat`/`run_once` 在执行完成后统一写入结构化轮次（成功生成摘要，空结果记 `empty`，失败摘要为空）。结构化引用经 `OrchestratorState` → `run_data_agent` → `DataAgentState` → `generate_sql.prompt` 最小透传；Graph 拓扑不变。
- `intent_detection`：输出意图标签；未知标签报错；`rewrite_status=clarification_required` 时直接返回 `direct_answer`。
- `run_data_agent` / `run_anomaly_agent` / `run_direct_answer`：适配子图与 SSE 事件转发。
- 状态：`OrchestratorState`；上下文：`DataAgentContext`。

## 4. 智能问数 Data Agent

`app/agent/data_agent/graph.py`

```text
START → extract_keywords
  ├─ column_recall ─┐
  ├─ value_recall  ─┤
  ├─ metric_recall ─┼→ merge_retrieved_info → build_schema_context → add_context
  └─ example_recall ┘                                              → generate_sql → validate_sql
   ├─ execute_sql → result_analysis
   │                    ├─ chart_decision → chart_generate ──────────────┐
   │                    └─ insight_generation → followup_suggestions ───┼→ join_final_outputs → present_result → END
   ├─ correct_sql → validate_sql（闭环，共享失败计数）
   └─ translate_error → END
```

- `sql_routing.py`：校验/执行后的条件路由；`sql_error_handling.py` 负责错误分类、有限重试、事务回滚与脱敏。
- `sql_safety.py`：文本级只读安全校验（非完整 AST/权限隔离）。
- 召回数据源：Qdrant（字段、指标、SQL 示例）、Elasticsearch（枚举值）、Meta MySQL（表/字段/指标/关系）。
- `query_graph.py`：Lean Graph `data_query_graph`，与完整 `graph.py` 共享 `extract_keywords` 至 `execute_sql`/`translate_error` 的全部查询节点，执行完成后直接结束，不进入结果分析/图表/洞察/追问/展示节点；异动分析、定向评测等只需取数的场景可直接调用。
- **Schema Linking V2.0（2026-12-24）**：
  - `extract_keywords` 稳定关键词顺序与去重；`column_recall` 以 `table_name.column_name` 为唯一字段 ID 聚合多关键词命中并保留 `search_term/score/rank/max_score/hit_count/source`；`value_recall`/`metric_recall`/`example_recall` 聚合多命中证据且不增加 Embedding/LLM 调用。
  - `schema_evidence.py` 纯函数多源证据融合：字段语义、Meta 名称/业务别名/描述、枚举值、已发布指标依赖、表关系、金标 SQL 弱辅助证据、展示/城市意图；金标 SQL 不标记必需字段；无关指标不因向量 top1 被选中保护字段。
  - `merge_retrieved_info` 完成字段去重、枚举示例合并、Meta 必需字段/显式业务别名/展示/城市/金标辅助候选补齐与证据融合。
  - `filter_table_info` 动态压缩：动态必需字段保护（业务必需字段不可被预算删除）、非必需字段相关度排序、按候选 Schema 规模动态预算（小 Schema 不破坏性压缩，中等/大 Schema 动态裁剪）、必需 JOIN 路径与关联字段补齐、压缩后完整性检查、从压缩前候选恢复、不可恢复时显式抛 `SchemaCompletenessError`；输出 `schema_compression_info`（前后快照、字段证据、必需原因、保留/删除原因、恢复/降级状态、压缩比、字段保留率）。
  - 完整 Graph 与 Lean Graph 复用同一批节点实现，不新增 LLM 节点或独立预算调度器。Schema 构建已合并为共享 `build_schema_context`（内部依次调用保留的 `resolve_table_relations` 与 `filter_table_info` 模块），查询核心节点净减少 1；合并节点输出与原两节点链等价，保留 `SchemaCompletenessError`、压缩分段/恢复与阶段日志。
- **指标语义层 V2.0 / Metric Resolver（2026-12-24）**：
  - Meta `metric_info` 支持 `implementations` 与 `default_implementation` 多口径；销售额 `sales_amount` 发布 `order_level`（`SUM(fact_order.pay_amount)`）与 `product_level`（`SUM(fact_order_detail.total_sales_amount)`），默认 `order_level`；旧指标无 implementations 时按 legacy 单口径兼容（`order_count` 保持不变）。
  - `app/core/meta/metric_resolver.py` 在 `merge_retrieved_info` 内部确定性执行，不新增 Graph Node/LLM：识别显式口径意图与分析维度（复用 schema_evidence，不把向量召回字段直接当维度）→ 筛选兼容口径 → 单兼容直接选/多兼容按已发布默认/无兼容返回不支持/歧义安全失败（`metric_resolution_status=blocked` 不调用 LLM）→ 输出 `resolved_metrics`（选定定义、事实表/粒度/度量/聚合/维度/时间/过滤/必需字段与关系、选择规则与原因、候选与排除原因、状态）。
  - `merge_retrieved_info` 顺序：基础召回证据聚合 → 逻辑指标识别 → 初步维度/语义证据 → Metric Resolver → 按已选口径补齐依赖表/字段（支持补齐未召回事实表）→ 最终多源 schema_evidence。State 保留 `resolved_metrics`、解析状态/错误/警告。
  - 表关系 `cardinality` 支持 `ONE_TO_ONE/ONE_TO_MANY/MANY_TO_ONE/MANY_TO_MANY/UNKNOWN`，依据已确认 PK/唯一键/FK 与元数据确定性推断，未知保留 UNKNOWN；反向基数由 `inverse_cardinality` 计算。
  - `generate_sql` 与 `correct_sql` 共用同一 `resolved_metrics` 契约，禁止在纠错中切换口径/替换事实表度量或非规范分摊；SQL 纠错次数上限沿用现有机制。
  - `app/service/sql_semantic_validator.py` 确定性词法/结构化解析校验 SQL 业务语义（度量/粒度/聚合/固定过滤/时间/JOIN 基数/1:N 重复聚合/非规范分摊/`SUM(DISTINCT)` 通用去重），集成 `SQLValidationService` 与 `validate_sql`；错误进入既有有限纠错，UNKNOWN/复杂结构显式 `not_verified`，不新增 Node/LLM。
- **SQL Semantic Validation V2.0（用户查询语义校验，2026-12-24）**：
  - 设计原则：SQL 业务准确率不能仅由“执行成功/指标公式”保证，`validate_sql` 在保留指标语义校验基础上增加确定的用户查询语义约束比对；**不新增 LangGraph Node、不新增固定 LLM/Embedding 调用、不修改 Query Rewrite V2 核心文件、不建设通用 SQL 编译器或完整等价证明**，不把向量召回字段当作分组约束、不伪造用户未要求的排序/TopN/筛选。
  - Expected Contract：`app/core/query_semantics/query_contract.py` 在 `add_context` 汇总日期/候选 Schema/`resolved_metrics`/枚举/改写问题/结构化引用后确定性构建（已有则复用，不增加节点）；包含 `metric_refs`、`group_by`、`filters`、`time_range(s)`（左闭右开，含日期字段类型与来源证据）、`order_by`、`top_n`、`referenced_entities`、歧义/边界说明；未匹配已发布指标仍构建时间/筛选契约；多周期/同比环比保守记为 `time_ranges` ambiguous；引用实体字段优先进入分组/联合组合并延迟至 `referenced_entities` 校验；多轮历史排名词在原始问题无排名意图时抑制 TopN 约束；`prompt_query_contract` 输出紧凑 Prompt 视图。
  - Actual Contract：`app/core/query_semantics/actual_contract.py` 复用现有 SQL tokenizer/结构化解析/Schema 引用/血缘能力（`parse_sql_structure` 共享解析结果），仅分析根查询与可达 CTE/派生表（未使用 CTE 条件不扩大实际约束），提取物理表/别名、输出字段、真实聚合与最终分组（区分中间 CTE 预聚合）、WHERE/HAVING DNF 布尔（OR/AND/BETWEEN/IN/元组 IN）、时间范围与时桶、排序（别名/序号/聚合表达式）、LIMIT、窗口 `ROW_NUMBER/RANK/DENSE_RANK` 与分区 TopN、字段物理归属、引用实体组合；UNION/INTERSECT/EXCEPT、递归 CTE 等显式 `not_verified`。
  - Semantic Comparator：`app/core/query_semantics/semantic_comparator.py` 确定性比对时间范围（含 DATE/DATETIME 包含关系与左闭右开边界）、筛选值/DNF 分支（OR 扩大范围或部分分支拒绝）、缺失必选条件、额外限制、最终分组粒度/时桶、排序方向/顺序、全局/分组 TopN 与作用域、引用实体组合（支持 OR/元组 IN，拒绝独立 IN 交叉扩大与缺失组合）；错误码含 `TIME_RANGE_MISMATCH`、`FILTER_VALUE_MISMATCH`、`REQUIRED_FILTER_MISSING`、`UNEXPECTED_FILTER_RESTRICTION`、`GROUP_BY_MISMATCH`、`ORDER_DIRECTION_MISMATCH`、`ORDER_BY_MISMATCH`、`TOPN_VALUE_MISMATCH`、`TOPN_SCOPE_MISMATCH`、`TOPN_MISSING`、`REFERENCED_ENTITY_MISMATCH` 等；无法证明的边界返回 `not_verified`/`ambiguous`，不冒充通过；状态合并优先级 failed > ambiguous > not_verified > passed > not_applicable。
  - `validate_sql` 集成顺序：只读安全 → `EXPLAIN`/语法 → Schema 引用 → 共享 SQL 结构解析 → JOIN 关系结构化校验 → 指标语义 → 查询语义 → 统一报告；指标/查询/JOIN 语义分别记录 `passed/failed/not_applicable/not_verified/ambiguous`；failed 进入既有有限纠错；`QuerySemanticAmbiguityError` 非修复安全失败；只读安全拒绝不可被纠错绕过；`validate_query_semantics` 与 `build_unified_sql_semantic_report` 位于 `sql_validation_service.py`。
  - `generate_sql`/`correct_sql` Prompt 注入紧凑 `query_contract` 与结构化查询语义错误；纠错期间 Expected Contract 只读不变，不迎合错误 SQL；保留既有有限重试。State 新增 `query_contract`、`sql_query_semantic_*`、`sql_semantic_report`（`NotRequired` 兼容旧 State）。Query Rewrite V2 核心未改，通过已有 `referenced_entities`/`referenced_turn_id` 接口兼容多轮引用。
  - 离线测试 `app/tests/test_query_semantic_validation_v2_unit.py` 42 tests，相关回归 148 tests OK；显式离线基准 30 例（20 错误注入 + 10 正确回归）20/20 检出、0/10 误拦截；真实六例 Lean Graph 定向 Run `directed_sql_semantic_v2_20261224_01` 见 `directed_runs/directed_sql_semantic_v2_20261224_01/directed_sql_semantic_report.md`。
- **JOIN 关系结构化校验 V2.0（2026-12-26）**：
  - `app/service/sql_join_validation.py` 复用共享 `ParsedSql`/`JoinClause` 与 `SqlSemanticAnalyzer.resolve_refs`，按每个 JOIN 实例从 ON 顶层 AND 中提取物理表字段等值对，与 `State.table_relations` 按表对、无序字段对和操作符标准化比较；常量过滤、IN/BETWEEN/IS/LIKE 不当作 JOIN 关系，左右顺序与别名/大小写/反引号归一化；多可信候选全部返回。
  - 状态：`passed` / `failed` / `not_verified` / `not_applicable`；无对应可信关系、USING/NATURAL/无 ON、派生表/CTE、OR/子查询/复杂表达式等返回 `not_verified`，不伪报通过也不直接判错；明确错误 `JOIN_RELATION_MISMATCH` 抛 `SQLJoinRelationError(SQLReferenceError)`（`repairable`），复用既有 `correct_sql`；不新增 Node/LLM，不修改 Meta 或 `table_relations` 生成逻辑，不合并指标契约 `required_relations`。
  - `validate_references` 移除旧的 `used_columns` 字段集合 JOIN 检查；共享解析同时供 JOIN/指标/查询语义使用；`correct_sql` 只传入错误相关的 `actual_relation` 与 `expected_relations`；State 新增 `sql_join_relation_validation/status/errors`，统一报告增加 `join_status/join_error_count/join_errors/join_boundary_notes`。离线新增 20 tests（J01—J12）、SQL 相关回归 119 tests OK、Schema/枚举相关 19 tests OK；F04 已离线复现检出；真实模型定向回归 F04/F05/C02/C03 待用户确认后执行，当前不宣称最终验收通过；详见 `docs/JOIN关系结构化校验_V2.0_开发报告.md`。
- 状态：`DataAgentState`（含 `schema_evidence`、`schema_compression_info`、`resolved_metrics`、`metric_resolution_*`、`sql_semantic_*`、`query_contract`、`sql_query_semantic_*`、`sql_join_relation_*`、`sql_semantic_report` 等可观测字段）；上下文：`DataAgentContext`。

## 5. 异动归因 Anomaly Agent

实际目录：`app/agent/anomaly_agent/`（无顶层 `graph.py`）。

### 5.1 Main RootCause Agent

`app/agent/anomaly_agent/Main_RootCause_Agent/graph.py`

```text
receive_question → extract_metrics → select_skill
  → (matched) load_skill → select_task_schema
  → (matched) parse_task_request → (passed) supervisor_reason
        ↕ action_executor
  → finalize_analysis → END
```

- **受控 Action Registry**（`actions/registry.py`）：`change_inspection`、`dimension_attribution`、`metric_decomposition`、`scoped_metric_decomposition`；Action 名称为受控枚举。
- **Skill**：`skills/SalesAmountAnomalySkill/`（当前仅销售额异动技能，`max_query_budget=96` 等约束）。
- **诊断支持**：`diagnosis_support/`（原独立 BusinessDiagnosisAgent 已并入，含范围拆解工具、证据/假设/影子审计）。
- **预算与超时**：`budget.py` 聚合 SQL 计数；`app/core/sql_budget.py` 使用 ContextVar 限制单任务 SQL 尝试次数；`MAX_ACTION_EXECUTIONS = 100`。
- **输出**：`analysis_result.py` 生成结构化 `AnalysisResult` 与 `materialize_report_input`。

### 5.2 专业子 Agent

- `DimensionAttribution_Agent/`：多路径维度归因；`scheduler.py` 提供 `DynamicTaskScheduler`（有界 worker、依赖驱动、`RequestBudget` 预留/结算、最大并发观测）。
- `MetricDecomposition_Agent/`：按已发布指标拆解关系计算因素贡献。
- `common/change_inspection/`：总体取数与变化检验（Ready 门禁）。
- `common/data_query/`：受控数据查询工具，复用 Text-to-SQL 能力。

### 5.3 约束

- 模型不得自由写 SQL、公式或筛选；只从合法动作菜单选择。
- 维度/拆解结果必须通过证据对账（两期基准、父范围、SQL 证据存在）。
- 零分母、方向不符、预算耗尽等返回显式状态，不伪装为成功。
- 统计贡献不等于业务因果。

## 6. MCP Connector V1.0

`app/mcp/`

```text
Agent（未来接入）
  └─ MCPConnector.call_tool
        ├─ Tool Gateway（启用/白名单/Agent 授权/Schema/路径/资源/权限等级）
        ├─ Tool Registry（工具发现、Schema 哈希、启停）
        ├─ Connection Manager（按 task 复用会话、超时、并发、熔断、释放）
        └─ MCP Python SDK 1.19.0（stdio）
              ├─ filesystem: @modelcontextprotocol/server-filesystem@2.5.0 --read-only
              └─ excel: excel-mcp-server==0.1.8 stdio
```

- 配置：`conf/mcp_servers.yaml`、`conf/mcp_permissions.yaml`（默认拒绝，L1/L2/L3）。
- 工作区：`workspace/{input,output,temp}`，per-task 临时目录隔离，路径越界/符号链接逃逸/敏感文件拦截。
- `app/core/lifespan.py` 启动时初始化并挂载 `app.state.mcp_connector`，关闭时释放子进程；File Agent V1.0 通过 `MCPToolAdapter` 接入 Connector，Orchestrator / Data Agent / Anomaly Agent 尚未调用 MCP。
- 权限矩阵预留 `file_agent`、`readonly_agent`、`coding_agent`；`file_agent` 已由 File Agent V1.0 使用，其余尚未实现。
- V1.0 仅支持 stdio，Streamable HTTP 为预留并被显式拒绝。

### 6.1 File Agent V1.0 / V1.1 与 MCP Tool Adapter

- `app/mcp/tool_adapter.py`：动态调用 `connector.get_agent_tools("file_agent")`，按业务白名单仅开放 8 个 MCP 工具（filesystem 3 个只读 + excel 5 个读写），直接复用原始 JSON Schema，工具别名 `server__tool`，统一转发 `connector.call_tool` 并保留可信 `ToolCallContext`；结果转为受限体积的 `ToolMessage`，保留 `tool_call_id` 与结构化错误。
- `app/agent/file_agent/`：`prepare_context → call_model → execute_tools → call_model … → finalize` 受控 ReAct Graph（V1.1 保持四节点，不新增 Node）；State 仅保存可序列化业务字段，Connector/LLM/Adapter 等放在 Runtime Context；预算默认 12 次模型调用、30 次工具调用、40 步 Graph、180s 超时（2026-12-25 经用户授权由 8/20/30/120 调整，可配置）；工具串行执行。
- 交付契约 V1.1（`app/agent/file_agent/delivery.py`）：State 新增 `delivery_contract` 与 `execution_evidence`；契约支持 `text_only / file_only / text_and_file`、`required_file_formats`（当前 `xlsx`）、`expected_filenames`、`required_sheets`、`required_content`（`csv_group_sum`）与 `require_readback_verification`。优先使用业务层传入的可信契约（非法则 `INVALID_DELIVERY_CONTRACT` 拒绝；合法时同时转为模型可见说明追加到用户消息，作为流程指引而非校验依据）；缺失时通过本地受控工具 `local__declare_delivery_contract` 声明，业务工具在契约通过校验前被门禁拒绝（`DELIVERY_CONTRACT_REQUIRED`），支持同轮先声明后执行且有界修正。系统提示词 V1.1 要求遵循契约、查看目录直接指向 `input`/`output`（不列出根目录 `.`）；用户明确要求覆盖已存在交付文件时直接操作契约/用户指定目标文件，不另存新文件名规避审批，收到 `APPROVAL_REQUIRED` 立即停止并由 Gateway 审批决定。
- 确定性工具 `local__group_sum_csv`（`app/agent/file_agent/tools.py`）：CSV 分组求和（`csv` + `Decimal`），不依赖大模型计算，与 MCP 工具共享授权、Schema 校验与调用预算。
- 执行证据与错误恢复 V1.1（`nodes.py`）：`successful_tools / generated_files / file_verifications / readback_verification / content_verification / error_recovery` 仅由工具返回、Gateway 任务归属与真实文件检查生成；错误状态为 `unresolved / resolved / terminal`，仅同一工具以修正参数后续成功时置 `resolved`（记录 `resolved_by` 与原因），原始审计保留；审批/预算/超时等为 `terminal`。
- `finalize` 确定性交付校验：`text_only` 不要求文件且不扫描示例路径；文件交付依据 Gateway 归属校验文件存在/指定文件名/格式/必要 Sheet，并通过真实 Excel MCP 回读与 `group_sum_csv` 确定性结果比对（不一致 `CONTENT_MISMATCH`）；移除 `_claims_deliverable` 文本正则主控。`APPROVAL_REQUIRED` 时保存 `pending_approval`、置 `needs_approval` 并停止，不执行后续调用；`budget_exhausted` 即使存在部分文件也保持原状态（完整 HITL 待后续接入）。
- `FileAgent.run` 用 `connector.task_scope(task_id)` 包裹整次任务，正常/异常/取消均释放 MCP 连接；尚未接入 Orchestrator。
- 架构与测试细节见 `docs/File_Agent_V1.0_架构说明.md`、`docs/File_Agent_V1.0_测试报告.md`、`docs/File_Agent_V1.1_任务交付校验优化报告.md`。

## 7. 数据与存储

| 存储 | 用途 |
| --- | --- |
| MySQL `dw` | 电商数仓：`fact_order`、`fact_order_detail`、`dim_user`、`dim_product`、`dim_store`、`dim_promotion` |
| MySQL `meta` | 控制平面：`table_info`、`column_info`、`column_semantic_draft`、`table_relation`、`metric_info`、`column_metric`、`metric_example`、`golden_sql`、`schema_snapshot` 等 |
| Qdrant | `data_agent_column`、`data_agent_metric`、`data_agent_sql_examples`（当前字段 48、指标 2、SQL 示例 0） |
| Elasticsearch | 枚举值/关键词索引 `data_agent` |
| 会话库 | 会话持久化仓储（`mysql_conversation_repository.py`） |
| 本地工作区 | `workspace/`（MCP 文件输入输出） |

## 8. 模型与运行环境

- 模型统一由 `conf/llm_config.yaml` 驱动（`app/config`、`app/core/llm/`）：默认 `deepseek/flash`；DeepSeek 与智谱各启用 flash/pro 类模型；支持 `legacy_aliases`。File Agent 复用 `get_llm` / `LLMFactory` 并要求 `require_tool_calling=True`，测试中可注入模拟 LLM（当前尚未执行真实模型联调）。
- 敏感配置通过 `.env` 注入（仓库未提交，当前无 `.env.example`）。
- 运行依赖：Python >= 3.11、FastAPI、LangGraph >= 1.0.6、SQLAlchemy async、Qdrant client、ES async、mcp==1.19.0、jsonschema、zhipuai 等。
- 本地启动：`python start_all.py`（FastAPI + Streamlit）；生产化部署尚未建设。

## 9. 评测体系

| 体系 | 位置 | 当前状态 |
| --- | --- | --- |
| 旧评测框架 | `app/evaluation/{golden_questions.jsonl,runner.py,run_evaluation.py,reports/}` | 22 条，2026-09-24 最近一次 100% |
| 金标 V1.0 | `app/evaluation/gold_v1/` | 20 条 VALIDATED，全部 PENDING 人工审核 |
| 金标 V2.0 | `app/evaluation/gold_v2/` | 阶段一 20 条候选 + 基线 `baseline_v2_20261223_01` 完成；正式金标 SQL 未建 |
| 金标 V3.0 | `app/evaluation/gold_v3/` | 阶段一 30 条候选（L1 9 / L2 12 / L3 8 / L4 1）+ 基线 `baseline_v3_20261224_01` + Schema Linking V2 定向 Run `directed_schema_v2_20261224_01` + 指标语义层 V2 定向 Run `directed_metric_semantic_v2_20261224_01` + SQL Semantic Validation V2 定向 Run `directed_sql_semantic_v2_20261224_01` 完成（均 Lean Graph `data_query_graph`，后者六例指定用例）；正式金标 SQL 未建 |
| Schema Linking V2.0 | `app/agent/data_agent/schema_evidence.py`、查询节点、`app/evaluation/gold_v3/directed_runner_v3.py` | 多源证据融合 + 动态压缩 + 可观测性；离线测试 `app/tests/test_schema_linking_v2_unit.py` 10/10 通过；定向报告见 `directed_runs/directed_schema_v2_20261224_01/directed_evaluation_report.md` |
| 指标语义层 V2.0 | `app/core/meta/metric_resolver.py`、`metric_semantic_config.py`、`table_relation_cardinality.py`、`merge_retrieved_info.py`、`build_schema_context.py`、`sql_semantic_validator.py` | 销售额多计算口径 Meta version=5（order_level/product_level，旧 order_count legacy 兼容）；确定性 Resolver + 合并 Schema 节点 + SQL 业务语义校验；离线相关 6 模块 85 tests OK（新增 28）；定向报告见 `directed_runs/directed_metric_semantic_v2_20261224_01/directed_metric_semantic_report.md` |
| SQL Semantic Validation V2.0 | `app/core/query_semantics/`（`query_contract.py`、`actual_contract.py`、`semantic_comparator.py`）、`add_context.py`、`validate_sql.py`、`sql_validation_service.py`、`sql_semantic_validator.py`、`generate_sql.py`、`correct_sql.py`、Prompt | 确定性 Expected/Actual Query Contract + Comparator + validate 集成 + Generate/Correct 契约与结构化错误；离线新增 42 tests、相关回归 148 tests OK；显式基准 20/20 检出、0/10 误拦截；真实六例 Lean Graph 定向 Run `directed_sql_semantic_v2_20261224_01` 6/6 EXECUTED、query passed 6 / not_verified 1、误拦截 0、纠错 0；定向报告见该 Run 目录 `directed_sql_semantic_report.md` |

V2 基线与待办见 `app/evaluation/gold_v2/SESSION_HANDOFF.md`；V3 阶段一交付与待办见 `app/evaluation/gold_v3/SESSION_HANDOFF.md`。

## 10. 历史文档索引

- `docs/项目结构说明.md`：早期结构说明，部分路径已过时。
- `docs/评测框架说明.md`：仅覆盖旧评测框架。
- `docs/anomaly_react_architecture.md`：ReAct 第一版设计，路径已被 Main RootCause Agent 取代。
- `docs/anomaly_react_live_validation.md`：2026-10-26 单案例真实联调记录。
- `docs/business_diagnosis_incremental_audit.md`：迁移前审计记录。
- `docs/business_diagnosis_migration.md`：业务诊断并入主 Agent 的设计。
- `docs/sql_error_recovery.md`：SQL 异常恢复设计与边界。
- `docs/MCP_*.md`：MCP Connector V1.0 专题文档。
- `docs/File_Agent_V1.1_任务交付校验优化报告.md`、`docs/File_Agent_V1.1_真实模型联调报告.md`：File Agent V1.1 优化报告与真实模型联调报告。
