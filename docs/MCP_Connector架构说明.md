# MCP Connector V1.0 架构说明

## 1. 目标与范围

MCP Connector 是 Data-Agent 的公共基础设施，独立于具体业务 Agent（智能问数、异动分析、后续 File Agent / Coding Agent），统一负责：

- MCP Server 配置与注册（Server Registry）
- MCP 会话与子进程生命周期管理（Connection Manager）
- 动态工具发现、Schema 缓存与启停（Tool Registry）
- 与大模型无关的调用前安全控制（Tool Gateway）
- 向业务层提供统一异步接口（MCP Connector）

V1.0 仅实现 stdio Transport，预留 Streamable HTTP 配置字段与扩展位；不实现 File Agent Graph、Coding Agent、完整 Human-in-the-loop、Word/PowerPoint MCP、前端与 Orchestrator 路由改造。

## 2. 调用架构

```text
Agent
  └─ MCPConnector.call_tool(server_name, tool_name, arguments, context)
        ├─ Tool Gateway        # 启用状态 / 白名单 / Agent 授权 / Schema / 路径 / 资源限制 / 权限等级
        ├─ Tool Registry       # 真实工具定义、Schema 哈希、启用状态
        ├─ Connection Manager  # 按 (task_id, server) 复用会话，owner task 持有子进程
        └─ MCP Python SDK      # 官方 mcp 1.19.0 ClientSession + stdio_client
              └─ MCP Server    # filesystem / excel
```

`MCPConnector` 不依赖任何业务 Graph；业务层只需要构造 `ToolCallContext(request_id, task_id, agent_id, ...)` 并调用统一接口。

## 3. 代码结构

| 路径 | 职责 |
| --- | --- |
| `app/mcp/connector.py` | 统一异步接口：初始化、Server/Tool 查询、Agent 授权工具、调用工具、状态查询、资源释放、`task_scope` |
| `app/mcp/server_registry.py` | 加载并校验 `conf/mcp_servers.yaml`，解析 `{project_root}` / `{workspace_root}` 占位符，拒绝未实现 Transport |
| `app/mcp/permissions.py` | 加载并校验 `conf/mcp_permissions.yaml`，提供工具白名单与 Agent 授权查询（默认拒绝） |
| `app/mcp/workspace.py` | 文件工作区布局、相对路径解析、`..` 与符号链接逃逸拦截、敏感文件拦截、按任务隔离 temp |
| `app/mcp/tool_registry.py` | 工具发现结果注册、`server.tool` 唯一标识、Schema 哈希、Schema 变更检测、启停、按 Agent 查询 |
| `app/mcp/connection_manager.py` | 子进程连接、连接/调用超时、并发限制、熔断、任务作用域释放、跨事件循环保护 |
| `app/mcp/gateway.py` | 7 步安全校验、L1/L2/L3 权限等级、文件归属检查、资源限制、预留审批扩展接口 |
| `app/mcp/schemas.py` | Pydantic 配置契约与统一数据结构（`ToolCallResult`、`ToolDefinition`、`ServerStatus` 等） |
| `app/mcp/errors.py` | 统一错误类别与异常类型 |
| `app/mcp/logging_utils.py` | 复用 `app.core.logging` 的 loguru 日志体系（独立运行时可降级） |
| `conf/mcp_servers.yaml` | 可信 MCP Server 配置（命令、参数、环境变量、超时、并发、工作区范围） |
| `conf/mcp_permissions.yaml` | 工具权限矩阵、Agent 授权、资源限制 |
| `workspace/input` | 原始输入文件（只读） |
| `workspace/output` | 交付文件 |
| `workspace/temp` | 任务临时目录（`temp/<task_id>` 隔离） |

`app/core/lifespan.py` 在 FastAPI 启动时创建并初始化 `MCPConnector`（不启动任何子进程），挂载到 `app.state.mcp_connector`，关闭时释放全部会话与子进程。

