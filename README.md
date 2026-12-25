# Data Agent 智能问数

面向企业数据仓库的 Text-to-SQL / Data Agent 项目，使用 LangGraph 编排意图识别、Schema 检索、指标检索、值检索、Few-shot SQL、SQL 校验、自愈和结构化结果展示。

## 项目上下文（AI 协作入口）

跨 AI 工具（Claude Code / Codex / ChatGPT）的持久化上下文体系：

- [AGENTS.md](AGENTS.md)：统一协作规则、上下文加载顺序与红线（L1）
- [CLAUDE.md](CLAUDE.md)：Claude Code 适配入口（L1）
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：当前架构总览（L2）
- [docs/BUSINESS_RULES.md](docs/BUSINESS_RULES.md)：业务口径与约束（L2）
- [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md)：模块状态、评测进度与已知问题（L3）
- [docs/adr/](docs/adr/README.md)：架构决策记录（L2）
- [docs/templates/TASK_HANDOFF.md](docs/templates/TASK_HANDOFF.md)：任务交接模板（L4）

## 项目结构

完整的目录和文件职责说明见：

👉 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)（当前架构）

> 早期结构文档 [docs/项目结构说明.md](docs/项目结构说明.md) 保留作历史参考，部分路径已过时。

## 数仓 ER 图

DW 表的粒度、主外键和推荐 Join 路径见：

👉 [docs/数仓表关系图.md](docs/数仓表关系图.md)

## 业务指标口径

已确认指标的业务定义、计算规则和 SQL 模板见：

👉 [docs/业务指标口径.md](docs/业务指标口径.md)

销售额 `sales_amount` 已支持 Meta 多计算口径（`order_level` 默认 / `product_level`），由确定性 Metric Resolver 依据显式口径、分析维度与已发布默认规则选择；旧指标（如 `order_count`）按 legacy 单口径兼容；SQL 生成前有业务语义校验与有限纠错。规则见 [docs/BUSINESS_RULES.md](docs/BUSINESS_RULES.md)。

## Meta 数据库

智能问数控制平面的表设计、职责和初始化方式见：

👉 [docs/Meta数据库设计.md](docs/Meta数据库设计.md)

## MCP Connector（V1.0）

公共 MCP 工具接入基础设施，独立于具体业务 Agent：

- [架构说明](docs/MCP_Connector架构说明.md)
- [Server 接入指南](docs/MCP_Server接入指南.md)
- [工具权限矩阵](docs/MCP工具权限矩阵.md)
- [开发总结](docs/MCP_Connector开发总结.md)

配置：`conf/mcp_servers.yaml`、`conf/mcp_permissions.yaml`；已固定验证 `mcp==1.19.0`、
`@modelcontextprotocol/server-filesystem@2.5.0`、`excel-mcp-server==0.1.8`。

## 快速开始

1. 安装依赖。
2. 在项目根目录配置 `.env`（填写本地 MySQL / Qdrant / ES / LLM / Embedding 等连接与凭证；该文件不提交，当前仓库未提供 `.env.example`）。
3. 确保 MySQL、Qdrant 和 Elasticsearch 服务可用。
4. 运行：

```bash
python start_all.py
```

5. 打开 <http://localhost:8501>。

## 模型配置与版本升级

模型列表、API Model ID、展示名称、启用状态、展示顺序和默认模型统一维护在
[`conf/llm_config.yaml`](conf/llm_config.yaml)，业务代码不再硬编码具体模型版本。
API Key 与 Base URL 等敏感/环境配置仍保存在 `.env` 中。

- `default.provider` / `default.model`：默认模型（模型唯一标识 `key`）。
- `providers.<provider>.models`：每个模型的 `key`、`model_id`、`display_name`、`enabled`、`order`
  以及 `supports_streaming` / `supports_tool_calling` / `supports_structured_output` 能力标记。
- `providers.<provider>.legacy_aliases`：旧模型标识到当前 `key` 的显式兼容映射，
  用于兼容历史会话和旧客户端请求。

常见操作：

1. **同系列模型版本升级**：修改对应模型的 `model_id` 与 `display_name`，重启服务即可，无需修改 Python 业务代码。
2. **模型下线**：将对应模型 `enabled` 改为 `false`，重启服务；前端下拉框只展示启用模型，
   请求已禁用模型会明确报错，不会静默切换到其他模型。
3. **默认模型切换**：修改 `default.provider` 和 `default.model`，重启服务；新建会话和未显式选择模型的辅助任务使用新默认模型。
4. **新增模型**：在对应 Provider 的 `models` 中新增条目并设置唯一 `key` 与真实 API `model_id`。
5. **旧模型标识兼容**：在 `legacy_aliases` 中显式添加 `旧标识: 当前key`；未配置且不存在的标识会直接返回错误。

配置会在启动时通过 Pydantic 校验：默认模型必须存在且启用，Provider 必须已注册，
同一 Provider 内模型 `key` 与 API Model ID 不得重复，`model_id` 不得为空。
模型调用日志会记录 Provider、模型 `key`、实际 API Model ID 和调用结果，但不会输出 API Key。

相关 Mock 测试：

```bash
pytest app/tests/test_llm_config_factory.py app/tests/test_llm_model_usage.py app/tests/test_llm_selection_chat_service.py
```

## 核心链路

```text
用户问题 → 多路召回 → merge_retrieved_info（证据融合 + Metric Resolver + 必需表/字段补齐）
→ build_schema_context（表关系解析 + 动态 Schema 压缩）→ 上下文组装 → SQL 生成
→ 只读/引用/业务语义校验 → SQL 有限自愈 → 只读执行 → 结构化 BI 报告
```

完整 Graph 与 Lean Graph（`query_graph.py:data_query_graph`）共享查询节点，不新增 LLM 节点；指标语义层实现与迁移见 `app/core/meta/metric_resolver.py`、`app/service/sql_semantic_validator.py`、`app/scripts/sync_metric_semantic_layer.py`；SQL Semantic Validation V2.0（Expected/Actual Query Contract + Semantic Comparator + `validate_sql` 集成）见 `app/core/query_semantics/`。

## 当前阶段

项目目前属于架构较完整的 MVP / Demo 向工程化过渡阶段。已实现 Orchestrator 分流、智能问数、异动归因、Meta 治理与 MCP Connector V1.0 基础设施；金标 V1.0 待人工审核，V2.0 阶段一与 Baseline 已完成、正式金标待建，V3.0 阶段一 30 条候选、Baseline Run `baseline_v3_20261224_01`、Schema Linking V2 定向验证 `directed_schema_v2_20261224_01`、指标语义层 V2 定向验证 `directed_metric_semantic_v2_20261224_01`、Query Rewrite V2 定向验证 `directed_query_rewrite_v2_20261224_02` 与 SQL Semantic Validation V2 定向验证 `directed_sql_semantic_v2_20261224_01` 已完成、正式金标待建。

当前真实状态、已知问题与后续优先级见 [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md)。总体推进顺序仍为：

1. SQL 安全与数据权限。
2. Text-to-SQL 自动化评测（V3 阶段一候选确认 → 正式金标与人工审核）。
3. 可靠性、延迟和成本观测。
4. 测试、部署和文档完善。
