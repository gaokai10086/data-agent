# Data Agent 智能问数

面向企业数据仓库的 Text-to-SQL / Data Agent 项目，使用 LangGraph 编排意图识别、Schema 检索、指标检索、值检索、Few-shot SQL、SQL 校验、自愈和结构化结果展示。

## 项目结构

完整的目录和文件职责说明见：

👉 [docs/项目结构说明.md](docs/项目结构说明.md)

## 数仓 ER 图

DW 表的粒度、主外键和推荐 Join 路径见：

👉 [docs/数仓表关系图.md](docs/数仓表关系图.md)

## 业务指标口径

已确认指标的业务定义、计算规则和 SQL 模板见：

👉 [docs/业务指标口径.md](docs/业务指标口径.md)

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
2. 复制 `.env.example` 为 `.env`，填写本地配置。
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
用户问题 → 多路召回 → 上下文组装 → SQL 生成 → EXPLAIN 校验
→ SQL 自愈 → 只读执行 → 结构化 BI 报告
```

## 当前阶段

项目目前属于架构较完整的 MVP / Demo。后续升级重点应按以下顺序推进：

1. SQL 安全与数据权限。
2. Text-to-SQL 自动化评测。
3. 可靠性、延迟和成本观测。
4. 测试、部署和文档完善。