## 4. 统一接口

`MCPConnector` 提供：

- `await initialize(discover_tools=False)`：绑定事件循环、准备 `workspace/{input,output,temp}`；可选同时发现工具。
- `get_registered_servers(include_disabled=True)`：返回已注册 Server 配置。
- `await get_server_tools(server_name, refresh=False)`：按需连接并返回启用工具；首次自动发现。
- `await get_agent_tools(agent_id)`：返回该 Agent 已授权且已启用的工具（注册≠授权）。
- `await call_tool(server_name, tool_name, arguments, context) -> ToolCallResult`
- `get_server_status(server_name=None)`：Server 状态（连接数、熔断、失败次数、已发现/已启用工具数）。
- `await release_task(task_id)` / `async with task_scope(task_id)`：释放该任务连接并冻结任务写入归属。
- `await discover_tools(server_name=None)` / `await reset_server(server_name)` / `close()`。
- `disable_tool(tool_id)` / `enable_tool(tool_id)`（未配置权限白名单的工具不能启用）。

### ToolCallResult

```json
{
  "success": true,
  "server_name": "excel",
  "tool_name": "read_data_from_excel",
  "tool_id": "excel.read_data_from_excel",
  "data": {
    "text": "{\"cells\": [...]}",
    "structured": null,
    "resources": [],
    "content": [{"type": "text", "text": "..."}]
  },
  "error": null,
  "duration_ms": 4.62,
  "request_id": "req-1",
  "task_id": "task-1",
  "agent_id": "file_agent"
}
```

失败时 `success=false`、`data=null`、`error={category, message, retryable}`；MCP 返回 `isError=true` 一定映射为 `TOOL_EXECUTION_ERROR`，不会被包装成成功响应。

`data` 统一处理：文本内容（`text` 汇总）、结构化内容（`structured` / `structuredContent`）、资源（`resources`，文本资源保留 `text`，二进制仅保留 `blob_size`）、资源链接（`resource_link`）以及图片元数据。

## 5. Server Registry 与配置

`conf/mcp_servers.yaml` 由可信服务端维护，不提供任何模型/普通用户写入入口。配置字段：

| 字段 | 说明 |
| --- | --- |
| `name` | Server 名称（小写字母/数字/下划线） |
| `enabled` | 是否启用 |
| `transport` | `stdio`（V1.0 仅实现）；`streamable_http` + `url` 为预留 |
| `command` / `args` | 直接以 argv 方式启动，不经过 shell；支持 `{project_root}`、`{workspace_root}` 占位符 |
| `env` | 受控环境变量；拒绝 `LD_PRELOAD`、`DYLD_*`、`PYTHONPATH`、`NODE_OPTIONS` 等敏感键 |
| `cwd` | 子进程工作目录 |
| `connect_timeout_seconds` | MCP 连接与 `initialize` 超时 |
| `call_timeout_seconds` | `tools/list` / `tools/call` 超时 |
| `max_concurrency` | 单 Server 全局并发信号量 |
| `workspace_scope` | 允许访问的工作区子目录（input/output/temp） |
| `access_mode` | `read_only` / `read_write`；只读 Server 禁止任何 L2/L3 操作 |
| `max_connect_failures` | 连续连接失败达到阈值后熔断 |
| `retry_read_only_max` | 只读幂等工具的最大有限重试次数（上限硬编码 2，对应最多 3 次尝试） |

## 6. Connection Manager

