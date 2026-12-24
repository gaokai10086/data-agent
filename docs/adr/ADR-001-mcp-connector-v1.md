# ADR-001：MCP Connector V1.0 配置驱动、默认拒绝与版本钉扎

- 状态：已采纳
- 日期：2026-12-22/23
- 相关文档：`docs/MCP_Connector架构说明.md`、`docs/MCP工具权限矩阵.md`、`docs/MCP_Server接入指南.md`

## 背景

Data-Agent 需要为未来 File Agent / Coding Agent 提供公共 MCP 工具接入能力，同时不能让工具调用绕过既有安全边界或引入依赖冲突。

## 决策

1. **独立基础设施层**：`app/mcp/` 不依赖任何业务 Graph，通过 `MCPConnector.call_tool` 统一暴露；业务层只构造 `ToolCallContext`。
2. **配置驱动与默认拒绝**：Server 启动命令固定在 `conf/mcp_servers.yaml`；工具白名单、Agent 授权、资源限制在 `conf/mcp_permissions.yaml`；未配置默认拒绝，工具发现≠授权。
3. **默认拒绝 + 权限分级**：L1 只读允许、L2 受限写入（路径归属/大小/累计写入限制）、L3 返回 `APPROVAL_REQUIRED` 不执行；预留审批扩展，不实现完整 HITL。
4. **V1.0 仅 stdio**：Streamable HTTP 配置字段预留并在加载/连接时显式拒绝，避免未验证传输进入生产。
5. **版本钉扎**：`mcp==1.19.0`（与 `zhipuai` 的 `pyjwt<2.9.0` 兼容，`mcp>=1.20` 会冲突）；`@modelcontextprotocol/server-filesystem@2.5.0`（`--read-only`）；`excel-mcp-server==0.1.8`。
6. **工作区隔离**：只允许 `workspace/{input,output,temp}`，拦截 `..`、符号链接逃逸、敏感文件，temp 按任务隔离。
7. **业务接入后置**：仅接入 FastAPI `lifespan`（启动初始化、关闭释放），不改 Orchestrator 与现有业务 Agent。

## 后果

- 基础设施已具备跨 Server 扩展能力，但当前无业务 Agent 调用，需要后续 File Agent + 审批设计才能产生业务价值。
- 依赖被钉扎在旧版 SDK，未来升级需先处理 `zhipuai` / `pyjwt` 约束。
- Excel MCP 自身无路径沙箱，仍依赖 Gateway 校验 + 进程级隔离；Node 22 与 filesystem@2.5.0 engines 存在 warning。
