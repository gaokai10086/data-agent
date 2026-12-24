# MCP Connector V1.0 开发总结

## 1. 本期完成内容

- 通用 MCP Connector（`app/mcp/`）：配置注册、连接管理、Tool Discovery/Registry、统一工具调用接口、Tool Gateway 安全控制、工作区路径安全、日志与分类错误。
- MCP Server 配置与权限配置：`conf/mcp_servers.yaml`、`conf/mcp_permissions.yaml`，固定已验证 Server 版本。
- Filesystem MCP 与 Excel MCP 真实接入与隔离环境集成验证。
- 单元测试、集成测试、独立冒烟脚本、架构说明、接入指南、权限矩阵。
- FastAPI `lifespan` 中初始化和关闭 MCP Connector（仅加载配置与准备工作区，不预启动子进程）。

## 2. 新增与修改文件

### 新增

| 文件 | 说明 |
| --- | --- |
| `app/mcp/__init__.py` | 导出公共接口 |
| `app/mcp/connector.py` | `MCPConnector` 统一异步接口 |
| `app/mcp/server_registry.py` | Server 配置加载、校验与占位符解析 |
| `app/mcp/permissions.py` | 权限配置加载与默认拒绝查询 |
| `app/mcp/workspace.py` | `workspace/{input,output,temp}` 布局与路径安全校验 |
| `app/mcp/tool_registry.py` | Tool Registry、Schema 哈希、启停、按 Agent 查询 |
| `app/mcp/connection_manager.py` | Connection Manager（owner task、超时、并发、熔断、释放） |
| `app/mcp/gateway.py` | Tool Gateway 7 步校验与 L1/L2/L3 控制 |
| `app/mcp/schemas.py` | 配置契约与统一数据结构 |
| `app/mcp/errors.py` | 错误类别枚举与异常 |
| `app/mcp/logging_utils.py` | 复用项目日志体系 |
| `conf/mcp_servers.yaml` | MCP Server 配置（filesystem / excel） |
| `conf/mcp_permissions.yaml` | 工具权限矩阵、Agent 授权、资源限制 |
| `workspace/input/.gitkeep` 等 | 工作区目录布局（input 原始输入、output 交付、temp 任务临时） |
| `app/tests/test_mcp_config.py` | 配置加载 / 无效配置拒绝测试 |
| `app/tests/test_mcp_gateway.py` | Gateway 权限、路径、Schema、资源限制单元测试 |
| `app/tests/test_mcp_connector_runtime.py` | 基于真实 SDK + 假 MCP Server 的运行时测试 |
| `app/tests/test_mcp_filesystem_integration.py` | Filesystem MCP 集成测试 |
| `app/tests/test_mcp_excel_integration.py` | Excel MCP 集成测试 |
| `app/tests/mcp_fixtures/fake_mcp_server.py` | 测试用 MCP Server（慢调用、失败、连接挂起、PID 记录） |
| `app/tests/mcp_test_helpers.py` | 测试配置/权限辅助 |
| `app/tests/mcp_scripts/filesystem_mcp_smoke.py` | Filesystem MCP 独立测试脚本 |
| `app/tests/mcp_scripts/excel_mcp_smoke.py` | Excel MCP 独立测试脚本 |
| `docs/MCP_Connector架构说明.md` | 架构说明文档 |
| `docs/MCP_Server接入指南.md` | 新 Server 接入指南 |
| `docs/MCP工具权限矩阵.md` | 工具权限配置与真实工具权限矩阵 |
| `docs/MCP_Connector开发总结.md` | 本文件 |

### 修改

| 文件 | 修改内容 |
| --- | --- |
| `pyproject.toml` | 新增 `mcp==1.19.0`、`jsonschema>=4.20.0,<5` 依赖 |
| `uv.lock` | `uv lock` 同步新增 mcp 及其传递依赖（并补齐已声明但锁中缺失的 pymysql） |
| `app/core/lifespan.py` | 启动时 `MCPConnector().initialize()` 并挂到 `app.state.mcp_connector`；关闭时 `close()` 释放资源 |
| `.gitignore` | 忽略 `workspace/{input,output,temp}` 运行产物，保留 `.gitkeep` 目录布局 |

> 未修改任何已有业务指标口径、智能问数/异动分析/Orchestrator 业务逻辑；未修改上述之外的项目文件。

## 3. 技术选型与固定版本