- **按需连接**：首次 `discover_tools` 或 `call_tool` 时创建 owner task 启动子进程并 `initialize`。
- **任务内复用**：连接键为 `(task_id, server_name)`；同一任务多次调用复用同一 `ClientSession`。
- **owner task 模式**：每个连接由一个独立异步任务持有 `AsyncExitStack(stdio_client, ClientSession)`，确保 anyio cancel scope 在同一任务进入/退出，避免跨不兼容异步任务错误共享 Session。
- **跨事件循环保护**：连接器绑定首次初始化的事件循环，其他事件循环调用返回 `SERVER_UNAVAILABLE`。
- **超时**：连接阶段用 `asyncio.timeout(connect_timeout)`；调用阶段用 `asyncio.timeout(call_timeout)`。超时后连接被标记损坏并关闭，再次调用会新建连接。
- **并发限制**：每个 Server 一个 `asyncio.Semaphore(max_concurrency)`；等待槽位超时返回 `TOOL_TIMEOUT`。
- **故障隔离**：Server 独立状态与熔断；单个 Server 启动失败/超时不影响其他 Server。
- **禁止无限重连**：连接失败按 `max_connect_failures` 熔断，需显式 `reset_server` 解除。
- **任务结束释放**：`task_scope` / `release_task` 关闭该任务全部连接，退出 `ClientSession` 与 stdio 上下文，终止并回收子进程。
- **重试策略**：仅 L1 只读且幂等的工具在网络/连接/超时类错误时按配置有限重试；L2 写入超时绝不重试（避免未知执行状态下重复写）。

## 7. Tool Registry

- 连接 Server 后调用 `tools/list`（分页上限 20 页）并注册真实工具定义。
- 内部唯一标识为 `server_name.tool_name`。
- 每个工具计算规范化 `inputSchema` 的 SHA-256 作为 `schema_hash`；重新发现时对比并产生 `added/removed/schema_changed/unchanged`。
- 工具默认 `enabled=false`，只有 `mcp_permissions.yaml` 中配置且未禁用才启用；运行时 `disable_tool`/`enable_tool` 可切换。
- 每次调用都使用 Registry 中最新 Schema 重新做 JSON Schema 校验，因此 Schema 变更后旧参数会被拒绝。
- 工具元数据缓存为进程内内存缓存；`get_server_tools(..., refresh=True)` 或 `discover_tools` 触发重新发现。

## 8. Tool Gateway 与文件安全

调用前按顺序执行：

1. **Server 启用状态检查**：未注册/禁用 → `SERVER_UNAVAILABLE`。
2. **工具白名单检查**：未发现 → `TOOL_NOT_FOUND`；未配置权限/已禁用 → `PERMISSION_DENIED`。
3. **Agent 权限检查**：Agent 未配置或未包含该工具 → `PERMISSION_DENIED`。
4. **Tool Schema 参数校验**：JSON Schema 校验失败、参数超 1 MB → `INVALID_ARGUMENT` / `PERMISSION_DENIED`。
5. **文件路径及归属检查**：
   - 相对路径相对 `workspace` 根目录解析，参数会被重写为已校验的绝对路径后传给 Server。
   - 拦截 `..`、符号链接逃逸、工作区外路径、隐藏文件/密钥文件（`.env`、`*.pem`、`*.key` 等）→ `PATH_OUT_OF_SCOPE`。
   - `input` 原始输入文件不可修改 → `PERMISSION_DENIED`。
   - `temp` 只能访问 `temp/<当前 task_id>/...`。
   - 写模式 `create`：`output` 目标已存在 → `APPROVAL_REQUIRED`；`modify`：仅允许修改当前任务新建并记录在 `TaskAccessState.created_files` 中的文件，否则 `APPROVAL_REQUIRED`。
   - 任务 `finalize`（`task_scope` 退出）后，非 L1 操作返回 `APPROVAL_REQUIRED`。
6. **资源限制**：读取文件总大小、单次参数体积、单任务累计写入量、单任务调用次数（默认 200）、单次路径数量。
7. **权限等级检查**：
   - L1 只读：允许授权工作区内读取。
   - L2 受限写入：仅允许在当前任务授权范围创建/编辑新文件；当前任务新建工作簿可多次写入。
   - L3 高风险（覆盖已有交付文件、删除文件、移动文件、删除类 Excel 操作）：V1.0 返回 `APPROVAL_REQUIRED`，不执行。
   - 预留 `ApprovalHandler(ApprovalRequest) -> ApprovalDecision` 扩展接口，供后续 LangGraph Human-in-the-loop 接入；未配置时 L3 永远不执行。

