# Data-Agent 架构说明

> 最后核对：2026-12-24（基于当前代码与配置静态核对）。历史设计文档见文末索引。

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
MCP Connector（公共基础设施，当前仅 lifespan 初始化，未接入业务 Agent）
```

## 2. 入口与分层

| 层 | 路径 | 职责 |
| --- | --- | --- |
| 应用入口 | `main.py` | 创建 FastAPI、注册路由与 RequestID 中间件、绑定 lifespan |
| 前端 | `web_ui.py`、`app/web/` | 聊天 SSE、指标管理、金标 SQL 管理、Meta 治理审批 |
| API 层 | `app/api/` | HTTP/SSE 协议、参数校验、依赖注入（`deps.py`） |
| 服务层 | `app/service/` | 会话、评测相关、元数据同步、指标/金标 SQL、SQL 校验与错误处理、异动报告 |
| Agent 层 | `app/agent/` | Orchestrator、Data Agent、Anomaly Agent |
| 数据访问 | `app/repositories/`、`app/clients/`、`app/models/` | MySQL / Qdrant / ES 访问与 ORM 模型 |
| 基础设施 | `app/core/` | lifespan、中间件、日志、上下文、SQL 安全/预算、LLM 工厂、Meta 语义辅助 |
| MCP | `app/mcp/` | MCP Connector V1.0：配置注册、连接管理、工具注册、Gateway 安全校验 |
| 离线脚本 | `app/scripts/` | Meta 初始化、Schema 同步、索引重建、语义草稿、金标示例清理等 |
| 评测 | `app/evaluation/` | 旧评测框架、gold_v1、gold_v2（阶段一 + baseline） |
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

- `rewrite_question`：结合会话历史改写多轮问题。
- `intent_detection`：输出意图标签；未知标签报错。
- `run_data_agent` / `run_anomaly_agent` / `run_direct_answer`：适配子图与 SSE 事件转发。
- 状态：`OrchestratorState`；上下文：`DataAgentContext`。

## 4. 智能问数 Data Agent

`app/agent/data_agent/graph.py`

```text
START → extract_keywords
  ├─ column_recall ─┐
  ├─ value_recall  ─┤
  ├─ metric_recall ─┼→ merge_retrieved_info → resolve_table_relations
  └─ example_recall ┘                         → filter_table_info → add_context
                                              → generate_sql → validate_sql
   ├─ execute_sql → result_analysis
   │                    ├─ chart_decision → chart_generate ──────────────┐
   │                    └─ insight_generation → followup_suggestions ───┼→ join_final_outputs → present_result → END
   ├─ correct_sql → validate_sql（闭环，共享失败计数）
   └─ translate_error → END
```

- `sql_routing.py`：校验/执行后的条件路由；`sql_error_handling.py` 负责错误分类、有限重试、事务回滚与脱敏。
- `sql_safety.py`：文本级只读安全校验（非完整 AST/权限隔离）。
- 召回数据源：Qdrant（字段、指标、SQL 示例）、Elasticsearch（枚举值）、Meta MySQL（表/字段/指标/关系）。
- `query_graph.py`：保留的另一条查询图实现（与 `graph.py` 共存，修改前确认调用方）。
- 状态：`DataAgentState`；上下文：`DataAgentContext`。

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
- `app/core/lifespan.py` 启动时初始化并挂载 `app.state.mcp_connector`，关闭时释放子进程；**当前没有任何业务 Graph 调用 MCP**。
- 权限矩阵预留 `file_agent`、`readonly_agent`、`coding_agent`；对应 Agent 尚未实现。
- V1.0 仅支持 stdio，Streamable HTTP 为预留并被显式拒绝。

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

- 模型统一由 `conf/llm_config.yaml` 驱动（`app/config`、`app/core/llm/`）：默认 `deepseek/flash`；DeepSeek 与智谱各启用 flash/pro 类模型；支持 `legacy_aliases`。
- 敏感配置通过 `.env` 注入（仓库未提交，当前无 `.env.example`）。
- 运行依赖：Python >= 3.11、FastAPI、LangGraph >= 1.0.6、SQLAlchemy async、Qdrant client、ES async、mcp==1.19.0、jsonschema、zhipuai 等。
- 本地启动：`python start_all.py`（FastAPI + Streamlit）；生产化部署尚未建设。

## 9. 评测体系

| 体系 | 位置 | 当前状态 |
| --- | --- | --- |
| 旧评测框架 | `app/evaluation/{golden_questions.jsonl,runner.py,run_evaluation.py,reports/}` | 22 条，2026-09-24 最近一次 100% |
| 金标 V1.0 | `app/evaluation/gold_v1/` | 20 条 VALIDATED，全部 PENDING 人工审核 |
| 金标 V2.0 | `app/evaluation/gold_v2/` | 阶段一 20 条候选 + 基线 `baseline_v2_20261223_01` 完成；正式金标 SQL 未建 |

V2 基线与待办见 `app/evaluation/gold_v2/SESSION_HANDOFF.md`。

## 10. 历史文档索引

- `docs/项目结构说明.md`：早期结构说明，部分路径已过时。
- `docs/评测框架说明.md`：仅覆盖旧评测框架。
- `docs/anomaly_react_architecture.md`：ReAct 第一版设计，路径已被 Main RootCause Agent 取代。
- `docs/anomaly_react_live_validation.md`：2026-10-26 单案例真实联调记录。
- `docs/business_diagnosis_incremental_audit.md`：迁移前审计记录。
- `docs/business_diagnosis_migration.md`：业务诊断并入主 Agent 的设计。
- `docs/sql_error_recovery.md`：SQL 异常恢复设计与边界。
- `docs/MCP_*.md`：MCP Connector V1.0 专题文档。