| 项 | 实际验证版本 | 选型说明 |
| --- | --- | --- |
| 官方 MCP Python SDK | `mcp==1.19.0` | 项目现有 `zhipuai 2.1.5.20250825` 要求 `pyjwt<2.9.0`，而 `mcp>=1.20` 及 2.x 要求 `pyjwt>=2.10.1`，会与现有依赖冲突；`1.19.0` 与现有锁文件兼容且实测通过。`uv lock` 已验证可解 |
| MCP 协议客户端实现 | `ClientSession` + `stdio_client`（SDK 1.x 官方 API） | 未自行实现协议 |
| Filesystem MCP | `@modelcontextprotocol/server-filesystem@2.5.0` | 官方参考实现；`--read-only` 只暴露 10 个只读工具 |
| Excel MCP | `excel-mcp-server==0.1.8` | 第三方 haris-musa 实现（MIT），`uvx` 隔离环境启动 |
| Node.js（验证环境） | v22.24.0 | filesystem@2.5.0 声明 engines `node>=24`，Node 22 有 warning 但功能验证通过；生产建议 Node >=24 |
| Python（验证环境） | 3.11.18 | 符合项目 `>=3.11` |
| pydantic / jsonschema | 2.12.5 / 4.26.0 | 沿用 `uv.lock`；pydantic 2.14 与 `mcp 1.19.0` 的 FastMCP 存在内部 API 兼容问题，因此保持锁文件 2.12.5 |

## 4. MCP Server 实际发现的工具

- **Filesystem MCP（10 个，只读模式）**：
  `filesystem.read_file`、`filesystem.read_text_file`、`filesystem.read_media_file`、`filesystem.read_multiple_files`、`filesystem.list_directory`、`filesystem.list_directory_with_sizes`、`filesystem.directory_tree`、`filesystem.search_files`、`filesystem.get_file_info`、`filesystem.list_allowed_directories`
- **Excel MCP（25 个）**：
  `excel.apply_formula`、`excel.validate_formula_syntax`、`excel.format_range`、`excel.read_data_from_excel`、`excel.write_data_to_excel`、`excel.create_workbook`、`excel.create_worksheet`、`excel.create_chart`、`excel.create_pivot_table`、`excel.create_table`、`excel.copy_worksheet`、`excel.delete_worksheet`、`excel.rename_worksheet`、`excel.get_workbook_metadata`、`excel.merge_cells`、`excel.unmerge_cells`、`excel.get_merged_cells`、`excel.copy_range`、`excel.delete_range`、`excel.validate_excel_range`、`excel.get_data_validation_info`、`excel.insert_rows`、`excel.insert_columns`、`excel.delete_sheet_rows`、`excel.delete_sheet_columns`

完整权限矩阵见 `docs/MCP工具权限矩阵.md`。

## 5. 测试结果

### 5.1 新增 MCP 测试（pytest）

```bash
pytest app/tests/test_mcp_config.py app/tests/test_mcp_gateway.py \
       app/tests/test_mcp_connector_runtime.py \
       app/tests/test_mcp_filesystem_integration.py \
       app/tests/test_mcp_excel_integration.py
```

**结果：41 passed**（Python 3.11.18，mcp 1.19.0，真实 filesystem/excel MCP Server，独立临时工作区）。

覆盖：正常配置加载、无效配置拒绝、MCP 连接成功、动态工具发现、未注册工具拒绝、未授权 Agent 拒绝、错误参数拒绝、路径越界/符号链接逃逸/敏感文件拒绝、高风险 L3 返回 `APPROVAL_REQUIRED`、Filesystem 读取/元数据/只读保护、Excel 新建/写入/回读一致性/多次写入/覆盖保护、Server 不可用、连接超时、工具调用超时、只读有限重试、写入超时禁止重试、多 Server 故障隔离、熔断与重置、跨事件循环保护、任务结束资源释放与子进程退出、Schema 变更重新校验、结果解析（文本/结构化/资源/资源链接）。

### 5.2 独立测试脚本

```bash
python app/tests/mcp_scripts/filesystem_mcp_smoke.py   # PASS
python app/tests/mcp_scripts/excel_mcp_smoke.py        # PASS
```

### 5.3 原有相关回归测试

```bash
pytest app/tests/test_llm_config_factory.py app/tests/test_llm_model_usage.py \
       app/tests/test_llm_selection_chat_service.py app/tests/test_orchestrator_routing.py \
       app/tests/test_anomaly_report.py app/tests/test_anomaly_structured_export.py
```

**结果：51 passed，1 warning（既有 langchain-community 弃用警告），3 subtests passed。**

说明：仓库中存在少量历史测试文件引用了当前代码已不存在的模块（如 `test_anomaly_request_parser.py` 引用 `app.agent.anomaly_agent.request_parser`、`test_anomaly_policy_services.py` 引用 `app.agent.anomaly_agent.policies`），在本次改动之前即无法收集，本次未修改这些无关文件。