权限等级常量见 `PermissionLevel`，路径语义见 `PathMode`（`none/read/create/modify`）。

## 9. 日志与错误

日志复用 `app.core.logging.logger`，每次工具调用记录：

```text
mcp_tool_call request_id=... task_id=... agent_id=... server=... tool=... status=success|failed duration_ms=... error_category=...
```

不记录 API Key、环境变量、工具参数、文件内容或批量业务数据。Server 状态变化记录 `mcp_server_connected/disconnected/connect_failed/connection_poisoned` 等结构化日志。

错误类别（`ErrorCategory`）：

`SERVER_UNAVAILABLE`、`CONNECTION_TIMEOUT`、`TOOL_NOT_FOUND`、`INVALID_ARGUMENT`、`PERMISSION_DENIED`、`PATH_OUT_OF_SCOPE`、`APPROVAL_REQUIRED`、`TOOL_EXECUTION_ERROR`、`TOOL_TIMEOUT`。

## 10. 依赖与版本（实际验证）

| 组件 | 版本 | 说明 |
| --- | --- | --- |
| Python | 3.11.18（本次验证环境） | 项目 `requires-python >=3.11` |
| `mcp` | `1.19.0`（`pyproject.toml` 固定） | 官方 MCP Python SDK。选择 1.19.0 的原因：项目现有 `zhipuai 2.1.5.20250825` 约束 `pyjwt<2.9.0`，而 `mcp>=1.20`/`2.x` 要求 `pyjwt>=2.10.1`，会与现有依赖冲突；`1.19.0` 是当前锁文件可解析的最新兼容版本 |
| `pydantic` | 2.12.5（沿用锁文件） | 配置契约与数据结构 |
| `jsonschema` | 4.26.0（锁文件） | Tool Schema 校验 |
| `@modelcontextprotocol/server-filesystem` | `2.5.0`（npx 固定） | 官方参考实现；包内 LICENSE 为 MIT→Apache-2.0 过渡（`SEE LICENSE IN LICENSE`） |
| `excel-mcp-server` | `0.1.8`（uvx 固定） | 第三方 haris-musa 实现，MIT License |
| Node.js | v22.24.0（本次验证） | `server-filesystem@2.5.0` `engines` 声明 `node>=24`，在 22.24 上有 EBADENGINE warning 但功能验证通过；生产建议升级到 Node >=24 |

## 11. 已知限制与后续事项

1. **Excel MCP Server 的 stdio 模式没有内置路径沙箱**：源码中仅在 SSE/HTTP 模式使用 `EXCEL_FILES_PATH`，stdio 模式接受任意绝对路径。V1.0 由 Tool Gateway 对所有 `filepath` 参数做强校验并重写为工作区内绝对路径；若需防恶意第三方 Server 进程本身越权，应使用独立系统用户或容器挂载做进程级隔离（见开发总结）。
2. **Filesystem Server Node 版本**：2.5.0 官方 engines 为 Node>=24，本次在 Node 22.24 上验证通过；上线前建议升级 Node 并重新锁定验证版本。
3. **Streamable HTTP** 仅预留配置字段与连接器扩展位，未实现 HTTP 连接。
4. **L3 审批** 当前只返回 `APPROVAL_REQUIRED`，不包含完整审批流、审批落库与恢复执行。
5. **工具元数据缓存** 为进程内缓存，暂无持久化/TTL 策略。
6. **任务访问状态与临时目录** 暂无自动清理/过期策略；后续可增加任务 TTL 与 temp 清理任务。
7. 现有项目部分历史测试文件引用了已不存在的模块（如 `app.agent.anomaly_agent.request_parser`、`app.agent.anomaly_agent.policies`），与本次 MCP 改动无关，未修改。