## 6. 当前未解决的问题与安全限制

1. **excel-mcp-server stdio 模式缺少内置目录沙箱**：其源码仅在 SSE/HTTP 模式使用 `EXCEL_FILES_PATH`，stdio 模式接受任意绝对路径；`create_workbook` 会覆盖同名文件。V1.0 已由 Tool Gateway 对所有路径参数做工作区范围与归属校验，并在调用前阻止覆盖；但对“第三方 Server 进程自身恶意越权读取”仍需进程级隔离。
2. **建议的隔离方案（下一阶段落地）**：为 Excel MCP 使用独立系统用户 + 只读挂载/可写工作区目录，或使用容器（如 `docker run --read-only --mount type=bind,src=<workspace>,dst=/workspace ...`）运行，并将 `cwd`/参数固定到容器内路径；Connector 的 `ServerConfig.command/args` 天然支持这种启动方式，无需改业务代码。
3. **Filesystem Server 的 Node engines 要求**：`@modelcontextprotocol/server-filesystem@2.5.0` 要求 Node>=24；当前在 Node 22.24 验证通过但存在 EBADENGINE 警告，上线前应升级并重新锁定验证版本。
4. **L3 审批流程未实现**：当前仅返回 `APPROVAL_REQUIRED`，预留 `ApprovalHandler` 扩展接口；尚未接入 LangGraph Human-in-the-loop、审批持久化与批准后恢复执行。
5. **Streamable HTTP 未实现**：仅保留配置字段与校验/扩展位。
6. **工具元数据缓存为进程内内存缓存**：未做跨进程持久化与 TTL。
7. **任务状态/临时目录无自动清理**：`TaskAccessState` 与 `temp/<task_id>` 目前无过期清理，后续可增加任务 TTL 与定期清理。
8. 依赖版本选择受 `zhipuai` 的 `pyjwt<2.9.0` 约束；若未来升级/移除 zhipuai，可重新评估升级到支持 2026 协议的 MCP SDK 2.x（届时需适配新 Client API）。

## 7. 下一阶段如何接入 File Agent

建议按以下方式接入：

1. **在业务 Agent 层创建可信上下文**：由业务入口生成 `ToolCallContext(request_id, task_id, agent_id="file_agent")`，`task_id` 在一次任务生命周期内稳定；模型不得自行注入或修改 `agent_id`/`task_id`。
2. **用任务作用域包裹一次任务**：

   ```python
   from app.mcp import MCPConnector, ToolCallContext

   connector = MCPConnector()          # 或复用 app.state.mcp_connector
   async with connector.task_scope(task_id):
       ctx = ToolCallContext(
           request_id=request_id, task_id=task_id, agent_id="file_agent"
       )
       tools = await connector.get_agent_tools("file_agent")
       result = await connector.call_tool(
           "excel", "create_workbook",
           {"filepath": f"output/{task_id}_report.xlsx"},
           ctx,
       )
   ```

   退出 `task_scope` 时自动释放该任务全部 MCP 连接并冻结写入归属，同任务后续交付文件修改会返回 `APPROVAL_REQUIRED`。
3. **路径约定**：业务层生成 `input/...`、`output/...`、`temp/<task_id>/...` 逻辑路径（或工作区内绝对路径），由 Gateway 统一解析校验；不要拼接任意用户输入路径。
4. **工具选择**：File Agent 应通过 `get_agent_tools("file_agent")` 获取工具定义，并只允许将已授权工具暴露给模型；模型给出的参数必须经过 `connector.call_tool`（Gateway 会重新校验，不能绕过）。
5. **报告多次写入**：同一任务内 `create_workbook` 新建后，可多次调用 `write_data_to_excel`/`create_worksheet` 等 L2 工具；一旦任务 `task_scope` 结束或换任务，已有交付文件修改会被拒绝为 `APPROVAL_REQUIRED`。
6. **处理结果**：统一判断 `result.success` 与 `result.error.category`；`APPROVAL_REQUIRED` 交给后续 LangGraph interrupt/审批节点；`PATH_OUT_OF_SCOPE`/`PERMISSION_DENIED` 不应重试；`TOOL_TIMEOUT` 对写操作不得自动重试。
7. **后续扩展**：需要流转文件时可将 `TaskAccessState.created_files` 返回给业务层作为交付物清单；新增 Word/PowerPoint MCP 只需按 `docs/MCP_Server接入指南.md` 增加配置、权限与测试。
